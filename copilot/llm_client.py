"""
Unified LLM Client for ECMT AI Copilot.

Supports a configurable multi-provider architecture:
- Local Development: Local Ollama with Qwen3-4B (default when running locally with Ollama active).
- Render Production: Hosted Google Gemini API (default: 'gemini-2.0-flash' or configured via GEMINI_MODEL).
- Fallback: Deterministic scientific RAG synthesis when LLM is unavailable or unconfigured.

Configuration Environment Variables:
- LLM_PROVIDER: 'auto' (default), 'gemini', 'ollama', or 'deterministic'
- GEMINI_API_KEY: Server-side Google Gemini API key (never exposed to client).
- GEMINI_MODEL: Gemini model identifier (default: 'gemini-2.0-flash').
- OLLAMA_HOST: Local Ollama URL (default: 'http://127.0.0.1:11434').
- OLLAMA_MODEL: Ollama model name (default: 'qwen3:4b').
"""

import os
import json
import re
import socket
import time
import urllib.request
import urllib.error
from urllib.parse import urlparse
from typing import Any, Dict, Optional, Tuple

# Configuration
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_API_URL = f"{OLLAMA_HOST}/api/generate"
OLLAMA_TAGS_URL = f"{OLLAMA_HOST}/api/tags"
PRIMARY_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:4b")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash").strip()
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "auto").strip().lower()

_OLLAMA_STATUS_CACHE: Dict[str, Any] = {"status": None, "timestamp": 0.0}
_GEMINI_STATUS_CACHE: Dict[str, Any] = {"status": None, "timestamp": 0.0}


