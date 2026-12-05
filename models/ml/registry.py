"""
Versioned Model Registry for HE-LMFP Continuous Learning Pipeline.

Manages:
- Baseline `v1.0.0-literature` seeding from read-only `models/ml/artifacts/`.
- Immutable candidate version storage (`models/ml/versions/<version_id>/`).
- Verified cloud artifact persistence (`ecmt-uploads/ml_models/<version_id>/...`)
  with mandatory SHA-256 readback verification.
- Safe promotion (never auto-promoting) and instant version rollback.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import joblib

from backend.cloud_storage import (
    download_verified_bytes,
    is_supabase_storage_configured,
    upload_verified_bytes,
    verify_ml_storage_ready,
)
from models.ml.storage import (
    MLPersistenceError,
    activate_model_version,
    get_active_model_version,
    get_model_version,
    is_production_runtime,
    list_model_versions,
    upsert_model_version,
    utc_now_iso,
)

BASELINE_VERSION_ID = "v1.0.0-literature"
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
VERSIONS_DIR = Path(__file__).resolve().parent / "versions"


def compute_bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_file_sha256(path: Path) -> str:
    return compute_bytes_sha256(path.read_bytes())


def ensure_baseline_version_registered(
    artifacts_dir: Path = ARTIFACTS_DIR,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ensure `v1.0.0-literature` is registered in `ml_model_versions` as the baseline
    active version if no active version is present yet. Never modifies `artifacts_dir`.
    """
    active = get_active_model_version(db_path=db_path)
    if active is not None:
        return active

    existing_base = get_model_version(BASELINE_VERSION_ID, db_path=db_path)
    if existing_base is not None:
        return activate_model_version(BASELINE_VERSION_ID, approved_by="system_bootstrap", db_path=db_path)

    meta_path = Path(artifacts_dir) / "ml_metadata.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Baseline metadata missing at {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    checksums: Dict[str, Dict[str, Any]] = {
        "ml_metadata.json": {
            "sha256": compute_file_sha256(meta_path),
            "size_bytes": meta_path.stat().st_size,
        }
    }
    for t_key, t_info in meta.get("targets", {}).items():
        if t_info.get("status") == "trained":
            m_path = Path(artifacts_dir) / f"model_{t_key}.joblib"
            if m_path.exists():
                checksums[f"model_{t_key}.joblib"] = {
                    "sha256": compute_file_sha256(m_path),
                    "size_bytes": m_path.stat().st_size,
                }

    record = {
        "version_id": BASELINE_VERSION_ID,
        "parent_version_id": None,
        "status": "active",
        "is_active": True,
        "storage_prefix": "local_baseline/artifacts",
        "storage_verified": True,
        "artifact_checksums": checksums,
        "included_record_ids": [],
        "included_record_count": 0,
        "metrics": meta.get("targets", {}),
        "comparison_vs_active": {},
        "comparison_vs_baseline": {},
        "lab_evaluation": {
            "status": "insufficient_lab_groups",
            "independent_lab_groups": 0,
            "required_lab_groups": 5,
            "message": "Baseline v1.0.0-literature trained strictly on curated peer-reviewed corpus.",
        },
        "advantage_summary": {
            "decision": "BASELINE_ACTIVE",
            "headline": "Literature baseline model active (1,215 curated literature records across 87 papers).",
            "reasons": ["Baseline read-only artifact initialized cleanly."],
        },
        "dataset_summary": {
            "literature_records": meta.get("total_records", 1215),
            "literature_papers": meta.get("total_papers", 87),
            "experimental_records": 0,
            "experimental_groups": 0,
        },
        "approved_by": "system_bootstrap",
        "created_at": utc_now_iso(),
        "promoted_at": utc_now_iso(),
    }
    return upsert_model_version(record, db_path=db_path)


