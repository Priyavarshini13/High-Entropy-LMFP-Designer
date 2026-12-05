"""
ECMT AI — SQLite to Supabase PostgreSQL & Private Storage Migration Tooling.

Safely prepares and migrates local SQLite experiment records (`data/lab_experiments.db`),
literature extraction reviews (`data/literature_review.db`), and local experiment
attachments (`data/uploads/experiments/...`) to Supabase PostgreSQL and the private
`ecmt-uploads` Supabase Storage bucket.

Key Safety Guarantees:
- Never deletes or modifies local SQLite databases or local uploaded files.
- Never stores or prints credentials, passwords, or JWT/API tokens in logs or manifests.
- `--dry-run` validates records, attachment files, sizes, and generates a migration
  manifest without contacting or modifying Supabase.
- Duplicate detection on both storage objects (`ecmt-uploads`) and database rows.
- Never overwrites newer remote PostgreSQL records unless `--overwrite-newer` is set.
- Explicit PostgreSQL transaction (`COMMIT` only on full verification, `ROLLBACK` on
  any failure) plus rollback cleanup of only newly uploaded objects on failure.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_EXP_SQLITE_PATH = PROJECT_ROOT / "data" / "lab_experiments.db"
DEFAULT_REV_SQLITE_PATH = PROJECT_ROOT / "data" / "literature_review.db"
DEFAULT_UPLOADS_DIR = PROJECT_ROOT / "data" / "uploads"
DEFAULT_BACKUP_DIR = PROJECT_ROOT / "data" / "backups"
DEFAULT_BUCKET_NAME = "ecmt-uploads"

REQUIRED_JSON_FIELDS = (
    "experiment_id",
    "sample_id",
    "status",
    "generated_formula",
)


class MigrationError(RuntimeError):
    """Raised when preflight, storage upload, or database transaction fails."""


def sanitize_error_message(message: Any) -> str:
    """Redact credentials, passwords, and bearer/api tokens from error diagnostics."""
    text = str(message or "")
    text = re.sub(r"://([^:/@\s]+):([^/@\s]+)@", r"://\1:[REDACTED]@", text)
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(apikey|token|password|secret)=([^\s&;]+)", r"\1=[REDACTED]", text)
    return text


def parse_iso_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a UTC-naive datetime for comparison."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def resolve_attachment_storage_path(entry: Dict[str, Any], kind: str) -> Optional[str]:
    """
    Resolve canonical relative path inside `data/uploads` and `ecmt-uploads`.

    Examples:
    - image: `experiments/exp_EXP-2FF79090_SEM_and_TEM_f0fc6b.jpg`
    - file:  `experiments/files/expfile_EXP-2FF79090_Charac_XRD_7377e8.jpg`
    Rejects directory traversal (`..`).
    """
    candidates: List[str] = []
    for key in ("storage_path", "relative_path", "auth_proxy_url", "url", "filename"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())

    for raw in candidates:
        cleaned = raw.split("?", 1)[0].replace("\\", "/")
        for prefix in ("/api/storage/file/", "api/storage/file/", "/uploads/", "uploads/"):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix):]
                break

        if cleaned.startswith(("http://", "https://", "data:", "blob:")):
            continue

        cleaned = cleaned.lstrip("/")
        if not cleaned:
            continue

        # Fallback when only bare filename was stored
        if "/" not in cleaned:
            subdir = "experiments/files" if kind == "file" else "experiments"
            cleaned = f"{subdir}/{cleaned}"

        parts = [p for p in cleaned.split("/") if p]
        if ".." in parts or any(p.startswith("..") for p in parts):
            raise MigrationError(f"Unsafe attachment path blocked (directory traversal): {raw}")

        return "/".join(parts)

    return None


def _safe_local_file(uploads_dir: Path, storage_path: str) -> Path:
    base_dir = uploads_dir.resolve()
    target = (uploads_dir / storage_path).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise MigrationError(f"Attachment path escapes upload root: {storage_path}") from exc
    return target


def collect_experiment_attachments(
    parsed_json: Dict[str, Any],
    uploads_dir: Path,
) -> List[Dict[str, Any]]:
    """Collect image and file attachment metadata linked inside an experiment payload."""
    attachments: List[Dict[str, Any]] = []
    experiment_id = str(parsed_json.get("experiment_id") or "")

    groups = (
        ("image", parsed_json.get("characterization_images") or []),
        ("file", parsed_json.get("characterization_files") or []),
    )
    for kind, items in groups:
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, dict):
                continue
            storage_path = resolve_attachment_storage_path(entry, kind)
            if not storage_path:
                continue
            local_path = _safe_local_file(uploads_dir, storage_path)
            exists = local_path.exists() and local_path.is_file()
            actual_size = local_path.stat().st_size if exists else None
            guessed_mime, _ = mimetypes.guess_type(storage_path)
            attachments.append(
                {
                    "experiment_id": experiment_id,
                    "kind": kind,
                    "filename": entry.get("filename") or local_path.name,
                    "original_filename": entry.get("original_filename") or local_path.name,
                    "storage_path": storage_path,
                    "local_path": str(local_path),
                    "exists": exists,
                    "size_bytes": actual_size if actual_size is not None else entry.get("size_bytes"),
                    "recorded_size_bytes": entry.get("size_bytes"),
                    "content_type": entry.get("content_type") or guessed_mime or "application/octet-stream",
                }
            )
    return attachments


def normalize_experiment_record(
    row: Dict[str, Any],
    bucket_name: str = DEFAULT_BUCKET_NAME,
    mark_cloud_storage: bool = False,
    migrated_storage_paths: Optional[set] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """
    Parse and normalize a `lab_experiments` SQLite row while preserving all fields.

    Preserves `experiment_name`, `sample_id`, composition, `synthesis_data`,
    `characterization_data`, `electrochemical_data` (including `cap_0_1c`),
    `notes`, `characterization_images`, and `characterization_files`.
    """
    raw_json = row.get("json_data") or "{}"
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise MigrationError(
            f"Invalid JSON in experiment '{row.get('experiment_id')}': {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise MigrationError(f"Experiment '{row.get('experiment_id')}' json_data must be a JSON object.")

    # Synchronize column-level fields with json_data cleanly without dropping nested attributes
    parsed.setdefault("experiment_id", row.get("experiment_id"))
    parsed.setdefault("sample_id", row.get("sample_id"))
    parsed.setdefault("experiment_name", "")
    parsed.setdefault("created_at", row.get("created_at"))
    parsed.setdefault("updated_at", row.get("updated_at"))
    parsed.setdefault("operator", row.get("operator"))
    parsed.setdefault("batch_id", row.get("batch_id"))
    parsed.setdefault("status", row.get("status"))
    parsed.setdefault("generated_formula", row.get("generated_formula"))
    parsed.setdefault("notes", "")
    parsed.setdefault("dopants", [])
    parsed.setdefault("synthesis_data", {})
    parsed.setdefault("characterization_data", {})
    parsed.setdefault("electrochemical_data", {})
    parsed.setdefault("characterization_images", [])
    parsed.setdefault("characterization_files", [])

    # Ensure cap_0_1c / initial_discharge_cap consistency if one is present
    elec = parsed.get("electrochemical_data")
    if isinstance(elec, dict):
        if elec.get("cap_0_1c") is None and elec.get("initial_discharge_cap") is not None:
            elec["cap_0_1c"] = elec["initial_discharge_cap"]
        elif elec.get("initial_discharge_cap") is None and elec.get("cap_0_1c") is not None:
            elec["initial_discharge_cap"] = elec["cap_0_1c"]

    if mark_cloud_storage:
        cloud_set = migrated_storage_paths or set()
        for kind, key in (("image", "characterization_images"), ("file", "characterization_files")):
            entries = parsed.get(key)
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                rel_path = resolve_attachment_storage_path(item, kind)
                if rel_path and (not cloud_set or rel_path in cloud_set):
                    item["url"] = f"/api/storage/file/{rel_path}"
                    item["auth_proxy_url"] = f"/api/storage/file/{rel_path}"
                    item["storage_path"] = rel_path
                    item["bucket"] = bucket_name
                    item["storage_mode"] = "supabase_private"
                    item["persistent_cloud"] = True

    missing_fields = [
        field for field in REQUIRED_JSON_FIELDS if not str(parsed.get(field) or "").strip()
    ]

    normalized_row = {
        "experiment_id": str(parsed["experiment_id"]),
        "sample_id": str(parsed["sample_id"]),
        "experiment_name": str(parsed.get("experiment_name") or ""),
        "created_at": str(row.get("created_at") or parsed.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or parsed.get("updated_at") or ""),
        "operator": parsed.get("operator"),
        "batch_id": parsed.get("batch_id"),
        "status": str(parsed["status"]),
        "generated_formula": str(parsed["generated_formula"]),
        "json_data": json.dumps(parsed, indent=2),
        "parsed_json": parsed,
    }
    return normalized_row, missing_fields


def create_safety_backups(
    exp_db_path: Path,
    rev_db_path: Path,
    uploads_dir: Path,
    backup_dir: Path,
    run_id: str,
) -> Dict[str, Any]:
    """Create non-destructive pre-migration snapshots of SQLite DBs and local uploads."""
    run_backup_dir = backup_dir / f"pre_migration_{run_id}"
    run_backup_dir.mkdir(parents=True, exist_ok=True)

    info: Dict[str, Any] = {
        "backup_dir": str(run_backup_dir),
        "exp_db_backup": None,
        "rev_db_backup": None,
        "uploads_backup": None,
    }

    if exp_db_path.exists():
        dst = run_backup_dir / exp_db_path.name
        shutil.copy2(exp_db_path, dst)
        info["exp_db_backup"] = str(dst)

    if rev_db_path.exists():
        dst = run_backup_dir / rev_db_path.name
        shutil.copy2(rev_db_path, dst)
        info["rev_db_backup"] = str(dst)

    exp_uploads = uploads_dir / "experiments"
    if exp_uploads.exists() and any(exp_uploads.rglob("*")):
        dst_uploads = run_backup_dir / "uploads_experiments"
        shutil.copytree(exp_uploads, dst_uploads, dirs_exist_ok=True)
        info["uploads_backup"] = str(dst_uploads)

    return info


class SupabaseStorageClient:
    """Thin REST client for private Supabase Storage bucket operations."""

    def __init__(
        self,
        supabase_url: str,
        supabase_key: str,
        bucket: str = DEFAULT_BUCKET_NAME,
        session: Optional[requests.Session] = None,
    ):
        self.supabase_url = supabase_url.rstrip("/")
        self.supabase_key = supabase_key
        self.bucket = bucket
        self.session = session or requests.Session()

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        hdrs = {
            "apikey": self.supabase_key,
            "Authorization": f"Bearer {self.supabase_key}",
        }
        if extra:
            hdrs.update(extra)
        return hdrs

    def _object_url(self, storage_path: str) -> str:
        encoded = quote(storage_path.lstrip("/"), safe="/")
        return f"{self.supabase_url}/storage/v1/object/{self.bucket}/{encoded}"

    def ensure_private_bucket(self) -> Tuple[bool, str]:
        """Verify target bucket exists and is strictly private (`public == false`)."""
        bucket_url = f"{self.supabase_url}/storage/v1/bucket/{self.bucket}"
        try:
            res = self.session.get(bucket_url, headers=self._headers(), timeout=10)
            if res.status_code == 200:
                meta = res.json() if res.content else {}
                if meta.get("public") is True:
                    return False, f"Bucket '{self.bucket}' is marked public=True; expected private bucket."
                return True, "Bucket verified private."

            if res.status_code not in (400, 404):
                return False, f"Bucket check failed (HTTP {res.status_code}): {sanitize_error_message(res.text)}"

            create_url = f"{self.supabase_url}/storage/v1/bucket"
            payload = {
                "id": self.bucket,
                "name": self.bucket,
                "public": False,
                "file_size_limit": 26214400,
                "allowed_mime_types": [
                    "image/png",
                    "image/jpeg",
                    "image/webp",
                    "image/tiff",
                    "application/pdf",
                    "text/csv",
                    "application/json",
                ],
            }
            created = self.session.post(
                create_url,
                headers=self._headers({"Content-Type": "application/json"}),
                json=payload,
                timeout=10,
            )
            if created.status_code in (200, 201):
                return True, f"Created private bucket '{self.bucket}'."
            return False, f"Failed creating private bucket (HTTP {created.status_code}): {sanitize_error_message(created.text)}"
        except Exception as exc:
            return False, f"Bucket check error: {sanitize_error_message(exc)}"

    def head_object(self, storage_path: str) -> Tuple[bool, Optional[int], Optional[str]]:
        """Check whether an object exists in the bucket and return its byte length."""
        url = self._object_url(storage_path)
        try:
            res = self.session.head(url, headers=self._headers(), timeout=10)
            if res.status_code == 200:
                raw_len = res.headers.get("content-length") or res.headers.get("Content-Length")
                size = int(raw_len) if raw_len is not None and str(raw_len).isdigit() else None
                return True, size, None
            if res.status_code in (400, 404):
                return False, None, None
            return False, None, f"HEAD failed (HTTP {res.status_code})"
        except Exception as exc:
            return False, None, sanitize_error_message(exc)

    def upload_object(
        self,
        storage_path: str,
        data: bytes,
        content_type: str,
        upsert: bool = False,
    ) -> Tuple[bool, Optional[str]]:
        """Upload binary bytes into the private bucket with explicit upsert control."""
        url = self._object_url(storage_path)
        headers = self._headers(
            {
                "Content-Type": content_type or "application/octet-stream",
                "x-upsert": "true" if upsert else "false",
            }
        )
        try:
            res = self.session.post(url, headers=headers, data=data, timeout=20)
            if res.status_code in (200, 201):
                return True, None
            return False, f"HTTP {res.status_code}: {sanitize_error_message(res.text)}"
        except Exception as exc:
            return False, sanitize_error_message(exc)

    def delete_objects(self, storage_paths: List[str]) -> Dict[str, bool]:
        """Remove only specified objects (used when rolling back newly uploaded run files)."""
        outcomes: Dict[str, bool] = {}
        for path in storage_paths:
            url = self._object_url(path)
            try:
                res = self.session.delete(url, headers=self._headers(), timeout=10)
                outcomes[path] = res.status_code in (200, 204, 404)
            except Exception:
                outcomes[path] = False
        return outcomes


def _deduplicate_attachments(raw_attachments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_path: Dict[str, Dict[str, Any]] = {}
    for item in raw_attachments:
        path = item["storage_path"]
        if path not in by_path:
            by_path[path] = {
                "storage_path": path,
                "kind": item["kind"],
                "filename": item["filename"],
                "original_filename": item["original_filename"],
                "local_path": item["local_path"],
                "exists": item["exists"],
                "size_bytes": item["size_bytes"],
                "content_type": item["content_type"],
                "experiment_ids": [item["experiment_id"]] if item["experiment_id"] else [],
                "status": "pending",
                "error": None,
            }
        else:
            exp_id = item["experiment_id"]
            if exp_id and exp_id not in by_path[path]["experiment_ids"]:
                by_path[path]["experiment_ids"].append(exp_id)
    return list(by_path.values())


def _read_sqlite_experiments(exp_db_path: Path) -> List[Dict[str, Any]]:
    if not exp_db_path.exists():
        return []
    conn = sqlite3.connect(exp_db_path)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM lab_experiments ORDER BY created_at ASC")
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def _read_sqlite_reviews(rev_db_path: Path) -> List[Dict[str, Any]]:
    if not rev_db_path.exists():
        return []
    conn = sqlite3.connect(rev_db_path)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='extraction_reviews'")
        if not cur.fetchone():
            return []
        cur.execute("SELECT * FROM extraction_reviews ORDER BY id ASC")
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def decide_experiment_action(
    local_rec: Dict[str, Any],
    remote_row: Optional[Dict[str, Any]],
    overwrite_newer: bool = False,
    skip_existing: bool = False,
) -> str:
    """Decide whether to insert, update, or skip an experiment record safely."""
    if remote_row is None:
        return "insert"

    same_json = (remote_row.get("json_data") or "").strip() == local_rec["json_data"].strip()
    same_sample = (remote_row.get("sample_id") or "") == local_rec["sample_id"]
    if same_json and same_sample:
        return "skipped_identical_duplicate"

    if skip_existing:
        return "skipped_existing_duplicate"

    local_dt = parse_iso_timestamp(local_rec.get("updated_at"))
    remote_dt = parse_iso_timestamp(remote_row.get("updated_at"))
    if remote_dt is not None and (local_dt is None or remote_dt > local_dt):
        return "updated_overwrote_newer" if overwrite_newer else "skipped_newer_remote"

    return "updated_from_newer_local"


def _connect_postgres(db_url: str):
    import psycopg2

    final_url = db_url
    sep = "&" if "?" in final_url else "?"
    if "connect_timeout" not in final_url:
        final_url = f"{final_url}{sep}connect_timeout=5"
        sep = "&"
    if "sslmode" not in final_url:
        final_url = f"{final_url}{sep}sslmode=require"
    return psycopg2.connect(final_url)


def _migrate_attachments_to_bucket(
    unique_attachments: List[Dict[str, Any]],
    storage_client: SupabaseStorageClient,
    bucket_name: str,
    overwrite_attachments: bool = False,
    allow_missing_attachments: bool = False,
) -> Tuple[List[str], List[str]]:
    """
    Upload missing local attachments to `ecmt-uploads` with duplicate detection.

    Returns `(newly_uploaded_paths, errors)`. On upload failure, newly uploaded
    objects from this run are rolled back so no partial artifacts are left behind.
    """
    errors: List[str] = []
    newly_uploaded_paths: List[str] = []

    if not unique_attachments:
        return newly_uploaded_paths, errors

    bucket_ok, bucket_msg = storage_client.ensure_private_bucket()
    if not bucket_ok:
        raise MigrationError(f"Private bucket preflight failed for '{bucket_name}': {bucket_msg}")

    for att in unique_attachments:
        storage_path = att["storage_path"]
        local_path = Path(att["local_path"])

        exists_remote, remote_size, head_err = storage_client.head_object(storage_path)
        if head_err:
            att["status"] = "head_check_failed"
            att["error"] = head_err
            errors.append(f"Attachment '{storage_path}' inspection failed: {head_err}")
            break

        if not att["exists"]:
            if exists_remote:
                att["status"] = "skipped_existing_remote_local_missing"
                continue
            att["status"] = "missing_local_file"
            att["error"] = f"Local file not found: {att['local_path']}"
            if not allow_missing_attachments:
                errors.append(f"Missing local attachment file: {storage_path}")
                break
            continue

        if exists_remote:
            if remote_size is not None and att["size_bytes"] is not None and remote_size != att["size_bytes"]:
                if not overwrite_attachments:
                    att["status"] = "skipped_size_mismatch_duplicate"
                    att["error"] = f"Remote size {remote_size} != local size {att['size_bytes']}"
                    continue
            elif not overwrite_attachments:
                att["status"] = "skipped_existing_duplicate"
                continue

        payload = local_path.read_bytes()
        ok, upload_err = storage_client.upload_object(
            storage_path=storage_path,
            data=payload,
            content_type=att["content_type"],
            upsert=overwrite_attachments and exists_remote,
        )
        if not ok:
            att["status"] = "upload_failed"
            att["error"] = upload_err or "Unknown storage upload error"
            errors.append(f"Upload failed for '{storage_path}': {att['error']}")
            break

        # Verify uploaded object metadata and size
        verified_exists, verified_size, verify_err = storage_client.head_object(storage_path)
        if not verified_exists or verify_err or (verified_size is not None and verified_size != len(payload)):
            att["status"] = "verification_failed"
            att["error"] = verify_err or f"Size check mismatch after upload ({verified_size} != {len(payload)})"
            newly_uploaded_paths.append(storage_path)
            errors.append(f"Post-upload verification failed for '{storage_path}': {att['error']}")
            break

        att["status"] = "uploaded_overwritten" if (exists_remote and overwrite_attachments) else "uploaded"
        if not exists_remote:
            newly_uploaded_paths.append(storage_path)

    if errors and newly_uploaded_paths:
        rollback_map = storage_client.delete_objects(newly_uploaded_paths)
        for att in unique_attachments:
            if rollback_map.get(att["storage_path"]):
                att["status"] = "rolled_back_after_failure"

    return newly_uploaded_paths, errors


def _write_manifest(manifest: Dict[str, Any], manifest_path: Path) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)


def _ensure_pg_schema(pg_cur) -> None:
    pg_cur.execute(
        """
        CREATE TABLE IF NOT EXISTS lab_experiments (
            experiment_id VARCHAR(255) PRIMARY KEY,
            sample_id VARCHAR(255) NOT NULL,
            created_at VARCHAR(255) NOT NULL,
            updated_at VARCHAR(255) NOT NULL,
            operator VARCHAR(255),
            batch_id VARCHAR(255),
            status VARCHAR(100) NOT NULL,
            generated_formula TEXT NOT NULL,
            json_data TEXT NOT NULL
        );
        """
    )
    pg_cur.execute(
        """
        CREATE TABLE IF NOT EXISTS extraction_reviews (
            id SERIAL PRIMARY KEY,
            source_pdf TEXT NOT NULL,
            page_number INTEGER,
            reference TEXT,
            composition TEXT,
            extracted_data TEXT NOT NULL,
            evidence_quote TEXT,
            status VARCHAR(50) NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TEXT
        );
        """
    )


def run_migration(
    dry_run: bool = False,
    strict: bool = False,
    overwrite_newer: bool = False,
    skip_existing: bool = False,
    overwrite_attachments: bool = False,
    allow_missing_attachments: bool = False,
    skip_attachments: bool = False,
    exp_db_path: Optional[Path] = None,
    rev_db_path: Optional[Path] = None,
    uploads_dir: Optional[Path] = None,
    backup_dir: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    bucket_name: Optional[str] = None,
    pg_connect_fn: Optional[Callable[[str], Any]] = None,
    storage_client: Optional[SupabaseStorageClient] = None,
) -> Dict[str, Any]:
    """
    Execute dry-run validation or live SQLite-to-Supabase migration.

    Returns the structured migration manifest dictionary (never containing secrets).
    Raises `MigrationError` if preflight, upload, or DB transaction fails in live
    mode (or in `--strict` dry-run mode).
    """
    resolved_exp_db = Path(exp_db_path or DEFAULT_EXP_SQLITE_PATH)
    resolved_rev_db = Path(rev_db_path or DEFAULT_REV_SQLITE_PATH)
    resolved_uploads = Path(uploads_dir or DEFAULT_UPLOADS_DIR)
    resolved_backups = Path(backup_dir or DEFAULT_BACKUP_DIR)
    resolved_bucket = bucket_name or os.environ.get("SUPABASE_STORAGE_BUCKET", DEFAULT_BUCKET_NAME)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resolved_manifest = Path(
        manifest_path or (resolved_backups / f"migration_manifest_{run_id}.json")
    )

    manifest: Dict[str, Any] = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "status": "initialized",
        "options": {
            "strict": strict,
            "overwrite_newer": overwrite_newer,
            "skip_existing": skip_existing,
            "overwrite_attachments": overwrite_attachments,
            "allow_missing_attachments": allow_missing_attachments,
            "skip_attachments": skip_attachments,
            "bucket": resolved_bucket,
        },
        "source": {
            "experiments_db": str(resolved_exp_db),
            "reviews_db": str(resolved_rev_db),
            "uploads_dir": str(resolved_uploads),
        },
        "backup": {},
        "db_transaction": "not_started",
        "summary": {
            "experiments_source_count": 0,
            "experiments_inserted": 0,
            "experiments_updated": 0,
            "experiments_skipped_identical": 0,
            "experiments_skipped_existing": 0,
            "experiments_skipped_newer_remote": 0,
            "experiments_failed": 0,
            "attachments_unique_count": 0,
            "attachments_would_upload": 0,
            "attachments_uploaded": 0,
            "attachments_skipped_duplicate": 0,
            "attachments_missing_local": 0,
            "attachments_failed": 0,
            "attachments_rolled_back": 0,
            "reviews_source_count": 0,
            "reviews_migrated": 0,
        },
        "experiments": [],
        "attachments": [],
        "errors": [],
        "manifest_path": str(resolved_manifest),
    }

    # 1. Create non-destructive local safety backups
    backup_info = create_safety_backups(
        exp_db_path=resolved_exp_db,
        rev_db_path=resolved_rev_db,
        uploads_dir=resolved_uploads,
        backup_dir=resolved_backups,
        run_id=run_id,
    )
    manifest["backup"] = backup_info

    # Read from snapshot copy if available so live SQLite files are never locked
    snapshot_exp_db = Path(backup_info["exp_db_backup"]) if backup_info["exp_db_backup"] else resolved_exp_db
    snapshot_rev_db = Path(backup_info["rev_db_backup"]) if backup_info["rev_db_backup"] else resolved_rev_db

    raw_exp_rows = _read_sqlite_experiments(snapshot_exp_db)
    raw_rev_rows = _read_sqlite_reviews(snapshot_rev_db)
    manifest["summary"]["experiments_source_count"] = len(raw_exp_rows)
    manifest["summary"]["reviews_source_count"] = len(raw_rev_rows)

    # 2. Validate & normalize experiment rows + collect attachment references
    normalized_records: List[Dict[str, Any]] = []
    all_raw_attachments: List[Dict[str, Any]] = []
    seen_exp_ids = set()

    for raw_row in raw_exp_rows:
        exp_id = str(raw_row.get("experiment_id") or "")
        if exp_id in seen_exp_ids:
            manifest["errors"].append(f"Duplicate local SQLite experiment_id detected: {exp_id}")
            continue
        seen_exp_ids.add(exp_id)

        norm, missing_fields = normalize_experiment_record(
            raw_row,
            bucket_name=resolved_bucket,
            mark_cloud_storage=not dry_run and not skip_attachments,
        )
        exp_attachments = collect_experiment_attachments(norm["parsed_json"], resolved_uploads)
        all_raw_attachments.extend(exp_attachments)

        if missing_fields:
            manifest["errors"].append(
                f"Experiment '{norm['experiment_id']}' missing required field(s): {', '.join(missing_fields)}"
            )

        normalized_records.append(norm)
        manifest["experiments"].append(
            {
                "experiment_id": norm["experiment_id"],
                "experiment_name": norm["experiment_name"],
                "sample_id": norm["sample_id"],
                "status": norm["status"],
                "generated_formula": norm["generated_formula"],
                "local_updated_at": norm["updated_at"],
                "remote_updated_at": None,
                "cap_0_1c": (norm["parsed_json"].get("electrochemical_data") or {}).get("cap_0_1c"),
                "has_notes": bool((norm["parsed_json"].get("notes") or "").strip()),
                "image_count": len(norm["parsed_json"].get("characterization_images") or []),
                "file_count": len(norm["parsed_json"].get("characterization_files") or []),
                "attachment_paths": [a["storage_path"] for a in exp_attachments],
                "missing_fields": missing_fields,
                "result": "validated" if not missing_fields else "validation_error",
            }
        )

    unique_attachments = _deduplicate_attachments(all_raw_attachments)
    manifest["attachments"] = unique_attachments
    manifest["summary"]["attachments_unique_count"] = len(unique_attachments)

    missing_local = [a for a in unique_attachments if not a["exists"]]
    manifest["summary"]["attachments_missing_local"] = len(missing_local)

    # 3. Dry-Run Exit (Zero remote connections / zero mutations)
    if dry_run:
        for att in unique_attachments:
            if not att["exists"]:
                att["status"] = "missing_local_file"
                manifest["errors"].append(f"Missing local attachment file: {att['storage_path']}")
            else:
                att["status"] = "would_upload_or_verify_duplicate"
                manifest["summary"]["attachments_would_upload"] += 1

        manifest["db_transaction"] = "skipped_dry_run"
        if manifest["errors"] and (strict or any(exp["missing_fields"] for exp in manifest["experiments"])):
            manifest["status"] = "dry_run_failed"
            _write_manifest(manifest, resolved_manifest)
            raise MigrationError("; ".join(manifest["errors"]))

        manifest["status"] = "dry_run_warnings" if manifest["errors"] else "dry_run_ready"
        _write_manifest(manifest, resolved_manifest)
        return manifest

    # 4. Live Mode Preflight
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url and pg_connect_fn is None:
        manifest["status"] = "preflight_failed"
        manifest["errors"].append("DATABASE_URL environment variable is not set for live migration.")
        _write_manifest(manifest, resolved_manifest)
        raise MigrationError(manifest["errors"][-1])

    if not skip_attachments and unique_attachments:
        if storage_client is None:
            supa_url = os.environ.get("SUPABASE_URL", "").strip()
            supa_key = (
                os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
                or os.environ.get("SUPABASE_KEY")
                or ""
            ).strip()
            if not supa_url or not supa_key:
                manifest["status"] = "preflight_failed"
                manifest["errors"].append(
                    "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY/SUPABASE_KEY are required for attachment migration."
                )
                _write_manifest(manifest, resolved_manifest)
                raise MigrationError(manifest["errors"][-1])
            storage_client = SupabaseStorageClient(supa_url, supa_key, bucket=resolved_bucket)

    if any(exp["missing_fields"] for exp in manifest["experiments"]):
        manifest["status"] = "preflight_failed"
        _write_manifest(manifest, resolved_manifest)
        raise MigrationError("; ".join(manifest["errors"]))

    # 5. Live Mode Step A: Attachment Upload to Private `ecmt-uploads`
    newly_uploaded_paths: List[str] = []
    if not skip_attachments and unique_attachments and storage_client is not None:
        try:
            newly_uploaded_paths, upload_errors = _migrate_attachments_to_bucket(
                unique_attachments=unique_attachments,
                storage_client=storage_client,
                bucket_name=resolved_bucket,
                overwrite_attachments=overwrite_attachments,
                allow_missing_attachments=allow_missing_attachments,
            )
        except MigrationError as exc:
            manifest["status"] = "preflight_failed"
            manifest["errors"].append(sanitize_error_message(exc))
            _write_manifest(manifest, resolved_manifest)
            raise

        for att in unique_attachments:
            st = att["status"]
            if st in ("uploaded", "uploaded_overwritten"):
                manifest["summary"]["attachments_uploaded"] += 1
            elif st.startswith("skipped_"):
                manifest["summary"]["attachments_skipped_duplicate"] += 1
            elif st == "rolled_back_after_failure":
                manifest["summary"]["attachments_rolled_back"] += 1
            elif st in ("upload_failed", "verification_failed", "head_check_failed", "missing_local_file"):
                manifest["summary"]["attachments_failed"] += 1

        if upload_errors:
            manifest["errors"].extend(upload_errors)
            manifest["status"] = "failed_storage_rollback"
            _write_manifest(manifest, resolved_manifest)
            raise MigrationError("; ".join(upload_errors))

    # Re-render json_data marking cloud storage ONLY for attachments confirmed uploaded/present
    confirmed_cloud_paths = {
        a["storage_path"]
        for a in unique_attachments
        if a["status"] in ("uploaded", "uploaded_overwritten", "skipped_existing_duplicate", "skipped_existing_remote_local_missing")
    }
    if confirmed_cloud_paths and not skip_attachments:
        refreshed_records: List[Dict[str, Any]] = []
        for raw_row in raw_exp_rows:
            norm, _ = normalize_experiment_record(
                raw_row,
                bucket_name=resolved_bucket,
                mark_cloud_storage=True,
                migrated_storage_paths=confirmed_cloud_paths,
            )
            refreshed_records.append(norm)
        normalized_records = refreshed_records

    # 6. Live Mode Step B: Explicit Transactional PostgreSQL Migration
    connector = pg_connect_fn or _connect_postgres
    try:
        pg_conn = connector(db_url)
    except Exception as exc:
        safe_err = f"Failed to connect to PostgreSQL: {sanitize_error_message(exc)}"
        manifest["errors"].append(safe_err)
        if newly_uploaded_paths and storage_client is not None:
            storage_client.delete_objects(newly_uploaded_paths)
            manifest["summary"]["attachments_rolled_back"] = len(newly_uploaded_paths)
        manifest["status"] = "failed_db_connection"
        _write_manifest(manifest, resolved_manifest)
        raise MigrationError(safe_err) from exc

    exp_manifest_by_id = {item["experiment_id"]: item for item in manifest["experiments"]}
    try:
        pg_conn.autocommit = False
        pg_cur = pg_conn.cursor()
        _ensure_pg_schema(pg_cur)

        # Fetch existing remote rows non-destructively for duplicate & timestamp checks
        pg_cur.execute("SELECT experiment_id, sample_id, updated_at, json_data FROM lab_experiments")
        remote_rows: Dict[str, Dict[str, Any]] = {}
        for r in pg_cur.fetchall():
            remote_rows[r[0]] = {
                "experiment_id": r[0],
                "sample_id": r[1],
                "updated_at": r[2],
                "json_data": r[3],
            }

        for rec in normalized_records:
            exp_id = rec["experiment_id"]
            remote_row = remote_rows.get(exp_id)
            m_entry = exp_manifest_by_id[exp_id]
            m_entry["remote_updated_at"] = remote_row.get("updated_at") if remote_row else None

            action = decide_experiment_action(
                local_rec=rec,
                remote_row=remote_row,
                overwrite_newer=overwrite_newer,
                skip_existing=skip_existing,
            )

            if action == "skipped_identical_duplicate":
                m_entry["result"] = action
                manifest["summary"]["experiments_skipped_identical"] += 1
                continue
            if action == "skipped_existing_duplicate":
                m_entry["result"] = action
                manifest["summary"]["experiments_skipped_existing"] += 1
                continue
            if action == "skipped_newer_remote":
                m_entry["result"] = action
                manifest["summary"]["experiments_skipped_newer_remote"] += 1
                continue

            if action == "insert":
                pg_cur.execute(
                    """
                    INSERT INTO lab_experiments (
                        experiment_id, sample_id, created_at, updated_at,
                        operator, batch_id, status, generated_formula, json_data
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (experiment_id) DO NOTHING;
                    """,
                    (
                        rec["experiment_id"],
                        rec["sample_id"],
                        rec["created_at"],
                        rec["updated_at"],
                        rec["operator"],
                        rec["batch_id"],
                        rec["status"],
                        rec["generated_formula"],
                        rec["json_data"],
                    ),
                )
                m_entry["result"] = "inserted"
                manifest["summary"]["experiments_inserted"] += 1
            else:
                pg_cur.execute(
                    """
                    INSERT INTO lab_experiments (
                        experiment_id, sample_id, created_at, updated_at,
                        operator, batch_id, status, generated_formula, json_data
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (experiment_id) DO UPDATE SET
                        sample_id = EXCLUDED.sample_id,
                        updated_at = EXCLUDED.updated_at,
                        operator = EXCLUDED.operator,
                        batch_id = EXCLUDED.batch_id,
                        status = EXCLUDED.status,
                        generated_formula = EXCLUDED.generated_formula,
                        json_data = EXCLUDED.json_data;
                    """,
                    (
                        rec["experiment_id"],
                        rec["sample_id"],
                        rec["created_at"],
                        rec["updated_at"],
                        rec["operator"],
                        rec["batch_id"],
                        rec["status"],
                        rec["generated_formula"],
                        rec["json_data"],
                    ),
                )
                m_entry["result"] = action
                manifest["summary"]["experiments_updated"] += 1

        # Migrate extraction_reviews inside the same transaction
        migrated_reviews = 0
        for row in raw_rev_rows:
            pg_cur.execute(
                """
                INSERT INTO extraction_reviews (
                    id, source_pdf, page_number, reference, composition,
                    extracted_data, evidence_quote, status, created_at, reviewed_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING;
                """,
                (
                    row["id"],
                    row["source_pdf"],
                    row["page_number"],
                    row["reference"],
                    row["composition"],
                    row["extracted_data"],
                    row["evidence_quote"],
                    row["status"],
                    row["created_at"],
                    row["reviewed_at"],
                ),
            )
            migrated_reviews += 1
        manifest["summary"]["reviews_migrated"] = migrated_reviews

        # Post-write in-transaction verification before committing
        pg_cur.execute("SELECT COUNT(*) FROM lab_experiments")
        dest_exp_count = int(pg_cur.fetchone()[0])
        if dest_exp_count < len(normalized_records):
            raise MigrationError(
                f"Post-write verification count mismatch: expected >= {len(normalized_records)}, got {dest_exp_count}"
            )

        pg_conn.commit()
        manifest["db_transaction"] = "committed"
        manifest["status"] = "completed"
        manifest["verification"] = {
            "dest_experiments_count": dest_exp_count,
            "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        try:
            pg_conn.rollback()
            manifest["db_transaction"] = "rolled_back"
        except Exception:
            manifest["db_transaction"] = "rollback_attempted"

        # Roll back newly uploaded storage objects so no orphaned files stay behind
        if newly_uploaded_paths and storage_client is not None:
            rollback_map = storage_client.delete_objects(newly_uploaded_paths)
            for att in unique_attachments:
                if rollback_map.get(att["storage_path"]):
                    att["status"] = "rolled_back_after_failure"
                    manifest["summary"]["attachments_rolled_back"] += 1

        for exp_entry in manifest["experiments"]:
            if exp_entry["result"] in ("inserted", "updated_from_newer_local", "updated_overwrote_newer"):
                exp_entry["result"] = "rolled_back"
                manifest["summary"]["experiments_failed"] += 1

        manifest["summary"]["experiments_inserted"] = 0
        manifest["summary"]["experiments_updated"] = 0
        manifest["summary"]["reviews_migrated"] = 0
        manifest["status"] = "failed_db_rolled_back"
        safe_err = sanitize_error_message(exc)
        manifest["errors"].append(safe_err)
        _write_manifest(manifest, resolved_manifest)
        raise MigrationError(safe_err) from exc
    finally:
        try:
            pg_conn.close()
        except Exception:
            pass

    _write_manifest(manifest, resolved_manifest)
    return manifest


def _print_summary(manifest: Dict[str, Any]) -> None:
    s = manifest["summary"]
    print("=" * 72)
    print(f"ECMT AI — SQLITE TO SUPABASE MIGRATION ({'DRY RUN' if manifest['dry_run'] else 'LIVE'})")
    print("=" * 72)
    print(f"Status          : {manifest['status']}")
    print(f"DB Transaction  : {manifest['db_transaction']}")
    print(f"Target Bucket   : {manifest['options']['bucket']} (private)")
    print(f"Safety Backup   : {manifest['backup'].get('backup_dir')}")
    print(f"Manifest JSON   : {manifest['manifest_path']}")
    print("-" * 72)
    print(
        f"Experiments     : {s['experiments_source_count']} source | "
        f"inserted={s['experiments_inserted']} updated={s['experiments_updated']} "
        f"skipped_identical={s['experiments_skipped_identical']} "
        f"skipped_newer_remote={s['experiments_skipped_newer_remote']} "
        f"failed={s['experiments_failed']}"
    )
    print(
        f"Attachments     : {s['attachments_unique_count']} unique | "
        f"would_upload={s['attachments_would_upload']} uploaded={s['attachments_uploaded']} "
        f"skipped_dup={s['attachments_skipped_duplicate']} missing={s['attachments_missing_local']} "
        f"failed={s['attachments_failed']} rolled_back={s['attachments_rolled_back']}"
    )
    print(f"Lit. Reviews    : {s['reviews_source_count']} source | migrated={s['reviews_migrated']}")
    print("-" * 72)
    for exp in manifest["experiments"]:
        print(
            f"  • {exp['experiment_id']} | sample={exp['sample_id']} | "
            f"name={exp['experiment_name'] or '(none)'} | cap_0_1c={exp['cap_0_1c']} | "
            f"imgs={exp['image_count']} files={exp['file_count']} | result={exp['result']}"
        )
    if manifest["attachments"]:
        print("-" * 72)
        for att in manifest["attachments"]:
            print(
                f"  • [{att['kind']}] {att['storage_path']} | "
                f"{att['size_bytes']} bytes | exists={att['exists']} | status={att['status']}"
            )
    if manifest["errors"]:
        print("-" * 72)
        print("Diagnostics / Errors:")
        for err in manifest["errors"]:
            print(f"  ! {err}")
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate local SQLite experiment records and attachments to Supabase PostgreSQL & private Storage."
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate local records & attachments and write manifest without touching Supabase.")
    parser.add_argument("--strict", action="store_true", help="Fail non-zero in --dry-run if any attachment is missing or validation fails.")
    parser.add_argument("--overwrite-newer", action="store_true", help="Allow overwriting remote rows whose updated_at is newer than local.")
    parser.add_argument("--skip-existing", action="store_true", help="Skip all existing remote experiment_id conflicts.")
    parser.add_argument("--overwrite-attachments", action="store_true", help="Overwrite existing duplicate objects in ecmt-uploads.")
    parser.add_argument("--allow-missing-attachments", action="store_true", help="Continue live migration if a local attachment file is missing.")
    parser.add_argument("--skip-attachments", action="store_true", help="Migrate database rows only without uploading storage attachments.")
    parser.add_argument("--manifest-path", type=Path, default=None, help="Optional custom output path for migration manifest JSON.")
    parser.add_argument("--backup-dir", type=Path, default=None, help="Optional backup root directory (defaults to data/backups).")
    args = parser.parse_args()

    try:
        manifest = run_migration(
            dry_run=args.dry_run,
            strict=args.strict,
            overwrite_newer=args.overwrite_newer,
            skip_existing=args.skip_existing,
            overwrite_attachments=args.overwrite_attachments,
            allow_missing_attachments=args.allow_missing_attachments,
            skip_attachments=args.skip_attachments,
            backup_dir=args.backup_dir,
            manifest_path=args.manifest_path,
        )
        _print_summary(manifest)
        return 0
    except MigrationError as exc:
        print(f"[MIGRATION ABORTED] {sanitize_error_message(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
