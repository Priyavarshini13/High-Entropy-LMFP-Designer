"""
Multimodal Characterization Feature Extractor for HE-LMFP Experiments.

Extracts verifiable features from XRD (tabular 2theta/intensity), EDS/elemental
tables, cycling/EIS datasets, and image metadata without ever fabricating or
inventing unverified numerical measurements from raw images.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


CU_KA_LAMBDA_A = 1.5406

# Benchmark olivine LMFP (space group Pnma) 2-theta regions (Cu K-alpha, degrees)
OLIVINE_BENCHMARK_PEAKS = [
    (17.1, "(020)/(200)"),
    (20.8, "(101)/(021)"),
    (25.5, "(111)"),
    (29.7, "(020)/(301)"),
    (32.2, "(311)"),
    (35.6, "(131)/(321)"),
]

KNOWN_ELEMENTS = {
    "li", "mn", "fe", "p", "o", "c", "mg", "ti", "al", "zr", "nb",
    "co", "ni", "cu", "zn", "cr", "v", "si", "n", "s", "f",
}


def detect_modality(filename: str, declared_type: str = "", notes: str = "") -> str:
    """Classify attachment modality cleanly from declared type, filename, and notes."""
    combined = f"{declared_type} {filename} {notes}".upper()
    if "XRD" in combined or filename.lower().endswith((".xy", ".ras", ".brml")):
        return "XRD"
    if "EDS" in combined or "EDX" in combined:
        return "EDS"
    if "XPS" in combined:
        return "XPS"
    if "TEM" in combined:
        return "TEM"
    if "SEM" in combined or "MICROGRAPH" in combined:
        return "SEM"
    if "EIS" in combined or "IMPEDANCE" in combined or "NYQUIST" in combined:
        return "EIS"
    if "CYCL" in combined or "RATE" in combined or "GALVANOSTATIC" in combined:
        return "CYCLING"
    if "BET" in combined:
        return "BET"
    return "OTHER"


def _parse_xrd_pairs(text: str) -> List[Tuple[float, float]]:
    """Parse (2-theta, intensity) numeric pairs from CSV, XY, or whitespace-delimited text."""
    pairs: List[Tuple[float, float]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        parts = [p.strip() for p in re.split(r"[\s,;]+", line) if p.strip()]
        if len(parts) < 2:
            continue
        try:
            x_val = float(parts[0])
            y_val = float(parts[1])
        except ValueError:
            continue
        if 2.0 <= x_val <= 140.0 and math.isfinite(y_val):
            pairs.append((x_val, y_val))
    return pairs


def _extract_xrd_features(text: str) -> Tuple[Dict[str, Any], str, str]:
    pairs = _parse_xrd_pairs(text)
    if len(pairs) < 2:
        return (
            {
                "numeric_measurements_verified": False,
                "data_points": len(pairs),
                "note": "No tabular (2theta, intensity) numeric series detected.",
            },
            "text_metadata_only",
            "XRD attachment stored; no numeric diffraction series parsed.",
        )

    pairs.sort(key=lambda p: p[0])
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    max_y = max(ys) if ys else 0.0

    # Local maxima peaks (fallback to global sorted peaks for tiny datasets)
    peaks: List[Tuple[float, float]] = []
    for idx in range(len(pairs)):
        left_ok = idx == 0 or ys[idx] >= ys[idx - 1]
        right_ok = idx == len(pairs) - 1 or ys[idx] >= ys[idx + 1]
        if left_ok and right_ok and ys[idx] > 0:
            if idx == 0 or idx == len(pairs) - 1 or ys[idx] > ys[idx - 1] or ys[idx] > ys[idx + 1]:
                peaks.append((xs[idx], ys[idx]))

    if not peaks:
        peaks = sorted(pairs, key=lambda p: p[1], reverse=True)

    peaks_sorted = sorted(peaks, key=lambda p: p[1], reverse=True)[:6]
    peak_entries: List[Dict[str, Any]] = []
    matched_olivine_refs: List[str] = []
    for tt, inten in peaks_sorted:
        theta_rad = math.radians(tt / 2.0)
        d_spacing = round(CU_KA_LAMBDA_A / (2.0 * math.sin(theta_rad)), 4) if theta_rad > 0 else None
        rel_pct = round((inten / max_y) * 100.0, 2) if max_y > 0 else 0.0
        nearest_hkl = None
        for ref_tt, hkl in OLIVINE_BENCHMARK_PEAKS:
            if abs(tt - ref_tt) <= 0.65:
                nearest_hkl = hkl
                if hkl not in matched_olivine_refs:
                    matched_olivine_refs.append(hkl)
                break
        peak_entries.append(
            {
                "two_theta_deg": round(tt, 4),
                "intensity": round(inten, 4),
                "relative_intensity_pct": rel_pct,
                "derived_cu_ka_d_spacing_a": d_spacing,
                "candidate_pnma_reflection": nearest_hkl,
            }
        )

    top_peaks_str = ", ".join(f"{p['two_theta_deg']} deg ({p['relative_intensity_pct']}%)" for p in peak_entries[:4])
    olivine_note = (
        f" Candidate olivine Pnma matches: {', '.join(matched_olivine_refs)}."
        if matched_olivine_refs
        else ""
    )
    summary = (
        f"Parsed XRD profile ({len(pairs)} points, 2theta {min(xs):.2f}-{max(xs):.2f} deg); "
        f"top peaks: {top_peaks_str}.{olivine_note}"
    )
    return (
        {
            "numeric_measurements_verified": True,
            "data_points": len(pairs),
            "two_theta_min_deg": round(min(xs), 4),
            "two_theta_max_deg": round(max(xs), 4),
            "max_intensity": round(max_y, 4),
            "top_peaks": peak_entries,
            "matched_olivine_reflections": matched_olivine_refs,
            "assumed_radiation": "Cu_Ka_1.5406A_for_d_spacing_only",
        },
        "tabular_xrd_parser",
        summary,
    )


def _extract_tabular_or_eds_features(text: str, modality: str) -> Tuple[Dict[str, Any], str, str]:
    # Try JSON first
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            payload = json.loads(stripped)
            if isinstance(payload, dict):
                numeric_fields = {k: v for k, v in payload.items() if isinstance(v, (int, float)) and math.isfinite(float(v))}
                return (
                    {
                        "numeric_measurements_verified": bool(numeric_fields),
                        "parsed_keys": list(payload.keys())[:30],
                        "numeric_values": numeric_fields,
                    },
                    "json_metadata_parser",
                    f"Parsed JSON {modality} record with {len(numeric_fields)} numeric metric(s).",
                )
        except Exception:
            pass

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return (
            {"numeric_measurements_verified": False},
            "empty_text",
            f"Empty {modality} text file.",
        )

    reader = csv.reader(io.StringIO("\n".join(lines[:2000])))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return (
            {"numeric_measurements_verified": False},
            "text_metadata_only",
            f"Stored {modality} file; no structured rows found.",
        )

    headers = [h.strip() for h in rows[0]]
    element_metrics: Dict[str, Any] = {}
    numeric_cols: Dict[str, Dict[str, float]] = {}

    if modality == "EDS":
        # Check Element / wt% / at% row style or element columns
        for row in rows[1:50]:
            if len(row) >= 2:
                elem_cand = row[0].strip().lower()
                if elem_cand in KNOWN_ELEMENTS:
                    try:
                        element_metrics[elem_cand.capitalize()] = float(row[1].strip())
                    except ValueError:
                        pass

    if len(rows) >= 2:
        for col_idx, col_name in enumerate(headers):
            vals: List[float] = []
            for row in rows[1:]:
                if col_idx < len(row):
                    try:
                        vals.append(float(row[col_idx].strip()))
                    except ValueError:
                        continue
            if vals:
                numeric_cols[col_name or f"col_{col_idx}"] = {
                    "count": len(vals),
                    "min": round(min(vals), 4),
                    "max": round(max(vals), 4),
                    "mean": round(sum(vals) / len(vals), 4),
                }

    method = "eds_table_parser" if element_metrics else ("tabular_csv_parser" if numeric_cols else "text_metadata_only")
    summary_parts = [f"{modality} file ({len(rows)} row(s), columns: {', '.join(headers[:6])})"]
    if element_metrics:
        el_str = ", ".join(f"{k}: {v}" for k, v in list(element_metrics.items())[:6])
        summary_parts.append(f"elements [{el_str}]")
    elif numeric_cols:
        col_str = ", ".join(f"{k} [{v['min']}..{v['max']}]" for k, v in list(numeric_cols.items())[:3])
        summary_parts.append(f"ranges: {col_str}")

    return (
        {
            "numeric_measurements_verified": bool(element_metrics or numeric_cols),
            "row_count": len(rows),
            "columns": headers[:25],
            "element_metrics": element_metrics,
            "numeric_column_summaries": numeric_cols,
        },
        method,
        "; ".join(summary_parts) + ".",
    )


def _extract_image_metadata(content: bytes, modality: str, filename: str) -> Tuple[Dict[str, Any], str, str]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(content)) as img:
            width, height = img.size
            fmt = str(img.format or Path(filename).suffix.lstrip(".")).upper()
            mode = str(img.mode)
        return (
            {
                "numeric_measurements_verified": False,
                "interpretation_status": "visual_image_unverified",
                "width_px": int(width),
                "height_px": int(height),
                "image_format": fmt,
                "color_mode": mode,
                "note": "Original characterization image preserved; numerical features are never fabricated from raw pixels.",
            },
            "pil_image_metadata",
            f"{modality} image '{filename}' ({fmt} {width}x{height}px) stored privately; numerical interpretation requires explicit researcher verification.",
        )
    except Exception as exc:
        return (
            {
                "numeric_measurements_verified": False,
                "interpretation_status": "binary_image_unverified",
                "metadata_error": str(exc),
            },
            "binary_metadata_only",
            f"{modality} image '{filename}' ({len(content)} bytes) stored privately.",
        )


def parse_characterization_bytes(
    content: bytes,
    filename: str,
    declared_type: str = "",
    mime_type: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """
    Extract verified characterization metadata and structured numerical features
    when supported by the file format, without inventing unverified image numbers.
    """
    sha256_hex = hashlib.sha256(content).hexdigest()
    ext = Path(filename).suffix.lower()
    resolved_mime = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    modality = detect_modality(filename=filename, declared_type=declared_type, notes=notes)

    image_exts = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
    tabular_exts = {".csv", ".xy", ".txt", ".dat", ".json"}

    if ext in image_exts or resolved_mime.startswith("image/"):
        features, method, summary = _extract_image_metadata(content, modality, filename)
    elif ext in tabular_exts or resolved_mime.startswith("text/") or resolved_mime == "application/json":
        text = content.decode("utf-8", errors="ignore")
        if modality == "XRD":
            features, method, summary = _extract_xrd_features(text)
        else:
            features, method, summary = _extract_tabular_or_eds_features(text, modality)
    else:
        features = {
            "numeric_measurements_verified": False,
            "extension": ext,
            "note": "Binary characterization document preserved privately.",
        }
        method = "binary_preservation"
        summary = f"{modality} file '{filename}' ({len(content)} bytes) stored privately."

    return {
        "modality": modality,
        "sha256": sha256_hex,
        "mime_type": resolved_mime,
        "size_bytes": len(content),
        "parsed_features": features,
        "extraction_method": method,
        "summary_text": summary,
    }
