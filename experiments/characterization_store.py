"""
Dual-Backend Persistent Store for Multimodal Characterization Artifacts.

Supports Supabase PostgreSQL (via DATABASE_URL) and SQLite fallback in local dev/tests.
Links XRD, SEM, EDS, TEM, EIS, and cycling artifacts cleanly to `lab_experiments`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from models.ml.storage import is_production_runtime, MLPersistenceError

DEFAULT_SQLITE_PATH = Path(__file__).resolve().parent.parent / "data" / "lab_experiments.db"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_sqlite_path(db_path: Optional[str] = None) -> Path:
    if db_path:
        return Path(db_path)
    override = os.environ.get("LAB_EXPERIMENTS_DB_PATH", "").strip()
    return Path(override) if override else DEFAULT_SQLITE_PATH


@contextmanager
def _db_cursor(db_path: Optional[str] = None) -> Iterator[Tuple[Any, str]]:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    prod = is_production_runtime()
    sqlite_override = bool(db_path or os.environ.get("LAB_EXPERIMENTS_DB_PATH", "").strip())

    use_pg = bool(db_url) and (prod or not sqlite_override)
    conn = None
    if use_pg:
        try:
            import psycopg2

            sep = "&" if "?" in db_url else "?"
            dsn = db_url if "connect_timeout" in db_url else f"{db_url}{sep}connect_timeout=5"
            if "sslmode" not in dsn:
                dsn += ("&" if "?" in dsn else "?") + "sslmode=require"
            conn = psycopg2.connect(dsn)
        except Exception as exc:
            if prod:
                raise MLPersistenceError(f"PostgreSQL characterization store connection failed: {exc}") from exc
            use_pg = False

    if use_pg and conn is not None:
        conn.autocommit = False
        cur = conn.cursor()
        try:
            yield cur, "pg"
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        resolved = _resolve_sqlite_path(db_path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(resolved))
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        try:
            yield cur, "sqlite"
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _q(sql: str, dialect: str) -> str:
    return sql if dialect == "pg" else sql.replace("%s", "?")


_CHAR_INIT_CACHE: set[str] = set()


def init_characterization_db(db_path: Optional[str] = None) -> None:
    pg_url = os.environ.get("DATABASE_URL", "").strip()
    sqlite_ovr = bool(db_path or os.environ.get("LAB_EXPERIMENTS_DB_PATH", "").strip())
    cache_key = ("pg:" + pg_url) if (pg_url and (is_production_runtime() or not sqlite_ovr)) else ("sqlite:" + str(_resolve_sqlite_path(db_path)))
    if cache_key in _CHAR_INIT_CACHE:
        return
    with _db_cursor(db_path) as (cur, dialect):
        bool_type = "BOOLEAN" if dialect == "pg" else "INTEGER"
        bool_false = "FALSE" if dialect == "pg" else "0"
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS characterization_artifacts (
                artifact_id VARCHAR(128) PRIMARY KEY,
                experiment_id VARCHAR(255),
                sample_id VARCHAR(255),
                modality VARCHAR(64) NOT NULL DEFAULT 'OTHER',
                original_filename TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                storage_bucket VARCHAR(128) NOT NULL DEFAULT 'ecmt-uploads',
                storage_verified {bool_type} NOT NULL DEFAULT {bool_false},
                sha256 VARCHAR(128) NOT NULL,
                mime_type VARCHAR(255),
                size_bytes BIGINT NOT NULL DEFAULT 0,
                parsed_features_json TEXT NOT NULL DEFAULT '{{}}',
                summary_text TEXT NOT NULL DEFAULT '',
                extraction_method VARCHAR(128) NOT NULL DEFAULT 'metadata_only',
                validation_status VARCHAR(32) NOT NULL DEFAULT 'unverified'
                    CHECK (validation_status IN ('unverified', 'verified', 'rejected')),
                provenance_source VARCHAR(128) NOT NULL DEFAULT 'experiment_attachment',
                notes TEXT,
                created_by VARCHAR(255),
                created_at TEXT NOT NULL,
                verified_at TEXT
            )
            """
        )
    _CHAR_INIT_CACHE.add(cache_key)


def _row_to_artifact(row: Any) -> Dict[str, Any]:
    r = tuple(row) if not isinstance(row, sqlite3.Row) else tuple(row)
    parsed_features = {}
    try:
        parsed_features = json.loads(r[11] or "{}")
    except Exception:
        parsed_features = {}
    return {
        "artifact_id": r[0],
        "experiment_id": r[1],
        "sample_id": r[2],
        "modality": r[3],
        "original_filename": r[4],
        "storage_path": r[5],
        "storage_bucket": r[6],
        "storage_verified": bool(r[7]),
        "sha256": r[8],
        "mime_type": r[9],
        "size_bytes": int(r[10] or 0),
        "parsed_features": parsed_features,
        "summary_text": r[12] or "",
        "extraction_method": r[13] or "metadata_only",
        "validation_status": r[14] or "unverified",
        "provenance_source": r[15] or "experiment_attachment",
        "notes": r[16] or "",
        "created_by": r[17],
        "created_at": r[18],
        "verified_at": r[19],
    }


