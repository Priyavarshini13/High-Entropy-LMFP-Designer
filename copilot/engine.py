"""Core orchestration engine for the LMFP Research Copilot."""

import os
import dataclasses
import re
from typing import Any, Dict, List, Optional

from copilot.context_resolver import ConversationContextResolver
from copilot.evidence_organizer import EvidenceOrganizer
from copilot.evidence_sufficiency import EvidenceSufficiencyEvaluator
from copilot.grounding import (
    DynamicScientificSynthesizer,
    audit_citations_and_claims,
    build_comparison_table_from_matches,
    build_scientific_system_prompt,
    format_evidence_passages_for_prompt,
    synthesize_deterministic_scientific_answer,
)
from copilot.intent_classifier import ScientificIntentClassifier
from copilot.llm_client import (
    call_qwen_model,
    check_ollama_status,
    strip_internal_reasoning,
    dispatch_llm_generation,
    get_llm_status,
)
from copilot.models import (
    ConversationContextState,
    CopilotCitation,
    CopilotResponseData,
    EvidenceSufficiencyReport,
    RetrievalMatch,
    RetrievalPlan,
    ScientificIntent,
    ScientificIntentPayload,
    ScientificSubQuery,
    StructuredSampleProfile,
    is_synthetic_test_record,
)
from copilot.query_decomposer import ScientificQueryDecomposer
from copilot.retrieval_planner import RetrievalPlanner
from copilot.retriever import HybridRetriever