def strip_internal_reasoning(text: str) -> str:
    """
    Thoroughly strip internal chain-of-thought, planning text, thinking tags,
    and conversational preambles (e.g. 'Okay, the user wants me to...').
    Guarantees that only the final scientific answer is returned.
    """
    if not text:
        return ""

    # 1. Strip XML / bracketed thinking tags
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    if "</thought>" in text:
        text = text.split("</thought>", 1)[1]
    if "</reasoning>" in text:
        text = text.split("</reasoning>", 1)[1]
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<thought>.*?</thought>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"\[THINK\].*?\[/THINK\]", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"\[REASONING\].*?\[/REASONING\]", "", text, flags=re.DOTALL | re.IGNORECASE)

    # 2. Check for leading unclosed thinking tag
    if text.strip().startswith("<think>") or text.strip().startswith("<thought>"):
        m_start = re.search(r"(?:###|\*\*Direct Answer\*\*|Direct Answer:)", text, re.IGNORECASE)
        if m_start:
            text = text[m_start.start():]
        else:
            text = re.sub(r"^<think>.*?(?=\n\n)", "", text, flags=re.DOTALL | re.IGNORECASE)

    # 3. Strip natural-language planning preambles and chain-of-thought lines
    lines = text.split("\n")
    cleaned_lines = []
    in_planning_preamble = True

    planning_indicators = (
        "okay, the user wants",
        "okay, i need to",
        "okay, let's",
        "the user wants me to",
        "the user is asking for",
        "the user asks",
        "thinking process:",
        "thought process:",
        "internal reasoning:",
        "reasoning process:",
        "my plan:",
        "plan:",
        "first, let's",
        "first, i will",
        "first, i need to",
        "let's analyze",
        "let's break down",
        "let's examine",
        "to answer this question, i should",
        "i need to compare",
        "here is my plan",
        "analysis of the query:",
    )

    for line in lines:
        stripped = line.strip()
        lower_line = stripped.lower()

        if in_planning_preamble:
            if any(lower_line.startswith(p) for p in planning_indicators):
                continue
            if re.match(r"^\d+\.\s*(?:analyze|examine|look at|review|check|retrieve|compare|filter)\b", lower_line):
                continue
            if stripped.startswith("###") or stripped.startswith("**Direct Answer") or stripped.startswith("Direct Answer:"):
                in_planning_preamble = False
                cleaned_lines.append(line)
            elif stripped:
                if not any(lower_line.startswith(p) for p in planning_indicators):
                    in_planning_preamble = False
                    cleaned_lines.append(line)
        else:
            cleaned_lines.append(line)

    text = "\n".join(cleaned_lines).strip()

    # 4. If any leading "Okay, the user wants me to..." block remains, strip via regex
    text = re.sub(
        r"^(?:Okay,\s*)?(?:the user wants me to|I need to analyze|Let's examine the retrieved).*?(?=\n\n|\n###|\n\*\*|$)",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # 5. Sanitize abruptly truncated mid-sentence endings (e.g. "we don't have a")
    text = sanitize_truncated_sentences(text.strip())

    return text.strip()


def sanitize_truncated_sentences(text: str) -> str:
    """
    Ensure the response does not terminate with an abrupt, broken, or mid-sentence fragment
    such as 'we don't have a' or 'based on the'. Truncates cleanly back to the last complete sentence.
    """
    if not text:
        return ""
    text = text.strip()
    # If it ends with terminal punctuation or markdown table end, it's complete
    if re.search(r'[.!?»"”`\)]\s*$', text) or text.endswith("---") or text.endswith("|"):
        return text

    # Search for the last terminal sentence boundary (. ! ? followed by space or newline)
    last_end = max(
        text.rfind(".\n"), text.rfind(". "),
        text.rfind("!\n"), text.rfind("! "),
        text.rfind("?\n"), text.rfind("? ")
    )
    if last_end > len(text) - 400 and last_end > 50:
        return text[:last_end + 1].strip()
    return text


def strip_thinking_tokens(text: str) -> str:
    """Backward-compatible alias for strip_internal_reasoning."""
    return strip_internal_reasoning(text)


def check_ollama_status(timeout_s: float = 0.5, cache_ttl_s: float = 5.0) -> bool:
    """Check whether local Ollama service is reachable and responsive."""
    now = time.time()
    if _OLLAMA_STATUS_CACHE["status"] is not None and (now - _OLLAMA_STATUS_CACHE["timestamp"]) < cache_ttl_s:
        return bool(_OLLAMA_STATUS_CACHE["status"])

    status = False
    try:
        parsed = urlparse(OLLAMA_HOST)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80 if parsed.scheme == "http" else 11434)
        with socket.create_connection((host, port), timeout=timeout_s):
            pass
        req = urllib.request.Request(OLLAMA_TAGS_URL, headers={"User-Agent": "HE-LMFP-Copilot"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = (resp.status == 200)
    except Exception:
        status = False

    _OLLAMA_STATUS_CACHE["status"] = status
    _OLLAMA_STATUS_CACHE["timestamp"] = now
    return status


def call_qwen_model(
    prompt: str,
    system_prompt: Optional[str] = None,
    timeout_s: float = 90.0,
    model_name: str = PRIMARY_MODEL,
) -> Optional[str]:
    """
    Send prompt to local Qwen3-4B via Ollama.
    Returns clean response text or None if Ollama is unreachable/timed out.
    """
    payload = {
        "model": model_name,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {
            "temperature": 0.1,  # Low temperature for strict scientific fidelity
            "top_p": 0.9,
            "num_predict": 2048,
        },
    }
    if system_prompt:
        payload["system"] = system_prompt

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA_API_URL,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "HE-LMFP-Copilot"},
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            raw = res.get("response", "")
            return strip_thinking_tokens(raw)
    except Exception as exc:
        print(f"[Copilot LLM Client] Ollama inference failed/timed out: {exc}")
        return None


def call_gemini_model(
    prompt: str,
    system_prompt: Optional[str] = None,
    timeout_s: float = 45.0,
    model_name: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Optional[str]:
    """
    Send prompt to Google Gemini API (e.g. gemini-2.0-flash).
    Returns clean response text or None if the API fails, rate-limits, or times out.
    """
    key = api_key or GEMINI_API_KEY
    if not key:
        print("[Copilot LLM Client] Gemini inference skipped: GEMINI_API_KEY is not configured.")
        return None

    model = model_name or GEMINI_MODEL
    url = f"{GEMINI_BASE_URL}/{model}:generateContent?key={key}"

    payload: Dict[str, Any] = {
        "contents": [
            {
                "parts": [{"text": prompt}]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "topP": 0.9,
            "maxOutputTokens": 2048,
        },
    }
    if system_prompt:
        payload["systemInstruction"] = {
            "parts": [{"text": system_prompt}]
        }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "HE-LMFP-Copilot/2.0"},
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            candidates = body.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    raw_text = parts[0].get("text", "")
                    return strip_thinking_tokens(raw_text)
            print("[Copilot LLM Client] Gemini returned empty candidate list.")
            return None
    except urllib.error.HTTPError as http_err:
        if http_err.code == 429:
            print("[Copilot LLM Client] Gemini rate limit exceeded (HTTP 429).")
        else:
            raw_err = http_err.read().decode("utf-8", errors="replace")[:200]
            print(f"[Copilot LLM Client] Gemini API HTTP {http_err.code}: {raw_err}")
        return None
    except Exception as exc:
        print(f"[Copilot LLM Client] Gemini API request failed: {exc}")
        return None


def get_llm_status() -> Dict[str, Any]:
    """
    Return diagnostic status of configured LLM providers without exposing credentials.
    """
    gemini_configured = bool(GEMINI_API_KEY)
    ollama_online = check_ollama_status(timeout_s=0.5)

    # Determine effective active provider
    if LLM_PROVIDER == "gemini":
        active_provider = "gemini" if gemini_configured else "none"
    elif LLM_PROVIDER == "ollama":
        active_provider = "ollama" if ollama_online else "none"
    elif LLM_PROVIDER == "deterministic":
        active_provider = "deterministic"
    else:  # auto
        if gemini_configured:
            active_provider = "gemini"
        elif ollama_online:
            active_provider = "ollama"
        else:
            active_provider = "deterministic"

    return {
        "active_provider": active_provider,
        "configured_setting": LLM_PROVIDER,
        "gemini": {
            "configured": gemini_configured,
            "model": GEMINI_MODEL,
            "status": "ready" if gemini_configured else "not_configured",
        },
        "ollama": {
            "configured": True,
            "host": OLLAMA_HOST,
            "model": PRIMARY_MODEL,
            "status": "online" if ollama_online else "offline",
        },
        "fallback_available": True,
        "fallback_engine": "deterministic_literature_rag",
    }


def dispatch_llm_generation(
    prompt: str,
    system_prompt: Optional[str] = None,
    timeout_s: float = 60.0,
    force_deterministic: bool = False,
) -> Tuple[Optional[str], str]:
    """
    Dispatch prompt to the appropriate configured LLM provider.
    Returns:
        (response_text, inference_source_label)
    If all LLM options fail or are disabled, returns (None, "deterministic_literature_rag").
    """
    if force_deterministic or LLM_PROVIDER == "deterministic":
        return None, "deterministic_literature_rag"

    # 1. Try Gemini if selected or in auto mode with key present
    if (LLM_PROVIDER in ("auto", "gemini")) and GEMINI_API_KEY:
        res = call_gemini_model(
            prompt=prompt,
            system_prompt=system_prompt,
            timeout_s=min(timeout_s, 45.0),
        )
        if res:
            return res, f"hosted_gemini:{GEMINI_MODEL}"

    # 2. Try Ollama if selected or in auto mode with local daemon responsive
    if (LLM_PROVIDER in ("auto", "ollama")) and check_ollama_status(timeout_s=0.5):
        res = call_qwen_model(
            prompt=prompt,
            system_prompt=system_prompt,
            timeout_s=timeout_s,
        )
        if res:
            return res, f"local_ollama:{PRIMARY_MODEL}"

    # 3. Fallback to deterministic synthesis
    return None, "deterministic_literature_rag"


def call_gemini_vision_model(
    prompt: str,
    image_bytes: bytes,
    mime_type: str = "image/png",
    system_prompt: Optional[str] = None,
    timeout_s: float = 45.0,
    model_name: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Optional[str]:
    """
    Send multimodal prompt with inline image bytes to Google Gemini API (gemini-2.0-flash).
    Analyzes XRD diffractograms, SEM/TEM micrographs, electrochemical curves, and tables.
    """
    key = api_key or GEMINI_API_KEY
    if not key:
        return None

    import base64
    b64_img = base64.b64encode(image_bytes).decode("utf-8")
    model = model_name or GEMINI_MODEL
    url = f"{GEMINI_BASE_URL}/{model}:generateContent?key={key}"

    payload: Dict[str, Any] = {
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": b64_img,
                        }
                    },
                    {"text": prompt},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "topP": 0.9,
            "maxOutputTokens": 2048,
        },
    }
    if system_prompt:
        payload["systemInstruction"] = {
            "parts": [{"text": system_prompt}]
        }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "HE-LMFP-Copilot/2.0"},
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            candidates = body.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    raw_text = parts[0].get("text", "")
                    return strip_thinking_tokens(raw_text)
            return None
    except Exception as exc:
        print(f"[Copilot LLM Client] Gemini Vision API request failed: {exc}")
        return None


def dispatch_image_analysis(
    query: str,
    image_bytes: bytes,
    image_name: str,
    mime_type: str = "image/png",
    timeout_s: float = 45.0,
) -> Tuple[Optional[str], str]:
    """
    Dispatch image query to Gemini Vision if configured, or return deterministic metadata fallback.
    Returns:
        (analysis_text, inference_source_label)
    """
    if GEMINI_API_KEY:
        sys_prompt = (
            "You are an expert battery characterization scientist and crystallographer analyzing an image for High-Entropy LMFP "
            "cathode research. Provide a precise, objective, evidence-based description of what is visible in the graph, "
            "micrograph, XRD pattern, or table. State visible axes, peaks, trends, values, and morphological features."
        )
        vision_res = call_gemini_vision_model(
            prompt=query,
            image_bytes=image_bytes,
            mime_type=mime_type,
            system_prompt=sys_prompt,
            timeout_s=timeout_s,
        )
        if vision_res:
            return vision_res, f"hosted_gemini_vision:{GEMINI_MODEL}"

    # Deterministic fallback when Gemini API key is not configured
    return None, "deterministic_image_inspection"