_ARTIFACT_SELECT = (
    "SELECT artifact_id, experiment_id, sample_id, modality, original_filename, storage_path, "
    "storage_bucket, storage_verified, sha256, mime_type, size_bytes, parsed_features_json, "
    "summary_text, extraction_method, validation_status, provenance_source, notes, created_by, "
    "created_at, verified_at FROM characterization_artifacts"
)


def upsert_characterization_artifact(artifact: Dict[str, Any], db_path: Optional[str] = None) -> Dict[str, Any]:
    init_characterization_db(db_path)
    artifact_id = artifact.get("artifact_id") or f"ART-{uuid.uuid4().hex[:10].upper()}"
    created_at = artifact.get("created_at") or _utc_now_iso()
    val_status = artifact.get("validation_status") or "unverified"
    if val_status not in ("unverified", "verified", "rejected"):
        val_status = "unverified"
    verified_at = artifact.get("verified_at") or (_utc_now_iso() if val_status == "verified" else None)

    with _db_cursor(db_path) as (cur, dialect):
        sv = bool(artifact.get("storage_verified", False)) if dialect == "pg" else (1 if artifact.get("storage_verified") else 0)
        params = (
            artifact_id,
            artifact.get("experiment_id"),
            artifact.get("sample_id"),
            artifact.get("modality") or "OTHER",
            artifact.get("original_filename") or "unknown",
            artifact.get("storage_path") or "",
            artifact.get("storage_bucket") or "ecmt-uploads",
            sv,
            artifact.get("sha256") or "",
            artifact.get("mime_type") or "application/octet-stream",
            int(artifact.get("size_bytes") or 0),
            json.dumps(artifact.get("parsed_features") or {}, ensure_ascii=False),
            artifact.get("summary_text") or "",
            artifact.get("extraction_method") or "metadata_only",
            val_status,
            artifact.get("provenance_source") or "experiment_attachment",
            artifact.get("notes") or "",
            artifact.get("created_by"),
            created_at,
            verified_at,
        )
        cur.execute(
            _q(
                """
                INSERT INTO characterization_artifacts (
                    artifact_id, experiment_id, sample_id, modality, original_filename, storage_path,
                    storage_bucket, storage_verified, sha256, mime_type, size_bytes, parsed_features_json,
                    summary_text, extraction_method, validation_status, provenance_source, notes,
                    created_by, created_at, verified_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (artifact_id) DO UPDATE SET
                    modality = EXCLUDED.modality,
                    storage_verified = EXCLUDED.storage_verified,
                    parsed_features_json = EXCLUDED.parsed_features_json,
                    summary_text = EXCLUDED.summary_text,
                    extraction_method = EXCLUDED.extraction_method,
                    validation_status = EXCLUDED.validation_status,
                    notes = EXCLUDED.notes,
                    verified_at = EXCLUDED.verified_at
                """,
                dialect,
            ),
            params,
        )
    return get_characterization_artifact(artifact_id, db_path=db_path) or {}


