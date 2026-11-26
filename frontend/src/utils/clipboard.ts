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
  if (msg.direct_answer) {
    parts.push(`DIRECT ANSWER:\n${msg.direct_answer.trim()}`);
  }

  // 2. Main Scientific Explanation / Text
  if (msg.explanation && msg.explanation !== msg.direct_answer) {
    parts.push(`SCIENTIFIC EXPLANATION:\n${msg.explanation.trim()}`);
  } else if (msg.text && msg.text !== msg.direct_answer) {
    parts.push(`DETAILS:\n${msg.text.trim()}`);
  }

  // 3. Multi-Paper / Candidate Comparison Table
  if (msg.comparison_table && msg.comparison_table.length > 0) {
    const tableLines: string[] = ["\nCOMPARISON TABLE:"];
    tableLines.push("| Study / Paper | Composition | 0.1C Capacity | 2C / 5C Rate | 100-Cyc Retention |");
    tableLines.push("|:---|:---|:---|:---|:---|");
    for (const row of msg.comparison_table) {
      const pid = row.paper_id || "-";
      const comp = row.composition || row.sample || "-";
      const c01 = row.capacity_0_1c || "-";
      const c5 = row.capacity_5c || row.capacity_1c || "-";
      const ret = row.retention || "-";
      tableLines.push(`| ${pid} | ${comp} | ${c01} | ${c5} | ${ret} |`);
    }
    parts.push(tableLines.join("\n"));
  }

  // 4. Evidence Citations
  if (msg.citations && msg.citations.length > 0) {
    const citeLines: string[] = ["\nCITATIONS & SOURCE REFERENCES:"];
    msg.citations.forEach((c: any, idx: number) => {
      const pid = c.paper_id || "Reference";
      const page = c.page_number ? ` (Page ${c.page_number})` : "";
      const quote = c.evidence_quote ? ` "${c.evidence_quote}"` : "";
      citeLines.push(`[${idx + 1}] ${pid}${page}:${quote}`);
    });
    parts.push(citeLines.join("\n"));
  }

  // 5. Limitations & Caveats
  if (msg.conflicts_and_limitations) {
    parts.push(`\nPOLICY & BOUNDARY NOTES:\n${msg.conflicts_and_limitations}`);
  }

  // 6. Source Attribution
  if (msg.inference_source) {
    parts.push(`\n[Inference Source: ${msg.inference_source}]`);
  }

  return parts.join("\n\n").trim();
}