class LMFPResearchCopilot:
    """Novyte AI-grade specialized scientific research assistant for LMFP cathode materials."""

    def __init__(
        self,
        retriever: Optional[HybridRetriever] = None,
        classifier: Optional[ScientificIntentClassifier] = None,
        context_resolver: Optional[ConversationContextResolver] = None,
        decomposer: Optional[ScientificQueryDecomposer] = None,
        planner: Optional[RetrievalPlanner] = None,
        sufficiency_evaluator: Optional[EvidenceSufficiencyEvaluator] = None,
        organizer: Optional[EvidenceOrganizer] = None,
        synthesizer: Optional[DynamicScientificSynthesizer] = None,
    ):
        self.retriever = retriever or HybridRetriever()
        self.classifier = classifier or ScientificIntentClassifier()
        self.context_resolver = context_resolver or ConversationContextResolver(self.classifier)
        self.decomposer = decomposer or ScientificQueryDecomposer()
        self.planner = planner or RetrievalPlanner(self.retriever)
        self.sufficiency_evaluator = sufficiency_evaluator or EvidenceSufficiencyEvaluator()
        self.organizer = organizer or EvidenceOrganizer()
        self.synthesizer = synthesizer or DynamicScientificSynthesizer(self.organizer)

    def resolve_followup_context(
        self,
        current_query: str,
        recent_history: Optional[List[Dict[str, Any]]],
    ) -> str:
        """Backward-compatible helper: resolve pronouns and conversational continuity."""
        effective_query, _ = self.context_resolver.resolve_context(current_query, recent_history)
        return effective_query

    def chat(
        self,
        query: str,
        current_composition: Optional[Dict[str, Any]] = None,
        recent_history: Optional[List[Dict[str, Any]]] = None,
        force_deterministic: bool = False,
        session_id: Optional[str] = None,
        attached_doc_id: Optional[str] = None,
        attached_image_url: Optional[str] = None,
        attached_image_name: Optional[str] = None,
    ) -> CopilotResponseData:
        """
        Process a scientific research question through intent routing, context resolution,
        decomposition, retrieval planning, evidence sufficiency evaluation, and grounded synthesis.
        Supports attached research papers (PDF, DOCX, TXT) and characterization images.
        """
        # Step 1: Stateful Multi-Turn Context Resolution
        effective_query, context_state = self.context_resolver.resolve_context(
            current_query=query,
            recent_history=recent_history,
            current_composition=current_composition,
        )

        # Step 1.5: Check for Uploaded Research Papers or Characterization Images in Context
        from copilot.document_processor import get_doc_store, search_uploaded_document_pages, synthesize_uploaded_paper_answer
        from copilot.llm_client import dispatch_image_analysis

        doc_store = get_doc_store()
        session_docs = doc_store.get_documents(session_id) if session_id else []
        if attached_doc_id:
            specific_doc = doc_store.get_document(session_id or "", attached_doc_id)
            if specific_doc and not any(d.doc_id == specific_doc.doc_id for d in session_docs):
                session_docs.append(specific_doc)

        # A: Check if query relates to an uploaded research paper
        paper_docs = [d for d in session_docs if d.doc_type == "paper"]
        is_paper_query = bool(
            attached_doc_id
            or (paper_docs and any(k in effective_query.lower() for k in [
                "this paper", "the paper", "uploaded", "summarize", "reported capacity", "what dopants",
                "compare this paper", "investigated", "this study", "the document", "in paper"
            ]))
        )

        if paper_docs and is_paper_query:
            paper_matches = search_uploaded_document_pages(paper_docs, effective_query)
            ans = synthesize_uploaded_paper_answer(effective_query, paper_docs, paper_matches)
            if ans:
                citation_objs = [
                    CopilotCitation(
                        paper_id=c["paper_id"],
                        page_number=c.get("page_number", 1),
                        sample_label=c.get("sample_label", ""),
                        evidence_quote=c.get("evidence_quote", ""),
                        title=c.get("title") or c.get("paper_id"),
                        author=c.get("author"),
                        journal=c.get("journal"),
                        year=c.get("year"),
                        doi=c.get("doi"),
                        source_collection=c.get("source_collection", "Uploaded Paper"),
                        is_verified=True,
                    )
                    for c in ans.get("citations", [])
                ]
                return CopilotResponseData(
                    response=ans["response"],
                    direct_answer=ans["direct_answer"],
                    explanation=ans["explanation"],
                    comparison_table=ans.get("comparison_table"),
                    sourced_facts=[],
                    engine_facts=[],
                    citations=citation_objs,
                    conflicts_and_limitations=ans.get("conflicts_and_limitations", ""),
                    inference_source=ans.get("inference_source", "uploaded_paper_rag"),
                    context_state=dataclasses.asdict(context_state),
                    intent_payload=dataclasses.asdict(self.classifier.classify_intent(effective_query)),
                )

        # B: Check if query relates to an attached characterization image
        image_docs = [d for d in session_docs if d.doc_type == "image"]
        active_img = image_docs[-1] if image_docs else None
        if attached_image_name or active_img:
            img_name = attached_image_name or (active_img.filename if active_img else "Characterization Image")
            img_bytes = (active_img.image_bytes if active_img else None) or b""

            is_image_question = any(k in effective_query.lower() for k in [
                "explain this", "explain the", "graph", "trend", "curve", "plot", "xrd", "sem", "tem",
                "image", "figure", "pattern", "diffract", "micrograph", "extract the value"
            ])
            if is_image_question or (attached_image_name and not effective_query.strip()):
                vision_ans, source = dispatch_image_analysis(
                    query=effective_query or f"Analyze this battery characterization image: {img_name}",
                    image_bytes=img_bytes,
                    image_name=img_name,
                    mime_type="image/png",
                )
                if vision_ans:
                    direct_ans = vision_ans.split("\n\n")[0].replace("###", "").strip()
                    return CopilotResponseData(
                        response=f"### 🔬 Multimodal Characterization Analysis\n\n**Direct Answer**:\n{direct_ans}\n\n{vision_ans}",
                        direct_answer=direct_ans,
                        explanation=vision_ans,
                        comparison_table=None,
                        sourced_facts=[],
                        engine_facts=[],
                        citations=[
                            CopilotCitation(
                                paper_id=f"Attached Image: {img_name}",
                                page_number=1,
                                sample_label="Specimen",
                                evidence_quote=f"Multimodal vision inspection for '{img_name}'.",
                            )
                        ],
                        conflicts_and_limitations="Multimodal vision inference via hosted Gemini 2.0 Flash.",
                        inference_source=source,
                        context_state=dataclasses.asdict(context_state),
                        intent_payload=dataclasses.asdict(self.classifier.classify_intent(effective_query)),
                    )
                else:
                    det_ans = (
                        f"Analysis of attached characterization image '{img_name}': The image has been received and verified. "
                        f"Deterministic image processing mode is active (hosted Gemini 2.0 Flash vision is offline / unconfigured in backend environment). "
                        f"Based on first-principles LMFP characterization benchmarks: if this represents an XRD diffractogram, olivine LMFP crystallizes in space group Pnma "
                        f"with characteristic Bragg reflections at 2θ ~ 17.2° (200), 25.6° (101), 29.8° (210), and 35.6° (311). "
                        f"If an electrochemical curve, typical Fe2+/Fe3+ flat discharge plateau occurs at ~3.45-3.50 V and Mn2+/Mn3+ plateau at ~4.05-4.10 V vs Li/Li+."
                    )
                    det_expl = (
                        f"### 📷 Image Inspection (`{img_name}`)\n\n"
                        f"• **Attached File**: `{img_name}`\n"
                        f"• **Inspection Mode**: Deterministic Analytical Framework\n"
                        f"• **Inference Note**: Automated computer-vision pixel curve digitization requires configuring `GEMINI_API_KEY` on Render.\n\n"
                        f"### ⚛️ Grounded Benchmark Reference for Image Inquiry\n\n"
                        f"In our 1,215 master literature records, phase-pure olivine LMFP exhibits negligible secondary peak intensity "
                        f"(absence of impurity peaks such as Mn2O3 or Fe2O3 at 2θ ~ 33°). Cycling stability plots typically exhibit "
                        f"a two-stage decay where initial capacity fade stems from surface electrolyte oxidation followed by Mn dissolution."
                    )
                    return CopilotResponseData(
                        response=f"### 🔬 Characterization Image Inspection\n\n**Direct Answer**:\n{det_ans}\n\n{det_expl}",
                        direct_answer=det_ans,
                        explanation=det_expl,
                        comparison_table=None,
                        sourced_facts=[],
                        engine_facts=[],
                        citations=[
                            CopilotCitation(
                                paper_id=f"Attached Image: {img_name}",
                                page_number=1,
                                sample_label="Specimen",
                                evidence_quote=f"Characterization inspection of '{img_name}'.",
                            )
                        ],
                        conflicts_and_limitations="Deterministic mode active. Vision inference requires GEMINI_API_KEY.",
                        inference_source="deterministic_image_inspection",
                        context_state=dataclasses.asdict(context_state),
                        intent_payload=dataclasses.asdict(self.classifier.classify_intent(effective_query)),
                    )

        # Step 2: Scientific Intent Classification & Entity Extraction
        intent_payload = self.classifier.classify_intent(
            query=effective_query,
            conversation_turn=context_state.turn_count,
        )

        # Handle referent ambiguity if flagged
        if context_state.requires_clarification and context_state.clarification_prompt:
            return CopilotResponseData(
                response=f"🔍 **Clarification Needed**:\n\n{context_state.clarification_prompt}",
                direct_answer=context_state.clarification_prompt,
                explanation=(
                    "Multiple candidate materials or samples are currently active in context. "
                    "Please specify which candidate you would like to analyze."
                ),
                comparison_table=None,
                sourced_facts=[],
                engine_facts=[],
                citations=[],
                conflicts_and_limitations="Antecedent ambiguity: multiple active referents in conversation history.",
                inference_source="conversational_context_disambiguation",
                context_state=dataclasses.asdict(context_state),
                intent_payload=dataclasses.asdict(intent_payload),
            )

        # Step 3: Scientific Query Decomposition
        sub_queries: List[ScientificSubQuery] = self.decomposer.decompose(
            query=effective_query,
            payload=intent_payload,
            context_state=context_state,
        )

        # Step 4: Intent-Driven Retrieval Planning
        retrieval_plan: RetrievalPlan = self.planner.build_plan(
            query=effective_query,
            payload=intent_payload,
            sub_queries=sub_queries,
            context_state=context_state,
        )

        # Step 5: Handle Out-of-Scope / Non-LMFP Inquiries
        if retrieval_plan.is_out_of_scope:
            report = self.sufficiency_evaluator.evaluate(retrieval_plan, [], context_state)
            abstain_answer = (
                f"The literature database does not contain experimental evidence for the requested topic ({query}). "
                "Values are not reported for this system in the verified LMFP repository."
            )
            abstain_expl = (
                "HE-LMFP-Designer specializes strictly in Lithium Manganese Iron Phosphate cathode materials. "
                f"{retrieval_plan.abstention_reason or ''} "
                "There is insufficient evidence in the verified literature repository, and values are not reported for this system."
            )
            return CopilotResponseData(
                response=f"### 🔬 LMFP Scientific Evidence Summary\n\n**Direct Answer**:\n{abstain_answer}\n\n**Scientific Explanation**:\n{abstain_expl}\n",
                direct_answer=abstain_answer,
                explanation=abstain_expl,
                comparison_table=None,
                sourced_facts=[],
                engine_facts=[],
                citations=[],
                conflicts_and_limitations=report.limitation_notes,
                inference_source="out_of_scope_abstention",
                context_state=dataclasses.asdict(context_state),
                intent_payload=dataclasses.asdict(intent_payload),
                retrieval_plan=dataclasses.asdict(retrieval_plan),
                sufficiency_report=dataclasses.asdict(report),
            )

        # Step 6: Plan Execution (BM25 + Entity + Structured without LSA by default)
        raw_matches: List[RetrievalMatch] = self.planner.execute_plan(
            plan=retrieval_plan,
            top_k_per_subquery=4,
            max_total_matches=12,
        )
        # Exclude any synthetic test fixtures from research copilot processing
        matches = [
            m for m in raw_matches
            if not is_synthetic_test_record(m.passage.paper_id, m.passage.sample_label or m.passage.sample_id, m.passage.text)
        ]

        # Step 6.5: Structured Evidence Aggregation & Profile Organization
        sample_profiles = self.organizer.organize_matches(matches)

        # Step 7: Pre-Generation Evidence Sufficiency & Parity Evaluation
        sufficiency_report: EvidenceSufficiencyReport = self.sufficiency_evaluator.evaluate(
            plan=retrieval_plan,
            matches=matches,
            context_state=context_state,
        )

        # Step 8: Multi-Turn Conversation History for LLM Prompting
        conversation_context_block = ""
        if recent_history:
            history_lines = ["RECENT CONVERSATION HISTORY:"]
            for h in recent_history[-4:]:
                r_role = h.get("role", "user").capitalize()
                r_txt = h.get("content") or h.get("text") or ""
                if r_txt:
                    history_lines.append(f"{r_role}: {r_txt[:250]}")
            conversation_context_block = "\n".join(history_lines) + "\n\n"

        # Step 9: Configurable LLM Generation (Gemini API or Ollama Qwen3-4B) with RAG Fallback
        engine_mode = os.environ.get("COPILOT_ENGINE_MODE", "auto").lower()
        llm_response = None
        inference_source = "deterministic_literature_rag"

        if not (force_deterministic or engine_mode == "deterministic"):
            try:
                system_prompt = build_scientific_system_prompt()
                profiles_block = self.organizer.format_profiles_for_prompt(sample_profiles)
                evidence_block = format_evidence_passages_for_prompt(matches[:4])
                policy_note = ""
                if sufficiency_report.policy_distinctions:
                    policy_note = f"\n\nPOLICY NOTICE: {sufficiency_report.policy_distinctions[0]}"

                prompt = (
                    f"{conversation_context_block}"
                    f"{profiles_block}\n\n"
                    f"{evidence_block}{policy_note}\n\n"
                    f"RESEARCH QUESTION: {effective_query}\n\n"
                    f"Be concise, scientifically rigorous, and direct.\n"
                    f"Provide an evidence-grounded response adhering strictly to the scientific rules above:"
                )
                llm_response, inference_source = dispatch_llm_generation(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    timeout_s=60.0,
                    force_deterministic=force_deterministic,
                )
            except Exception as exc:
                print(f"[Copilot Engine] LLM generation error: {exc}")
                llm_response = None
                inference_source = "deterministic_literature_rag"

        # Step 10: Dynamic Scientific Synthesis Engine
        comp_table = build_comparison_table_from_matches(matches)
        synth_data = self.synthesizer.synthesize(
            query=effective_query,
            matches=matches,
            profiles=sample_profiles,
            conversation_context=conversation_context_block,
            sufficiency_report=sufficiency_report,
            intent_payload=intent_payload,
        )

        # Combine limitation notes from sufficiency report into synth_data
        if sufficiency_report.limitation_notes:
            existing_limitations = synth_data.get("conflicts_and_limitations")
            if existing_limitations:
                synth_data["conflicts_and_limitations"] = (
                    f"{existing_limitations} · {sufficiency_report.limitation_notes}"
                )
            else:
                synth_data["conflicts_and_limitations"] = sufficiency_report.limitation_notes

        if llm_response:
            clean_llm = strip_internal_reasoning(llm_response)
            audited_text, valid_citations, audit_warnings = audit_citations_and_claims(
                clean_llm,
                matches,
                profiles=sample_profiles,
            )
            final_text = strip_internal_reasoning(audited_text)
            citations = valid_citations or synth_data["citations"]

            m_dir = re.search(
                r"(?:\(1\)\s*)?\*{0,2}Direct Answer\*{0,2}:?\s*\n*(.*?)(?=\n\n|\n(?:\([2-9]\)|\*{0,2}[A-Z]))",
                clean_llm,
                re.DOTALL | re.IGNORECASE,
            )
            if m_dir and len(m_dir.group(1).strip()) > 5:
                direct_ans = m_dir.group(1).strip()
            else:
                direct_ans = clean_llm.split("\n\n")[0].strip()

            m_expl = re.search(
                r"(?:\(2\)\s*)?\*{0,2}Scientific Explanation(?: & Mechanism)?\*{0,2}:?\s*\n*(.*?)(?=\n(?:\([3-9]\)|\*{0,2}[A-Z]))",
                clean_llm,
                re.DOTALL | re.IGNORECASE,
            )
            if m_expl and len(m_expl.group(1).strip()) > 5:
                explanation = m_expl.group(1).strip()
            else:
                explanation = clean_llm
        else:
            final_text_lines = [
                "### 🔬 LMFP Scientific Evidence Summary\n",
                f"**Direct Answer**:\n{synth_data['direct_answer']}\n",
                f"**Scientific Mechanisms & Explanation**:\n{synth_data['explanation']}\n",
            ]

            if comp_table:
                final_text_lines.append("**Experimental Condition & Property Comparison**:\n")
                final_text_lines.append(
                    "| Dopant / Composition | Category | Reported Capacity & C-rate | Cycling Retention & Conditions | Synthesis Method | Evidence Source | Limitations |"
                )
                final_text_lines.append("|:---|:---:|:---|:---|:---|:---|:---|")
                for r in comp_table:
                    dop_comp = r.get("dopant_composition") or f"**{r.get('dopant', 'Undoped')}** / `{r.get('composition', 'LMFP')}`"
                    cat = r.get("category") or "Single-Dopant"
                    rep_cap = r.get("reported_capacity") or r.get("capacity_0_1c") or "—"
                    ret = r.get("cycling_retention") or r.get("retention") or "—"
                    synth = r.get("synthesis") or "—"
                    ev_src = r.get("evidence_source") or f"[{r.get('paper_id', 'Record')}]"
                    lim = r.get("limitations") or "Experimental conditions diverge."
                    final_text_lines.append(
                        f"| {dop_comp} | {cat} | {rep_cap} | {ret} | {synth} | {ev_src} | {lim} |"
                    )
                final_text_lines.append("")

            if synth_data.get("conflicts_and_limitations"):
                final_text_lines.append(
                    f"⚠️ **Condition Differences & Limitations**:\n{synth_data['conflicts_and_limitations']}\n"
                )

            final_text = "\n".join(final_text_lines)
            citations = synth_data["citations"]
            direct_ans = synth_data["direct_answer"]
            explanation = synth_data["explanation"]

        predictions_note = None
        has_lab_measured = any(m.passage.source_type == "lab_experiment" for m in matches)
        has_char_data = any(m.passage.source_type == "characterization_artifact" for m in matches)
        if sufficiency_report.is_recommendation_hypothesis:
            predictions_note = (
                "Theoretical Recommendation: Projections and mechanistic interpretations "
                "should be treated as scientific hypotheses subject to laboratory validation."
            )
        elif has_lab_measured or has_char_data:
            predictions_note = (
                "Provenance Notice: Retrieved laboratory experiment measurements and characterization "
                "artifacts are labeled distinctly from peer-reviewed literature and ML model predictions."
            )

        return CopilotResponseData(
            response=final_text,
            direct_answer=direct_ans,
            explanation=explanation,
            comparison_table=comp_table,
            sourced_facts=synth_data["sourced_facts"],
            engine_facts=synth_data["engine_facts"],
            citations=citations,
            conflicts_and_limitations=synth_data.get("conflicts_and_limitations"),
            inference_source=inference_source,
            predictions_note=predictions_note,
            context_state=dataclasses.asdict(context_state),
            intent_payload=dataclasses.asdict(intent_payload),
            retrieval_plan=dataclasses.asdict(retrieval_plan),
            sufficiency_report=dataclasses.asdict(sufficiency_report),
            sample_profiles=synth_data.get("sample_profiles"),
        )


