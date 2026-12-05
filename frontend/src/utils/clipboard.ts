/**
 * Robust clipboard utility with fallback for cross-browser copy operations.
 * Formats scientific responses including tables, citations, and formulas.
 */

export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;

  // 1. Modern Navigator Clipboard API
  if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      console.warn("navigator.clipboard.writeText failed, attempting execCommand fallback:", err);
    }
  }

  // 2. Safe Fallback via hidden textarea
  if (typeof document !== "undefined") {
    try {
      const textArea = document.createElement("textarea");
      textArea.value = text;
      textArea.style.position = "fixed";
      textArea.style.top = "0";
      textArea.style.left = "0";
      textArea.style.width = "2em";
      textArea.style.height = "2em";
      textArea.style.padding = "0";
      textArea.style.border = "none";
      textArea.style.outline = "none";
      textArea.style.boxShadow = "none";
      textArea.style.background = "transparent";
      document.body.appendChild(textArea);
      textArea.focus();
      textArea.select();

      const successful = document.execCommand("copy");
      document.body.removeChild(textArea);
      return successful;
    } catch (fallbackErr) {
      console.error("Clipboard copy fallback error:", fallbackErr);
      return false;
    }
  }

  return false;
}

/**
 * Cleanly format a full Copilot answer including tables, citations, and formulas for the clipboard.
 * Produces clean, publication-ready GitHub-Flavored Markdown without UI artifacts.
 */