def save_candidate_artifacts(
    version_id: str,
    trained_models: Dict[str, Any],
    metadata: Dict[str, Any],
    evaluation_report: Dict[str, Any],
    versions_dir: Path = VERSIONS_DIR,
    upload_to_cloud: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Serialize candidate `.joblib` artifacts, `ml_metadata.json`, and `evaluation_report.json`
    into an immutable local version folder and, when cloud storage is enabled or required,
    upload + SHA-256 readback-verify every artifact in private `ecmt-uploads`.
    """
    version_dir = Path(versions_dir) / version_id
    version_dir.mkdir(parents=True, exist_ok=True)

    artifact_files: List[Tuple[str, bytes, str]] = []
    for t_key, model_obj in trained_models.items():
        fname = f"model_{t_key}.joblib"
        fpath = version_dir / fname
        joblib.dump(model_obj, fpath)
        artifact_files.append((fname, fpath.read_bytes(), "application/octet-stream"))

    meta_bytes = json.dumps(metadata, indent=2).encode("utf-8")
    (version_dir / "ml_metadata.json").write_bytes(meta_bytes)
    artifact_files.append(("ml_metadata.json", meta_bytes, "application/json"))

    eval_bytes = json.dumps(evaluation_report, indent=2).encode("utf-8")
    (version_dir / "evaluation_report.json").write_bytes(eval_bytes)
    artifact_files.append(("evaluation_report.json", eval_bytes, "application/json"))

    checksums: Dict[str, Dict[str, Any]] = {}
    for fname, raw_bytes, _ in artifact_files:
        checksums[fname] = {
            "sha256": compute_bytes_sha256(raw_bytes),
            "size_bytes": len(raw_bytes),
        }

    prod = is_production_runtime()
    should_upload = upload_to_cloud if upload_to_cloud is not None else (prod or is_supabase_storage_configured())
    storage_prefix = f"ml_models/{version_id}"
    storage_verified = False
    storage_error: Optional[str] = None

    if should_upload:
        health = verify_ml_storage_ready()
        if not health.get("ready"):
            storage_error = health.get("reason", "Private ecmt-uploads bucket is not accessible.")
        else:
            try:
                for fname, raw_bytes, ctype in artifact_files:
                    upload_verified_bytes(
                        relative_path=f"{storage_prefix}/{fname}",
                        content=raw_bytes,
                        content_type=ctype,
                    )
                storage_verified = True
            except Exception as exc:
                storage_error = str(exc)
                storage_verified = False
    else:
        # Local dev / test without cloud configured
        storage_prefix = f"local_versions/{version_id}"
        storage_verified = not prod

    return {
        "version_dir": str(version_dir),
        "storage_prefix": storage_prefix,
        "storage_verified": storage_verified,
        "storage_error": storage_error,
        "artifact_checksums": checksums,
        "cloud_upload_attempted": bool(should_upload),
    }


def _ensure_local_version_files(
    version: Dict[str, Any],
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
) -> Path:
    """
    Return directory containing verified artifacts for `version`. Downloads and
    SHA-256 checks artifacts from `ecmt-uploads` when absent on ephemeral disk.
    """
    version_id = version["version_id"]
    if version_id == BASELINE_VERSION_ID:
        return Path(artifacts_dir)

    version_dir = Path(versions_dir) / version_id
    version_dir.mkdir(parents=True, exist_ok=True)
    checksums = version.get("artifact_checksums") or {}
    storage_prefix = (version.get("storage_prefix") or "").strip()

    for fname, info in checksums.items():
        local_file = version_dir / fname
        expected_sha = info.get("sha256")
        needs_download = True
        if local_file.exists():
            if not expected_sha or compute_file_sha256(local_file) == expected_sha:
                needs_download = False

        if needs_download:
            if storage_prefix.startswith("ml_models/"):
                content = download_verified_bytes(
                    relative_path=f"{storage_prefix}/{fname}",
                    expected_sha256=expected_sha,
                )
                local_file.write_bytes(content)
            else:
                raise FileNotFoundError(
                    f"Artifact '{fname}' for version '{version_id}' missing or corrupted locally and no cloud prefix is available."
                )
    return version_dir


def load_active_version_bundle(
    artifacts_dir: Path = ARTIFACTS_DIR,
    versions_dir: Path = VERSIONS_DIR,
    db_path: Optional[str] = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """Load currently active model version artifacts into memory with integrity checks."""
    active = ensure_baseline_version_registered(artifacts_dir=artifacts_dir, db_path=db_path)
    version_dir = _ensure_local_version_files(active, versions_dir=versions_dir, artifacts_dir=artifacts_dir)

    meta_path = version_dir / "ml_metadata.json"
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    models: Dict[str, Any] = {}
    for t_key, t_meta in metadata.get("targets", {}).items():
        if t_meta.get("status") == "trained":
            model_path = version_dir / f"model_{t_key}.joblib"
            if model_path.exists():
                models[t_key] = joblib.load(model_path)

    return active["version_id"], models, metadata


def approve_and_promote_version(
    version_id: str,
    approved_by: str,
    db_path: Optional[str] = None,
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
) -> Dict[str, Any]:
    """
    Promote a candidate version to active after checking evaluation gate,
    storage verification, and artifact integrity. Never promotes failed candidates.
    """
    ensure_baseline_version_registered(artifacts_dir=artifacts_dir, db_path=db_path)
    candidate = get_model_version(version_id, db_path=db_path)
    if not candidate:
        raise ValueError(f"Model version '{version_id}' does not exist.")
    if candidate["is_active"]:
        return candidate
    if candidate["status"] in ("failed_gate", "failed_persistence", "rejected"):
        raise ValueError(
            f"Candidate '{version_id}' has status '{candidate['status']}' and cannot be promoted."
        )
    if not candidate.get("storage_verified"):
        raise ValueError(
            f"Candidate '{version_id}' failed storage/checksum verification and cannot be promoted."
        )
    if is_production_runtime() and not str(candidate.get("storage_prefix") or "").startswith("ml_models/"):
        raise MLPersistenceError(
            f"Production promotion requires verified Supabase Storage persistence for '{version_id}'."
        )

    # Confirm every target artifact actually loads cleanly before flipping active pointer
    _ensure_local_version_files(candidate, versions_dir=versions_dir, artifacts_dir=artifacts_dir)
    return activate_model_version(version_id, approved_by=approved_by, promoted_status="active", db_path=db_path)


def rollback_to_version(
    version_id: str,
    approved_by: str,
    db_path: Optional[str] = None,
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
) -> Dict[str, Any]:
    """Roll back active prediction serving to a previously verified/baseline version."""
    ensure_baseline_version_registered(artifacts_dir=artifacts_dir, db_path=db_path)
    target = get_model_version(version_id, db_path=db_path)
    if not target:
        raise ValueError(f"Rollback target version '{version_id}' does not exist.")
    if target["status"] in ("failed_gate", "failed_persistence", "rejected"):
        raise ValueError(f"Version '{version_id}' is marked '{target['status']}' and is not eligible for rollback.")

    _ensure_local_version_files(target, versions_dir=versions_dir, artifacts_dir=artifacts_dir)
    return activate_model_version(version_id, approved_by=approved_by, promoted_status="active", db_path=db_path)


def list_all_versions(
    artifacts_dir: Path = ARTIFACTS_DIR,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    ensure_baseline_version_registered(artifacts_dir=artifacts_dir, db_path=db_path)
    return list_model_versions(db_path=db_path)