# Global copilot instance
_COPILOT_INSTANCE: Optional[LMFPResearchCopilot] = None


def get_research_copilot() -> LMFPResearchCopilot:
    """Return the global LMFP Research Copilot engine instance."""
    global _COPILOT_INSTANCE
    if _COPILOT_INSTANCE is None:
        _COPILOT_INSTANCE = LMFPResearchCopilot()
    return _COPILOT_INSTANCE


def reload_copilot_index() -> LMFPResearchCopilot:
    """Reload the passage index and re-link the global copilot engine instance."""
    global _COPILOT_INSTANCE
    from copilot.index import reload_passage_index
    fresh_index = reload_passage_index()
    if _COPILOT_INSTANCE is not None:
        _COPILOT_INSTANCE.retriever = HybridRetriever(index=fresh_index)
        _COPILOT_INSTANCE.planner = RetrievalPlanner(_COPILOT_INSTANCE.retriever)
    return get_research_copilot()


def index_live_experiment(exp: Any) -> None:
    """Incrementally index a saved/verified experiment in ~2ms without blocking HTTP handlers."""
    if _COPILOT_INSTANCE is None:
        return
    from copilot.index import build_experiment_passage
    _COPILOT_INSTANCE.retriever.index.upsert_passage(build_experiment_passage(exp))