def get_characterization_artifact(artifact_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_characterization_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(_q(f"{_ARTIFACT_SELECT} WHERE artifact_id = %s", dialect), (artifact_id,))
        row = cur.fetchone()
        return _row_to_artifact(row) if row else None


def list_characterization_artifacts(
    experiment_id: Optional[str] = None,
    validation_status: Optional[str] = None,
    limit: int = 500,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    init_characterization_db(db_path)
    clauses: List[str] = []
    params: List[Any] = []
    if experiment_id:
        clauses.append("experiment_id = %s")
        params.append(experiment_id)
    if validation_status:
        clauses.append("validation_status = %s")
        params.append(validation_status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(_q(f"{_ARTIFACT_SELECT} {where} ORDER BY created_at DESC LIMIT %s", dialect), tuple(params))
        return [_row_to_artifact(r) for r in cur.fetchall()]


def verify_characterization_artifact(
    artifact_id: str,
    validation_status: str = "verified",
    notes: Optional[str] = None,
    parsed_features_patch: Optional[Dict[str, Any]] = None,
    summary_text: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if validation_status not in ("unverified", "verified", "rejected"):
        raise ValueError("Invalid validation_status.")
    existing = get_characterization_artifact(artifact_id, db_path=db_path)
    if not existing:
        return None
    features = dict(existing.get("parsed_features") or {})
    if parsed_features_patch:
        features.update(parsed_features_patch)
        if validation_status == "verified":
            features["researcher_verified"] = True
    verified_at = _utc_now_iso() if validation_status == "verified" else None
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                UPDATE characterization_artifacts
                SET validation_status = %s,
                    notes = COALESCE(%s, notes),
                    parsed_features_json = %s,
                    summary_text = COALESCE(%s, summary_text),
                    verified_at = %s
                WHERE artifact_id = %s
                """,
                dialect,
            ),
            (
                validation_status,
                notes,
                json.dumps(features, ensure_ascii=False),
                summary_text,
                verified_at,
                artifact_id,
            ),
        )
    return get_characterization_artifact(artifact_id, db_path=db_path)


def backfill_experiment_attachments_to_artifacts(db_path: Optional[str] = None) -> Dict[str, int]:
    """
    Scan saved `lab_experiments` attachments and ensure every image/file attachment
    has a corresponding `characterization_artifacts` record with parsed features.
    """
    from backend.cloud_storage import fetch_file_bytes, get_storage_status
    from experiments.characterization_parser import parse_characterization_bytes
    from experiments.storage import list_experiments

    init_characterization_db(db_path)
    existing = list_characterization_artifacts(limit=2000, db_path=db_path)
    known_paths = {(a["experiment_id"], a["storage_path"]) for a in existing}

    created = 0
    skipped = 0
    st_info = get_storage_status()
    bucket_name = st_info.get("bucket") or "local"

    for exp in list_experiments(db_path=db_path):
        items: List[Tuple[str, Dict[str, Any]]] = []
        for img in exp.characterization_images or []:
            items.append(("image", img))
        for fl in exp.characterization_files or []:
            items.append(("file", fl))

        for kind, rec in items:
            raw_url = str(rec.get("url") or rec.get("auth_proxy_url") or "")
            rel_path = ""
            if "/api/storage/file/" in raw_url:
                rel_path = raw_url.split("/api/storage/file/", 1)[1]
            elif "/uploads/" in raw_url:
                rel_path = raw_url.split("/uploads/", 1)[1]
            elif rec.get("filename"):
                prefix = "experiments/" if kind == "image" else "experiments/files/"
                rel_path = f"{prefix}{rec['filename']}"
            if not rel_path:
                continue
            if (exp.experiment_id, rel_path) in known_paths:
                skipped += 1
                continue

            content, mime_type = fetch_file_bytes(rel_path)
            orig_name = rec.get("original_filename") or rec.get("filename") or Path(rel_path).name
            declared = rec.get("image_type") or rec.get("file_category") or ""
            notes = rec.get("notes") or ""
            if content:
                parsed = parse_characterization_bytes(
                    content=content,
                    filename=orig_name,
                    declared_type=declared,
                    mime_type=mime_type,
                    notes=notes,
                )
            else:
                from experiments.characterization_parser import detect_modality

                parsed = {
                    "modality": detect_modality(orig_name, declared, notes),
                    "sha256": rec.get("sha256") or "",
                    "mime_type": rec.get("content_type") or "application/octet-stream",
                    "size_bytes": int(rec.get("size_bytes") or 0),
                    "parsed_features": {"numeric_measurements_verified": False},
                    "extraction_method": "attachment_metadata_backfill",
                    "summary_text": f"Attachment '{orig_name}' ({declared or 'Characterization'}) linked to {exp.experiment_id}.",
                }

            val_status = "verified" if parsed["parsed_features"].get("numeric_measurements_verified") and exp.verified_for_ml else "unverified"
            upsert_characterization_artifact(
                {
                    "experiment_id": exp.experiment_id,
                    "sample_id": exp.sample_id,
                    "modality": parsed["modality"],
                    "original_filename": orig_name,
                    "storage_path": rel_path,
                    "storage_bucket": bucket_name if rec.get("persistent_cloud") else "local",
                    "storage_verified": bool(rec.get("persistent_cloud") and content is not None),
                    "sha256": parsed["sha256"],
                    "mime_type": parsed["mime_type"],
                    "size_bytes": parsed["size_bytes"],
                    "parsed_features": parsed["parsed_features"],
                    "summary_text": parsed["summary_text"],
                    "extraction_method": parsed["extraction_method"],
                    "validation_status": val_status,
                    "provenance_source": "experiment_attachment_backfill",
                    "notes": notes,
                    "created_by": exp.operator,
                    "created_at": rec.get("uploaded_at") or _utc_now_iso(),
                },
                db_path=db_path,
            )
            known_paths.add((exp.experiment_id, rel_path))
            created += 1

    return {"created": created, "skipped": skipped}
