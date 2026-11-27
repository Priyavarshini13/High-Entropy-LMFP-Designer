import React, { useState, useEffect, useRef } from "react";
import {
  api,
  type CopilotResponse,
  type ResearchGapItem,
  type ScientificConflictItem,
  type ScientificHypothesisItem,
  type UploadedCopilotDoc,
} from "../api";
import { copyToClipboard, formatAnswerForClipboard } from "../utils/clipboard";

interface Message {
  id?: string;
  sender: "user" | "copilot";
  text: string;
  direct_answer?: string;
  explanation?: string;
  comparison_table?: Array<{
    paper_id: string;
    sample: string;
    composition: string;
    dopant: string;
    capacity_0_1c: string;
    capacity_1c: string;
    capacity_5c: string;
    retention: string;
  }>;
  citations?: Array<{
    paper_id: string;
    page_number: number;
    sample_label?: string;
    evidence_quote: string;
  }>;
  conflicts_and_limitations?: string;
  inference_source?: string;
  attached_doc_id?: string;
  attached_doc_name?: string;
  attached_doc_type?: string;
  attached_image_url?: string;
  attached_image_name?: string;
  timestamp: string;
  is_error?: boolean;
  retry_query?: string;
}

interface CopilotChatViewProps {
  onNavigate?: (section: string) => void;
}