export function formatAnswerForClipboard(msg: {
  text: string;
  direct_answer?: string;
  explanation?: string;
  comparison_table?: Array<any>;
  citations?: Array<any>;
  conflicts_and_limitations?: string;
  inference_source?: string;
  attached_doc_name?: string;
  attached_image_name?: string;
}): string {
  const parts: string[] = [];

  // 1. Direct Answer
  if (msg.direct_answer && msg.direct_answer.trim()) {
    parts.push(`### 🎯 Direct Answer\n\n${msg.direct_answer.trim()}`);
  }

  // 2. Main Scientific Explanation / Body (with deduplication of direct answer)
  let bodyText = msg.explanation || msg.text || "";
  if (msg.direct_answer && bodyText.includes(msg.direct_answer.trim())) {
    // Deduplicate: remove direct answer duplicate block
    bodyText = bodyText.replace(/^###\s*(?:🔬\s*)?(?:LMFP\s+Scientific\s+Evidence\s+Summary|Uploaded\s+Paper\s+Evidence\s+Analysis|Uploaded\s+Paper\s+Grounded\s+Analysis)\s*\n+/i, "");
    bodyText = bodyText.replace(/^\*{0,2}Direct Answer\*{0,2}:?\s*\n*[\s\S]*?(?=\n\n|\n\*{0,2}(?:Scientific|Evidence|\([2-9]\)|###|1\.|2\.))/i, "").trim();
  } else if (msg.direct_answer) {
    bodyText = bodyText.replace(/^###\s*(?:🔬\s*)?(?:LMFP\s+Scientific\s+Evidence\s+Summary|Uploaded\s+Paper\s+Evidence\s+Analysis|Uploaded\s+Paper\s+Grounded\s+Analysis)\s*\n+/i, "");
    bodyText = bodyText.replace(/^\*{0,2}Direct Answer\*{0,2}:?\s*\n*[\s\S]*?(?=\n\n|\n\*{0,2}(?:Scientific|Evidence|\([2-9]\)|###|1\.|2\.))/i, "").trim();
  }

  if (bodyText.trim() && bodyText.trim() !== msg.direct_answer?.trim()) {
    // If body text doesn't already have its own heading, provide one
    if (!bodyText.trim().startsWith("#")) {
      parts.push(`### 🔬 Evidence from Literature & Scientific Interpretation\n\n${bodyText.trim()}`);
    } else {
      parts.push(bodyText.trim());
    }
  }

  // 3. Multi-Paper / Candidate Comparison Table (if not already embedded in bodyText)
  const hasEmbeddedTable = bodyText && /\|.+\|/.test(bodyText);
  if (msg.comparison_table && msg.comparison_table.length > 0 && !hasEmbeddedTable) {
    const tableLines: string[] = ["### 📊 Evidence Comparison Matrix\n"];
    tableLines.push("| Study / Paper | Composition / Formula | Dopant Chemistry | 0.1C Capacity | 1C / 5C Rate | Retention |");
    tableLines.push("|:---|:---|:---|:---|:---|:---|");
    for (const row of msg.comparison_table) {
      const pid = row.paper_id || "-";
      const comp = row.composition || row.sample || "-";
      const dop = row.dopant || "-";
      const c01 = row.capacity_0_1c || row.reported_capacity || "-";
      const c5 = row.capacity_5c || row.capacity_1c || "-";
      const ret = row.retention || row.cycling_retention || "-";
      tableLines.push(`| ${pid} | ${comp} | ${dop} | ${c01} | ${c5} | ${ret} |`);
    }
    parts.push(tableLines.join("\n"));
  }

  // 4. Evidence Citations (Separated by Uploaded Paper vs ECMT Master Literature)
  if (msg.citations && msg.citations.length > 0) {
    const uploadedCites = msg.citations.filter(
      (c: any) => c.source_collection === "Uploaded Paper" || c.paper_id?.includes("Uploaded") || c.doi?.includes("Uploaded")
    );
    const masterCites = msg.citations.filter((c: any) => !uploadedCites.includes(c));

    const citeSections: string[] = ["### 📚 Evidence Citations & Source References"];

    if (uploadedCites.length > 0) {
      citeSections.push("\n#### 📄 Uploaded Document References (Extracted from user attachments)");
      uploadedCites.forEach((c: any, idx: number) => {
        const title = c.title || c.paper_id || "Uploaded Document";
        const author = c.author && c.author !== "Not declared in PDF headers" ? ` by ${c.author}` : "";
        const journal = c.journal ? ` · ${c.journal}` : "";
        const year = c.year ? ` (${c.year})` : "";
        const doi = c.doi && c.doi.startsWith("10.") ? ` · https://doi.org/${c.doi}` : (c.doi ? ` · DOI: ${c.doi}` : "");
        const page = c.page_number ? ` · Page ${c.page_number}` : "";
        const quote = c.evidence_quote ? `\n  > "${c.evidence_quote}"` : "";
        citeSections.push(`[${idx + 1}] **${title}**${author}${journal}${year}${page}${doi}${quote}`);
      });
    }

    if (masterCites.length > 0) {
      citeSections.push("\n#### 📚 ECMT Master Literature References (1,215 peer-reviewed benchmark records)");
      masterCites.forEach((c: any, idx: number) => {
        const title = c.title ? ` · "${c.title}"` : "";
        const pid = c.paper_id || "Reference";
        const author = c.author && c.author !== "Literature Authors" ? ` by ${c.author}` : "";
        const journal = c.journal ? ` · ${c.journal}` : "";
        const year = c.year ? ` (${c.year})` : "";
        const doi = c.doi && c.doi.startsWith("10.") ? ` · https://doi.org/${c.doi}` : (c.doi ? ` · DOI: ${c.doi}` : "");
        const page = c.page_number ? ` · Page ${c.page_number}` : "";
        const quote = c.evidence_quote ? `\n  > "${c.evidence_quote}"` : "";
        citeSections.push(`[${idx + 1}] **${pid}**${title}${author}${journal}${year}${page}${doi}${quote}`);
      });
    }

    parts.push(citeSections.join("\n"));
  }

  // 5. Limitations & Boundary Notes
  if (msg.conflicts_and_limitations) {
    parts.push(`### ⚠️ Condition Differences & Limitations\n\n${msg.conflicts_and_limitations.trim()}`);
  }

  // 6. Source Attribution
  if (msg.inference_source) {
    parts.push(`---\n*Inference Source: ${msg.inference_source}*`);
  }

  return parts.join("\n\n").trim();
}