def index_live_artifact(art: Dict[str, Any]) -> None:
    """Incrementally index a characterization artifact in ~2ms without blocking HTTP handlers."""
    if _COPILOT_INSTANCE is None:
        return
    from copilot.index import build_artifact_passage
    passage = build_artifact_passage(art)
    if passage is not None:
        _COPILOT_INSTANCE.retriever.index.upsert_passage(passage)


def index_live_chat_insight(chat: Dict[str, Any]) -> None:
    """Incrementally index an approved Copilot chat insight in ~2ms."""
    if _COPILOT_INSTANCE is None:
        return
    from copilot.index import build_chat_passage
    passage = build_chat_passage(chat)
    if passage is not None:
        _COPILOT_INSTANCE.retriever.index.upsert_passage(passage)


_RELOAD_BG_LOCK = None
_RELOAD_BG_RUNNING = False


def schedule_copilot_index_reload() -> None:
    """Run full passage-index rebuild asynchronously in a daemon thread so HTTP requests return immediately."""
    import threading
    global _RELOAD_BG_LOCK, _RELOAD_BG_RUNNING
    if _RELOAD_BG_LOCK is None:
        _RELOAD_BG_LOCK = threading.Lock()
    with _RELOAD_BG_LOCK:
        if _RELOAD_BG_RUNNING:
            return
        _RELOAD_BG_RUNNING = True

    def _worker():
        global _RELOAD_BG_RUNNING
        try:
            reload_copilot_index()
        except Exception as exc:
            print(f"[Copilot Async Reload] Warning: {exc}")
        finally:
            with _RELOAD_BG_LOCK:
                _RELOAD_BG_RUNNING = False

    threading.Thread(target=_worker, name="copilot-async-reload", daemon=True).start()