export const CopilotChatView: React.FC<CopilotChatViewProps> = ({ onNavigate }) => {
  const [activeTab, setActiveTab] = useState<"chat" | "discovery">(() => {
    if (typeof window !== "undefined" && (window.location.hash.includes("disc") || window.location.hash.includes("frontier"))) {
      return "discovery";
    }
    return "chat";
  });

  // Chat Session ID for document persistence
  const [sessionId] = useState<string>(
    () => `copilot-session-${Date.now()}-${Math.random().toString(36).substring(2, 7)}`
  );

  // Chat Messages State
  const [messages, setMessages] = useState<Message[]>([
    {
      sender: "copilot",
      text: "How can I assist your LMFP research today? Upload a research paper (PDF, DOCX, TXT) or characterization image (PNG, JPG, WEBP), or ask about dopant effects, high-rate kinetics, phase stability, and literature benchmarks.",
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    },
  ]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadingStage, setLoadingStage] = useState<string>("Searching scientific sources…");
  const [lastSubmittedQuery, setLastSubmittedQuery] = useState<string>("");

  useEffect(() => {
    if (!loading) {
      setLoadingStage("Searching scientific sources…");
      return;
    }
    const stages = [
      "Searching scientific sources…",
      "Retrieving relevant literature…",
      "Analyzing retrieved evidence…",
      "Synthesizing grounded response…",
    ];
    let idx = 0;
    setLoadingStage(stages[0]);
    const timer = setInterval(() => {
      idx = (idx + 1) % stages.length;
      setLoadingStage(stages[idx]);
    }, 2800);
    return () => clearInterval(timer);
  }, [loading]);

  // Attachment & Upload State
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [uploadedDoc, setUploadedDoc] = useState<UploadedCopilotDoc | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const chatBottomRef = useRef<HTMLDivElement>(null);

  // Auto-scroll on new messages
  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  const quickPrompts = [
    "How does Mg doping influence rate capability at 5C?",
    "Compare Mg-, Ti-, and Co-doped LMFP rate kinetics",
    "What crystal structure and space group is confirmed in srep26686?",
    "What are the reported mechanisms of Mn dissolution?",
  ];

  // Discovery State
  const [discoveryQuery, setDiscoveryQuery] = useState("");
  const [discoveryFilter, setDiscoveryFilter] = useState<"gaps" | "conflicts" | "hypotheses">("gaps");
  const [gaps, setGaps] = useState<ResearchGapItem[]>([]);
  const [conflicts, setConflicts] = useState<ScientificConflictItem[]>([]);
  const [hypotheses, setHypotheses] = useState<ScientificHypothesisItem[]>([]);
  const [loadingDiscovery, setLoadingDiscovery] = useState(false);

  const loadDiscoveryData = async (dopant?: string) => {
    setLoadingDiscovery(true);
    try {
      const [gapsRes, conflictsRes, hypRes] = await Promise.all([
        api.getResearchGaps({ dopant: dopant || undefined }),
        api.getScientificConflicts({ dopant: dopant || undefined }),
        api.getScientificHypotheses({ dopant: dopant || undefined }),
      ]);
      setGaps(gapsRes.gaps || []);
      setConflicts(conflictsRes || []);
      setHypotheses(hypRes.hypotheses || []);
    } catch (err) {
      console.error("Discovery load error:", err);
    } finally {
      setLoadingDiscovery(false);
    }
  };

  useEffect(() => {
    if (activeTab === "discovery" && gaps.length === 0) {
      loadDiscoveryData();
    }
  }, [activeTab]);

  // File Selection and Upload Handler
  const handleProcessFile = async (file: File) => {
    setUploadError(null);

    // 1. Validate file size (25MB limit)
    const MAX_SIZE = 25 * 1024 * 1024;
    if (file.size > MAX_SIZE) {
      setUploadError(`File exceeds 25 MB limit (${(file.size / (1024 * 1024)).toFixed(1)} MB). Please select a file under 25 MB.`);
      return;
    }

    // 2. Validate format
    const allowed = [".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".webp"];
    const ext = "." + file.name.split(".").pop()?.toLowerCase();
    if (!allowed.includes(ext)) {
      setUploadError(`Unsupported format (${ext}). Supported formats: PDF, DOCX, TXT research papers and PNG, JPG, WEBP images.`);
      return;
    }

    setSelectedFile(file);

    // Handle image preview
    const isImg = file.type.startsWith("image/") || [".png", ".jpg", ".jpeg", ".webp"].includes(ext);
    if (isImg) {
      const objectUrl = URL.createObjectURL(file);
      setPreviewUrl(objectUrl);
    } else {
      setPreviewUrl(null);
    }

    // 3. Perform upload & extraction
    setUploading(true);
    try {
      const doc = await api.uploadCopilotDocument(file, sessionId);
      setUploadedDoc(doc);
      setUploadError(null);
    } catch (err: any) {
      console.error("Document upload error:", err);
      setUploadError(err.message || "Failed to parse document. Please check the file and try again.");
    } finally {
      setUploading(false);
    }
  };

  const handleFileInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      handleProcessFile(file);
    }
  };

  const handleRemoveAttachment = () => {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
    setSelectedFile(null);
    setUploadedDoc(null);
    setPreviewUrl(null);
    setUploadError(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(true);
  };

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const files = e.dataTransfer.files;
    if (files && files.length > 0) {
      handleProcessFile(files[0]);
    }
  };

  // Copy Question Action
  const handleCopyQuestion = async (text: string, msgKey: string) => {
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopiedId(msgKey);
      setTimeout(() => setCopiedId(null), 2000);
    }
  };

  // Copy Answer Action
  const handleCopyAnswer = async (msg: Message, msgKey: string) => {
    const formatted = formatAnswerForClipboard({
      text: msg.text,
      direct_answer: msg.direct_answer,
      explanation: msg.explanation,
      comparison_table: msg.comparison_table,
      citations: msg.citations,
      conflicts_and_limitations: msg.conflicts_and_limitations,
      inference_source: msg.inference_source,
      attached_doc_name: msg.attached_doc_name,
      attached_image_name: msg.attached_image_name,
    });
    const ok = await copyToClipboard(formatted);
    if (ok) {
      setCopiedId(msgKey);
      setTimeout(() => setCopiedId(null), 2000);
    }
  };

  const handleSendMessage = async (textToSend?: string) => {
    const query = (textToSend || input).trim();
    if ((!query && !uploadedDoc) || loading || uploading) return;

    let actualQuery = query;
    if (!actualQuery && uploadedDoc) {
      if (uploadedDoc.doc_type === "paper") {
        actualQuery = `Summarize ${uploadedDoc.filename} and extract reported capacity, dopants, and cycling performance.`;
      } else {
        actualQuery = `Analyze this characterization image (${uploadedDoc.filename}) and describe its key features and phases.`;
      }
    }

    const currentDoc = uploadedDoc;
    const currentPreview = previewUrl;

    const userMsg: Message = {
      sender: "user",
      text: actualQuery,
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      attached_doc_id: currentDoc?.doc_id,
      attached_doc_name: currentDoc?.filename,
      attached_doc_type: currentDoc?.file_type,
      attached_image_url: currentDoc?.image_url || (currentPreview ? currentPreview : undefined),
    };

    setMessages((prev) => [...prev, userMsg]);
    setLastSubmittedQuery(actualQuery);
    if (!textToSend) setInput("");

    // Clear active attachment widget state (backend retains document in session)
    setSelectedFile(null);
    setUploadedDoc(null);
    setPreviewUrl(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
    setLoading(true);

    try {
      const historyPayload = messages.slice(-4).map((m) => ({
        sender: m.sender,
        text: m.text,
      }));

      const res: CopilotResponse = await api.chatCopilot(
        actualQuery,
        undefined,
        historyPayload,
        currentDoc?.image_url,
        currentDoc?.filename,
        sessionId,
        currentDoc?.doc_id,
        currentDoc?.filename
      );

      const copilotMsg: Message = {
        sender: "copilot",
        text: res.response,
        direct_answer: res.direct_answer,
        explanation: res.explanation,
        comparison_table: res.comparison_table,
        citations: res.citations,
        conflicts_and_limitations: res.conflicts_and_limitations,
        inference_source: res.inference_source,
        attached_doc_id: res.attached_doc_id || currentDoc?.doc_id,
        attached_doc_name: res.attached_doc_name || currentDoc?.filename,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      setMessages((prev) => [...prev, copilotMsg]);
    } catch (err: any) {
      const errorMsg: Message = {
        sender: "copilot",
        text: `Unable to complete research query: ${err.message || "Network or service error."}`,
        is_error: true,
        retry_query: actualQuery,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      setMessages((prev) => [...prev, errorMsg]);
    } finally {
      setLoading(false);
    }
  };

  const handleSendToDesigner = (m: Message) => {
    let formula = "LiMn0.7Fe0.24Mg0.06PO4";
    if (m.citations && m.citations.length > 0 && m.citations[0].sample_label && m.citations[0].sample_label.includes("Li")) {
      formula = m.citations[0].sample_label;
    } else if (m.comparison_table && m.comparison_table.length > 0 && m.comparison_table[0].composition && m.comparison_table[0].composition.includes("Li")) {
      formula = m.comparison_table[0].composition;
    } else {
      const match = m.text.match(/Li[A-Za-z0-9\._\(\)]+PO4/);
      if (match) formula = match[0];
    }

    try {
      sessionStorage.setItem(
        "ecmt_shared_candidate",
        JSON.stringify({
          name: "Paper Candidate",
          formula_string: formula,
          mn_ratio: 0.7,
          fe_ratio: 0.24,
          dopants: [{ element: "Mg", molar_ratio: 0.06 }],
        })
      );
      window.dispatchEvent(new CustomEvent("ecmt_candidate_selected", { detail: { formula_string: formula } }));
    } catch {}

    if (onNavigate) {
      onNavigate("Materials Designer");
    }
  };

  const renderFormattedText = (text: string) => {
    if (!text) return null;
    const lines = text.split("\n");
    return lines.map((line, lIdx) => {
      const trimmed = line.trim();
      if (trimmed.startsWith("### ")) {
        return (
          <h4 key={lIdx} style={{ fontSize: "13px", fontWeight: 700, margin: "10px 0 4px", color: "var(--text-main)" }}>
            {trimmed.replace(/^###\s*/, "")}
          </h4>
        );
      }
      if (trimmed.startsWith("• ")) {
        return (
          <div key={lIdx} style={{ marginLeft: "8px", marginBottom: "3px", color: "var(--text-secondary)" }}>
            {trimmed}
          </div>
        );
      }
      return (
        <div key={lIdx} style={{ minHeight: trimmed ? "auto" : "6px", marginBottom: "2px" }}>
          {line}
        </div>
      );
    });
  };

  return (
    <div className="view-container">
      {/* Hidden File Input */}
      <input
        type="file"
        ref={fileInputRef}
        style={{ display: "none" }}
        accept=".pdf,.docx,.txt,.png,.jpg,.jpeg,.webp"
        onChange={handleFileInputChange}
      />

      {/* Header with Mode Switcher */}
      <section className="section-heading" style={{ marginBottom: "16px" }}>
        <div>
          <h2>Research Copilot &amp; Discovery</h2>
          <p>Evidence-grounded assistant, research paper analysis, and cross-study literature discovery across 1,215 curated records.</p>
        </div>
        <div style={{ display: "flex", gap: "6px" }}>
          <button
            type="button"
            className={`tab-pill ${activeTab === "chat" ? "active" : ""}`}
            style={{ fontSize: "12px", padding: "6px 14px" }}
            onClick={() => setActiveTab("chat")}
          >
            💬 Copilot Chat
          </button>
          <button
            type="button"
            className={`tab-pill ${activeTab === "discovery" ? "active" : ""}`}
            style={{ fontSize: "12px", padding: "6px 14px" }}
            onClick={() => setActiveTab("discovery")}
          >
            🔬 Discovery Studio
          </button>
        </div>
      </section>

      {/* =========================================================================
          TAB 1: CLEAN COPILOT CHAT
          ========================================================================= */}
      {activeTab === "chat" && (
        <div>
          {/* Suggested Question Chips */}
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", marginBottom: "14px" }}>
            <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", alignSelf: "center" }}>
              SUGGESTED:
            </span>
            {quickPrompts.map((q, idx) => (
              <button
                key={idx}
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ fontSize: "11px", padding: "4px 10px" }}
                onClick={() => handleSendMessage(q)}
                disabled={loading}
              >
                {q}
              </button>
            ))}
          </div>

          {/* Chat Messages Card */}
          <div
            className="card"
            style={{
              minHeight: "420px",
              maxHeight: "560px",
              overflowY: "auto",
              padding: "18px",
              display: "flex",
              flexDirection: "column",
              gap: "16px",
              marginBottom: "14px",
              background: "var(--bg-card)",
            }}
          >
            {messages.map((m, idx) => {
              const isUser = m.sender === "user";
              const msgKey = `msg-${idx}`;
              const isCopied = copiedId === msgKey;

              return (
                <div
                  key={idx}
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    alignItems: isUser ? "flex-end" : "flex-start",
                    width: "100%",
                  }}
                >
                  <div
                    style={{
                      maxWidth: isUser ? "75%" : "88%",
                      padding: isUser ? "12px 18px" : "18px 22px",
                      borderRadius: "12px",
                      background: isUser
                        ? "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)"
                        : "var(--bg-card)",
                      color: isUser ? "#ffffff" : "var(--text-main)",
                      border: isUser ? "none" : "1px solid var(--border)",
                      boxShadow: "0 2px 10px rgba(0,0,0,0.04)",
                      position: "relative",
                    }}
                  >
                    {/* User Attached Document or Image Badge */}
                    {isUser && m.attached_doc_name && (
                      <div
                        style={{
                          marginBottom: "8px",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "6px",
                          background: "rgba(255, 255, 255, 0.18)",
                          padding: "3px 8px",
                          borderRadius: "6px",
                          fontSize: "11px",
                          color: "#ffffff",
                        }}
                      >
                        <span>📄</span>
                        <span style={{ fontWeight: 600 }}>{m.attached_doc_name}</span>
                        {m.attached_doc_type && (
                          <span style={{ fontSize: "9.5px", opacity: 0.85, textTransform: "uppercase" }}>
                            ({m.attached_doc_type})
                          </span>
                        )}
                      </div>
                    )}

                    {/* User Attached Image Thumbnail */}
                    {isUser && m.attached_image_url && (
                      <div style={{ marginBottom: "8px" }}>
                        <img
                          src={m.attached_image_url}
                          alt="Attached characterization"
                          style={{
                            maxWidth: "240px",
                            maxHeight: "150px",
                            borderRadius: "6px",
                            objectFit: "cover",
                            border: "1px solid rgba(255, 255, 255, 0.3)",
                            display: "block",
                          }}
                        />
                      </div>
                    )}

                    {/* Direct Answer Box for Copilot */}
                    {!isUser && m.direct_answer && (
                      <div
                        style={{
                          background: "var(--primary-subtle)",
                          borderLeft: "3px solid var(--primary)",
                          padding: "10px 14px",
                          borderRadius: "6px",
                          marginBottom: "12px",
                        }}
                      >
                        <strong
                          style={{
                            fontSize: "11px",
                            color: "var(--primary)",
                            display: "block",
                            textTransform: "uppercase",
                            letterSpacing: "0.5px",
                          }}
                        >
                          Direct Answer
                        </strong>
                        <div
                          style={{
                            fontSize: "13.5px",
                            fontWeight: 600,
                            color: "var(--text-main)",
                            marginTop: "2px",
                            lineHeight: "1.5",
                          }}
                        >
                          {m.direct_answer}
                        </div>
                      </div>
                    )}

                    {/* Main Text */}
                    <div style={{ fontSize: "13.5px", lineHeight: "1.55" }}>
                      {!isUser ? renderFormattedText(m.text) : <span style={{ whiteSpace: "pre-line" }}>{m.text}</span>}
                    </div>

                    {/* Multi-Paper Comparison Table if available */}
                    {!isUser && m.comparison_table && m.comparison_table.length > 0 && (
                      <div style={{ marginTop: "14px", overflowX: "auto" }}>
                        <div
                          style={{
                            fontSize: "10.5px",
                            fontWeight: 700,
                            color: "var(--text-muted)",
                            textTransform: "uppercase",
                            marginBottom: "6px",
                            letterSpacing: "0.4px",
                          }}
                        >
                          EVIDENCE COMPARISON
                        </div>
                        <table className="data-table" style={{ fontSize: "11.5px", width: "100%", color: "#0f172a" }}>
                          <thead>
                            <tr style={{ background: "var(--bg-subtle)" }}>
                              <th style={{ color: "#0f172a" }}>Paper</th>
                              <th style={{ color: "#0f172a" }}>Composition</th>
                              <th style={{ color: "#0f172a" }}>0.1C</th>
                              <th style={{ color: "#0f172a" }}>2C / 5C</th>
                              <th style={{ color: "#0f172a" }}>Retention</th>
                            </tr>
                          </thead>
                          <tbody>
                            {m.comparison_table.map((row, rIdx) => (
                              <tr key={rIdx}>
                                <td style={{ color: "#0f172a" }}><strong>{row.paper_id}</strong></td>
                                <td style={{ color: "#0f172a" }}><code>{row.composition}</code></td>
                                <td style={{ color: "#0f172a", fontWeight: 600 }}>{row.capacity_0_1c}</td>
                                <td style={{ color: "#0f172a", fontWeight: 600 }}>{row.capacity_5c || row.capacity_1c || "—"}</td>
                                <td style={{ color: "#0f172a", fontWeight: 600 }}>{row.retention}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}

                    {/* Evidence Citations */}
                    {!isUser && m.citations && m.citations.length > 0 && (
                      <div style={{ marginTop: "12px", paddingTop: "8px", borderTop: "1px solid var(--border)" }}>
                        <span style={{ fontSize: "10.5px", fontWeight: 700, color: "var(--text-muted)", display: "block", marginBottom: "4px" }}>
                          CITATIONS &amp; GROUNDED EVIDENCE:
                        </span>
                        {m.citations.map((c, cIdx) => (
                          <div key={cIdx} style={{ fontSize: "11.5px", color: "var(--text-secondary)", marginBottom: "4px", lineHeight: "1.4" }}>
                            <strong style={{ color: "var(--primary)" }}>{c.paper_id}</strong> (Page {c.page_number}): "{c.evidence_quote}"
                          </div>
                        ))}
                      </div>
                    )}

                    {/* Action Bar: Copy Actions & Workflows */}
                    <div
                      style={{
                        marginTop: "12px",
                        paddingTop: "8px",
                        borderTop: isUser ? "1px solid rgba(255,255,255,0.2)" : "1px solid var(--border)",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: "6px",
                      }}
                    >
                      {/* Left: Module Actions for Copilot */}
                      {!isUser && onNavigate ? (
                        <div style={{ display: "flex", gap: "6px" }}>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: "10.5px", padding: "3px 8px" }}
                            onClick={() => handleSendToDesigner(m)}
                          >
                            ⚗ Send to Designer
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: "10.5px", padding: "3px 8px" }}
                            onClick={() => onNavigate("Property Prediction")}
                          >
                            ⌁ Simulate (ML)
                          </button>
                        </div>
                      ) : <div />}

                      {/* Right: Copy Button */}
                      <div>
                        {isUser ? (
                          <button
                            type="button"
                            onClick={() => handleCopyQuestion(m.text, msgKey)}
                            style={{
                              background: "rgba(255,255,255,0.2)",
                              border: "none",
                              color: "#ffffff",
                              borderRadius: "4px",
                              padding: "2px 8px",
                              fontSize: "11px",
                              cursor: "pointer",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: "4px",
                            }}
                            title="Copy user question to clipboard"
                          >
                            <span>{isCopied ? "✓ Copied" : "📋 Copy"}</span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => handleCopyAnswer(m, msgKey)}
                            className="btn btn-secondary btn-sm"
                            style={{
                              fontSize: "11px",
                              padding: "3px 9px",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: "4px",
                              color: isCopied ? "#16a34a" : "var(--text-main)",
                              fontWeight: isCopied ? 600 : 500,
                            }}
                            title="Copy formatted answer with tables and citations"
                          >
                            <span>{isCopied ? "✓ Copied" : "📋 Copy Answer"}</span>
                          </button>
                        )}
                      </div>
                    </div>
                    {/* Error State with Retry Button */}
                    {m.is_error && (
                      <div style={{ marginTop: "10px", display: "flex", gap: "8px", alignItems: "center" }}>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => handleSendMessage(m.retry_query || lastSubmittedQuery)}
                          disabled={loading}
                          style={{
                            fontSize: "11.5px",
                            padding: "4px 12px",
                            display: "inline-flex",
                            alignItems: "center",
                            gap: "6px",
                            borderColor: "#fca5a5",
                            color: "#dc2626",
                            background: "#fef2f2",
                            fontWeight: 600,
                          }}
                        >
                          <span>↻</span>
                          <span>Retry Query</span>
                        </button>
                      </div>
                    )}
                  </div>

                  <span style={{ fontSize: "10px", color: "var(--text-muted)", marginTop: "4px", marginInline: "6px" }}>
                    {m.timestamp}
                  </span>
                </div>
              );
            })}

            {loading && (
              <div
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: "10px",
                  padding: "10px 16px",
                  borderRadius: "10px",
                  background: "var(--bg-card)",
                  border: "1px solid var(--border)",
                  boxShadow: "0 2px 8px rgba(0,0,0,0.04)",
                  width: "fit-content",
                }}
              >
                <div className="spinner" style={{ width: 14, height: 14 }} />
                <span style={{ fontSize: "12.5px", color: "var(--text-secondary)", fontWeight: 500 }}>
                  {loadingStage}
                </span>
                <span style={{ fontSize: "11px", color: "var(--primary)", letterSpacing: "2px" }}>
                  ●●●
                </span>
              </div>
            )}

            <div ref={chatBottomRef} />
          </div>

          {/* Attachment Preview Card if Selected, Uploading, or Error */}
          {(selectedFile || uploading || uploadError) && (
            <div
              style={{
                marginBottom: "10px",
                padding: "10px 14px",
                borderRadius: "8px",
                background: uploadError ? "#fef2f2" : "#f0fdf4",
                border: uploadError ? "1px solid #fecaca" : "1px solid #bbf7d0",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "12px",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
                {previewUrl ? (
                  <img
                    src={previewUrl}
                    alt="Preview"
                    style={{ width: "32px", height: "32px", borderRadius: "4px", objectFit: "cover" }}
                  />
                ) : (
                  <span style={{ fontSize: "20px" }}>
                    {selectedFile?.name.endsWith(".pdf") ? "📄" : selectedFile?.name.endsWith(".docx") ? "📝" : "📋"}
                  </span>
                )}
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                    <span
                      style={{
                        fontSize: "12px",
                        fontWeight: 600,
                        color: uploadError ? "#991b1b" : "#166534",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                        maxWidth: "260px",
                      }}
                    >
                      {selectedFile?.name || "Attached file"}
                    </span>
                    <span
                      style={{
                        fontSize: "10px",
                        fontWeight: 700,
                        padding: "1px 6px",
                        borderRadius: "4px",
                        background: uploadError ? "#fee2e2" : "#dcfce7",
                        color: uploadError ? "#dc2626" : "#15803d",
                        textTransform: "uppercase",
                      }}
                    >
                      {selectedFile?.name.split(".").pop()?.toUpperCase() || "DOC"}
                    </span>
                    {selectedFile && (
                      <span style={{ fontSize: "11px", color: "var(--text-muted)" }}>
                        ({(selectedFile.size / 1024).toFixed(0)} KB)
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: "11.5px", marginTop: "2px", color: uploadError ? "#dc2626" : "#15803d" }}>
                    {uploading && (
                      <span style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                        <span className="spinner" style={{ width: 10, height: 10 }} />
                        Uploading &amp; extracting scientific entities...
                      </span>
                    )}
                    {!uploading && uploadedDoc && (
                      <span>
                        ✓ Successfully processed · {uploadedDoc.total_pages} page(s) extracted
                        {uploadedDoc.detected_entities?.dopants && uploadedDoc.detected_entities.dopants.length > 0 && (
                          <span style={{ marginLeft: "6px", color: "var(--primary)" }}>
                            (Dopants: {uploadedDoc.detected_entities.dopants.slice(0, 3).join(", ")})
                          </span>
                        )}
                      </span>
                    )}
                    {uploadError && <span>⚠️ {uploadError}</span>}
                  </div>
                </div>
              </div>

              <button
                type="button"
                onClick={handleRemoveAttachment}
                style={{
                  background: "#fee2e2",
                  border: "none",
                  color: "#ef4444",
                  width: "22px",
                  height: "22px",
                  borderRadius: "50%",
                  cursor: "pointer",
                  fontWeight: 700,
                  fontSize: "12px",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  flexShrink: 0,
                }}
                title="Remove attached file"
              >
                ✕
              </button>
            </div>
          )}

          {/* Question Input Container with Attachment Button & Drag-and-Drop */}
          <div
            className="chat-input-row"
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            style={{
              display: "flex",
              gap: "8px",
              padding: dragOver ? "6px" : "0",
              borderRadius: "8px",
              border: dragOver ? "2px dashed var(--primary)" : "none",
              backgroundColor: dragOver ? "var(--primary-subtle)" : "transparent",
              transition: "all 0.15s ease",
            }}
          >
            {/* Attachment Button */}
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => fileInputRef.current?.click()}
              disabled={loading || uploading}
              style={{
                padding: "8px 12px",
                fontSize: "15px",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                borderRadius: "6px",
              }}
              title="Upload research paper (PDF, DOCX, TXT) or image (PNG, JPG, WEBP)"
            >
              📎
            </button>

            <input
              type="text"
              className="input-field"
              placeholder={
                uploadedDoc
                  ? `Ask a scientific question about ${uploadedDoc.filename} (e.g. 'Summarize reported capacity and dopants')...`
                  : "Ask a scientific question or drag & drop a PDF paper here..."
              }
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  e.stopPropagation();
                  handleSendMessage();
                }
              }}
              disabled={loading || uploading}
              style={{ flex: 1, padding: "8px 12px", fontSize: "13px" }}
            />
            <button
              type="button"
              className="btn btn-primary"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                handleSendMessage();
              }}
              disabled={loading || uploading || (!input.trim() && !uploadedDoc)}
              style={{ padding: "8px 18px", fontWeight: 600, display: "flex", alignItems: "center", gap: "6px" }}
            >
              <span>Send</span>
              <span>➔</span>
            </button>
          </div>
        </div>
      )}

      {/* =========================================================================
          TAB 2: SIMPLIFIED DISCOVERY STUDIO
          ========================================================================= */}
      {activeTab === "discovery" && (
        <div>
          {/* Search / Question Bar */}
          <div className="card" style={{ padding: "14px 18px", marginBottom: "14px" }}>
            <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
              <input
                type="text"
                className="input-field"
                placeholder="Filter by research question or element (e.g. Mg, Ti, 55°C)..."
                value={discoveryQuery}
                onChange={(e) => setDiscoveryQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    e.stopPropagation();
                    loadDiscoveryData(discoveryQuery);
                  }
                }}
                style={{ flex: 1, padding: "6px 10px", fontSize: "12px" }}
              />
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => loadDiscoveryData(discoveryQuery)}
                disabled={loadingDiscovery}
              >
                {loadingDiscovery ? "Analyzing..." : "Analyze Evidence ➔"}
              </button>
              {discoveryQuery && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => {
                    setDiscoveryQuery("");
                    loadDiscoveryData();
                  }}
                >
                  Reset
                </button>
              )}
            </div>
          </div>

          {/* Simple 3 Tabs for Results */}
          <div style={{ display: "flex", gap: "8px", marginBottom: "14px" }}>
            <button
              type="button"
              className={`tab-pill ${discoveryFilter === "gaps" ? "active" : ""}`}
              onClick={() => setDiscoveryFilter("gaps")}
            >
              Literature Gaps ({gaps.length})
            </button>
            <button
              type="button"
              className={`tab-pill ${discoveryFilter === "conflicts" ? "active" : ""}`}
              onClick={() => setDiscoveryFilter("conflicts")}
            >
              Scientific Conflicts ({conflicts.length})
            </button>
            <button
              type="button"
              className={`tab-pill ${discoveryFilter === "hypotheses" ? "active" : ""}`}
              onClick={() => setDiscoveryFilter("hypotheses")}
            >
              Formulated Hypotheses ({hypotheses.length})
            </button>
          </div>

          {/* Results List */}
          {loadingDiscovery ? (
            <div className="loading-state">
              <div className="spinner" />
              <p>Analyzing evidence across 1,215 records...</p>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
              {/* Gaps List */}
              {discoveryFilter === "gaps" && (
                gaps.length > 0 ? (
                  gaps.map((gap) => (
                    <div key={gap.gap_id} className="card" style={{ padding: "14px 18px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "4px" }}>
                        <div>
                          <span className="badge badge-purple" style={{ marginRight: "6px" }}>{gap.gap_id}</span>
                          <strong style={{ fontSize: "13px", color: "#0f172a" }}>{gap.title}</strong>
                        </div>
                        {onNavigate && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            style={{ fontSize: "10px", padding: "3px 8px" }}
                            onClick={() => onNavigate("Materials Designer")}
                          >
                            Design Formula ➔
                          </button>
                        )}
                      </div>
                      <p style={{ fontSize: "12px", color: "#475569", margin: "4px 0 6px" }}>{gap.description}</p>
                      <div style={{ fontSize: "11px", color: "var(--primary)", fontStyle: "italic" }}>
                        "{gap.scientific_question}"
                      </div>
                    </div>
                  ))
                ) : (
                  <div className="empty-state">
                    <p>No literature gaps found for query "{discoveryQuery}". Click Reset to view all.</p>
                  </div>
                )
              )}

              {/* Conflicts List */}
              {discoveryFilter === "conflicts" && (
                conflicts.length > 0 ? (
                  conflicts.map((c) => (
                    <div key={c.conflict_id} className="card" style={{ padding: "14px 18px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                        <div>
                          <span className="badge badge-amber" style={{ marginRight: "6px" }}>{c.conflict_id}</span>
                          <strong style={{ fontSize: "13px", color: "#0f172a" }}>{c.title || c.topic}</strong>
                        </div>
                      </div>
                      <p style={{ fontSize: "12px", color: "#475569", margin: "4px 0 6px" }}>{c.divergence_description}</p>
                      <div style={{ fontSize: "11px", color: "#166534" }}>
                        <strong>Reconciliation:</strong> {c.suggested_resolution || c.reconciliation_hypothesis}
                      </div>
                    </div>
                  ))
                ) : (
                  <div className="empty-state">
                    <p>No scientific conflicts found for query "{discoveryQuery}". Click Reset to view all.</p>
                  </div>
                )
              )}

              {/* Hypotheses List */}
              {discoveryFilter === "hypotheses" && (
                hypotheses.length > 0 ? (
                  hypotheses.map((h) => (
                    <div key={h.hypothesis_id} className="card" style={{ padding: "14px 18px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                        <div>
                          <span className="badge badge-green" style={{ marginRight: "6px" }}>{h.hypothesis_id}</span>
                          <strong style={{ fontSize: "13px", color: "#0f172a" }}>{h.hypothesis_statement}</strong>
                        </div>
                        {onNavigate && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            style={{ fontSize: "10px", padding: "3px 8px" }}
                            onClick={() => onNavigate("Materials Designer")}
                          >
                            Test in Designer ➔
                          </button>
                        )}
                      </div>
                      <div style={{ fontSize: "11px", color: "#475569", marginTop: "4px" }}>
                        Candidate: <code>{h.experimental_protocol.candidate_composition}</code>
                      </div>
                    </div>
                  ))
                ) : (
                  <div className="empty-state">
                    <p>No hypotheses formulated under query "{discoveryQuery}". Click Reset to view all.</p>
                  </div>
                )
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
