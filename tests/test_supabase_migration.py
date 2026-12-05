"""
Unit and Failure-Mode Tests for `scripts/migrate_sqlite_to_supabase.py`.

Covers:
1. `--dry-run` validation, safety backup creation, attachment size checks, and manifest output.
2. Full field preservation (`sample_id`, `experiment_name`, `cap_0_1c`, notes, image/file metadata).
3. Duplicate prevention on `ecmt-uploads` storage and `lab_experiments` DB rows.
4. Newer remote record protection (`skipped_newer_remote` unless `overwrite_newer=True`).
5. Missing local attachment handling and directory traversal blocking.
6. Partial upload failure with rollback of newly uploaded objects (preserving pre-existing ones).
7. Partial PostgreSQL transaction failure with explicit `ROLLBACK` and storage rollback.
8. Redaction of credentials/tokens from error diagnostics and manifest files.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from scripts.migrate_sqlite_to_supabase import (
    MigrationError,
    SupabaseStorageClient,
    run_migration,
    sanitize_error_message,
)


def _create_sample_exp_db(db_path: Path, records: List[Dict[str, Any]]) -> None:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE lab_experiments (
            experiment_id TEXT PRIMARY KEY,
            sample_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            operator TEXT,
            batch_id TEXT,
            status TEXT NOT NULL,
            generated_formula TEXT NOT NULL,
            json_data TEXT NOT NULL
        )
        """
    )
    for rec in records:
        cur.execute(
            """
            INSERT INTO lab_experiments (
                experiment_id, sample_id, created_at, updated_at,
                operator, batch_id, status, generated_formula, json_data
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec["experiment_id"],
                rec["sample_id"],
                rec["created_at"],
                rec["updated_at"],
                rec.get("operator", "Dr. Test"),
                rec.get("batch_id", "BATCH-01"),
                rec["status"],
                rec["generated_formula"],
                json.dumps(rec),
            ),
        )
    conn.commit()
    conn.close()


def _create_sample_rev_db(db_path: Path, count: int = 1) -> None:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE extraction_reviews (
            id INTEGER PRIMARY KEY,
            source_pdf TEXT NOT NULL,
            page_number INTEGER,
            reference TEXT,
            composition TEXT,
            extracted_data TEXT NOT NULL,
            evidence_quote TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        )
        """
    )
    for idx in range(1, count + 1):
        cur.execute(
            """
            INSERT INTO extraction_reviews (
                id, source_pdf, page_number, reference, composition,
                extracted_data, evidence_quote, status, created_at, reviewed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                idx,
                f"paper_{idx}.pdf",
                2,
                "Ref 2026",
                "LiMn0.7Fe0.3PO4",
                json.dumps({"cap_0_1c": 152.0}),
                "Specific capacity 152 mAh/g",
                "approved",
                "2026-12-01T10:00:00",
                "2026-12-01T10:05:00",
            ),
        )
    conn.commit()
    conn.close()


def _sample_experiment(
    exp_id: str,
    sample_id: str = "SMP-001",
    updated_at: str = "2026-12-02T12:00:00",
    with_attachments: bool = True,
) -> Dict[str, Any]:
    imgs = (
        [
            {
                "url": f"/api/storage/file/experiments/exp_{exp_id}_sem.png",
                "filename": f"exp_{exp_id}_sem.png",
                "original_filename": "sem_image.png",
                "image_type": "SEM Micrograph",
                "notes": "10kX magnification",
                "size_bytes": 12,
                "uploaded_at": updated_at,
            }
        ]
        if with_attachments
        else []
    )
    files = (
        [
            {
                "url": f"/api/storage/file/experiments/files/expfile_{exp_id}_xrd.csv",
                "filename": f"expfile_{exp_id}_xrd.csv",
                "original_filename": "xrd_scan.csv",
                "file_category": "XRD Data / Report",
                "notes": "Cu K-alpha",
                "size_bytes": 18,
                "content_type": "text/csv",
                "uploaded_at": updated_at,
            }
        ]
        if with_attachments
        else []
    )
    return {
        "experiment_id": exp_id,
        "experiment_name": f"Sol-Gel Trial {exp_id}",
        "sample_id": sample_id,
        "created_at": "2026-12-01T09:00:00",
        "updated_at": updated_at,
        "operator": "Dr. Priya",
        "batch_id": "B-2026-12",
        "notes": "Line 1: Uniform slurry\nLine 2: Clean XRD peaks",
        "status": "ELECTROCHEMICAL_TESTED",
        "generated_formula": "Li[Mn0.7Fe0.26Mg0.02Ti0.02]PO4",
        "mn_frac": 0.70,
        "fe_frac": 0.26,
        "dopants": [
            {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
            {"symbol": "Ti", "fraction": 0.02, "oxidation_state": 4},
        ],
        "carbon_wt_pct": 2.5,
        "cnt_wt_pct": 0.5,
        "mgo_enabled": False,
        "synthesis_route": "sol-gel",
        "synthesis_data": {"reaction_ph": 7.4, "calcination_temp_c": 680.0},
        "characterization_data": {"particle_size_nm": 135.0, "bet_surface_area_m2g": 20.1},
        "electrochemical_data": {
            "cap_0_1c": 154.6,
            "initial_discharge_cap": 154.6,
            "cap_1c": 136.0,
            "capacity_retention_pct": 94.2,
        },
        "characterization_images": imgs,
        "characterization_files": files,
    }


class _FakeResponse:
    def __init__(self, status_code: int, json_data: Any = None, headers: Optional[Dict[str, str]] = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.text = text
        self.content = json.dumps(json_data).encode("utf-8") if json_data is not None else b""

    def json(self):
        return self._json


class _FakeStorageSession:
    """In-memory mock of Supabase Storage REST API supporting fail/public injection."""

    def __init__(
        self,
        initial_objects: Optional[Dict[str, bytes]] = None,
        fail_upload_substring: Optional[str] = None,
        bucket_public: bool = False,
    ):
        self.objects: Dict[str, bytes] = dict(initial_objects or {})
        self.fail_upload_substring = fail_upload_substring
        self.bucket_public = bucket_public
        self.upload_calls: List[str] = []
        self.delete_calls: List[str] = []

    def _extract_object_path(self, url: str) -> str:
        marker = "/storage/v1/object/"
        after = url.split(marker, 1)[1]
        # drop `<bucket>/`
        return after.split("/", 1)[1]

    def get(self, url: str, headers=None, timeout=10):
        if "/storage/v1/bucket/" in url:
            return _FakeResponse(200, {"id": "ecmt-uploads", "public": self.bucket_public})
        return _FakeResponse(404, text="not found")

    def post(self, url: str, headers=None, json=None, data=None, timeout=10):
        if url.endswith("/storage/v1/bucket"):
            return _FakeResponse(201, {"name": "ecmt-uploads"})
        path = self._extract_object_path(url)
        self.upload_calls.append(path)
        if self.fail_upload_substring and self.fail_upload_substring in path:
            return _FakeResponse(500, text="Injected upstream storage error with Bearer secret_tok_123")
        if headers and headers.get("x-upsert") == "false" and path in self.objects:
            return _FakeResponse(409, text="Duplicate")
        self.objects[path] = data or b""
        return _FakeResponse(200, {"Key": path})

    def head(self, url: str, headers=None, timeout=10):
        path = self._extract_object_path(url)
        if path in self.objects:
            return _FakeResponse(200, headers={"Content-Length": str(len(self.objects[path]))})
        return _FakeResponse(404)

    def delete(self, url: str, headers=None, timeout=10):
        path = self._extract_object_path(url)
        self.delete_calls.append(path)
        self.objects.pop(path, None)
        return _FakeResponse(200)


class _FakePgCursor:
    def __init__(self, conn: "_FakePgConnection"):
        self.conn = conn
        self._last_rows: List[Tuple[Any, ...]] = []

    def execute(self, sql: str, params: Tuple[Any, ...] = ()):
        normalized = " ".join(sql.split())
        if normalized.startswith("CREATE TABLE IF NOT EXISTS"):
            return
        if normalized == "SELECT experiment_id, sample_id, updated_at, json_data FROM lab_experiments":
            self._last_rows = [
                (eid, row["sample_id"], row["updated_at"], row["json_data"])
                for eid, row in self.conn.staged_experiments.items()
            ]
            return
        if normalized == "SELECT COUNT(*) FROM lab_experiments":
            self._last_rows = [(len(self.conn.staged_experiments),)]
            return
        if normalized.startswith("INSERT INTO lab_experiments"):
            exp_id, sample_id, created_at, updated_at, operator, batch_id, status, formula, json_data = params
            if self.conn.fail_on_exp_id and exp_id == self.conn.fail_on_exp_id:
                raise RuntimeError("Simulated PostgreSQL error postgresql://postgres:super_secret_pw@db:6543/postgres")
            is_update = "DO UPDATE" in normalized
            if exp_id in self.conn.staged_experiments and not is_update:
                return
            self.conn.staged_experiments[exp_id] = {
                "experiment_id": exp_id,
                "sample_id": sample_id,
                "created_at": created_at,
                "updated_at": updated_at,
                "operator": operator,
                "batch_id": batch_id,
                "status": status,
                "generated_formula": formula,
                "json_data": json_data,
            }
            return
        if normalized.startswith("INSERT INTO extraction_reviews"):
            rev_id = params[0]
            if self.conn.fail_on_review_insert:
                raise RuntimeError("Simulated review insert error")
            if rev_id not in self.conn.staged_reviews:
                self.conn.staged_reviews[rev_id] = params
            return
        raise AssertionError(f"Unexpected SQL in test fake: {normalized}")

    def fetchall(self):
        return list(self._last_rows)

    def fetchone(self):
        return self._last_rows[0] if self._last_rows else None


class _FakePgConnection:
    def __init__(
        self,
        committed_experiments: Optional[Dict[str, Dict[str, Any]]] = None,
        fail_on_exp_id: Optional[str] = None,
        fail_on_review_insert: bool = False,
    ):
        self.committed_experiments: Dict[str, Dict[str, Any]] = copy.deepcopy(committed_experiments or {})
        self.staged_experiments: Dict[str, Dict[str, Any]] = copy.deepcopy(committed_experiments or {})
        self.committed_reviews: Dict[int, Any] = {}
        self.staged_reviews: Dict[int, Any] = {}
        self.autocommit = True
        self.commit_called = 0
        self.rollback_called = 0
        self.closed = False
        self.fail_on_exp_id = fail_on_exp_id
        self.fail_on_review_insert = fail_on_review_insert

    def cursor(self):
        return _FakePgCursor(self)

    def commit(self):
        self.commit_called += 1
        self.committed_experiments = copy.deepcopy(self.staged_experiments)
        self.committed_reviews = copy.deepcopy(self.staged_reviews)

    def rollback(self):
        self.rollback_called += 1
        self.staged_experiments = copy.deepcopy(self.committed_experiments)
        self.staged_reviews = copy.deepcopy(self.committed_reviews)

    def close(self):
        self.closed = True


def _write_local_attachments(uploads_dir: Path, exp_id: str) -> Tuple[Path, Path]:
    img_path = uploads_dir / "experiments" / f"exp_{exp_id}_sem.png"
    file_path = uploads_dir / "experiments" / "files" / f"expfile_{exp_id}_xrd.csv"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_bytes(b"PNGDATA_1234")  # 12 bytes
    file_path.write_bytes(b"2theta,int\n17,500\n")  # 18 bytes
    return img_path, file_path


def test_dry_run_validates_fields_attachments_and_creates_backup_and_manifest(tmp_path):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    exp1 = _sample_experiment("EXP-001", sample_id="SMP-A1")
    _create_sample_exp_db(exp_db, [exp1])
    _create_sample_rev_db(rev_db, count=2)
    img_file, csv_file = _write_local_attachments(uploads, "EXP-001")

    manifest = run_migration(
        dry_run=True,
        exp_db_path=exp_db,
        rev_db_path=rev_db,
        uploads_dir=uploads,
        backup_dir=backups,
        manifest_path=manifest_path,
    )

    assert manifest["status"] == "dry_run_ready"
    assert manifest["db_transaction"] == "skipped_dry_run"
    assert manifest["summary"]["experiments_source_count"] == 1
    assert manifest["summary"]["attachments_unique_count"] == 2
    assert manifest["summary"]["attachments_would_upload"] == 2
    assert manifest["summary"]["reviews_source_count"] == 2
    assert manifest["experiments"][0]["experiment_name"] == "Sol-Gel Trial EXP-001"
    assert manifest["experiments"][0]["cap_0_1c"] == 154.6
    assert Path(manifest["backup"]["exp_db_backup"]).exists()
    assert manifest_path.exists()
    # Local files untouched
    assert img_file.exists() and csv_file.exists() and exp_db.exists()


def test_live_migration_preserves_all_fields_and_skips_duplicates_and_newer_remote(tmp_path, monkeypatch):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    # EXP-NEW: new record with attachments
    exp_new = _sample_experiment("EXP-NEW", sample_id="SMP-NEW", updated_at="2026-12-03T10:00:00", with_attachments=True)
    # EXP-DUP: identical duplicate with an attachment already in Supabase
    exp_dup = _sample_experiment("EXP-DUP", sample_id="SMP-DUP", updated_at="2026-12-02T10:00:00", with_attachments=False)
    # EXP-NEWER: local is older than remote -> must NOT overwrite!
    exp_newer = _sample_experiment("EXP-NEWER", sample_id="SMP-LOCAL-OLD", updated_at="2026-12-01T10:00:00", with_attachments=False)
    # EXP-LOCAL-WINS: local is newer than remote -> updates including sample_id & notes
    exp_local_wins = _sample_experiment("EXP-LOCAL-WINS", sample_id="SMP-RENAMED", updated_at="2026-12-03T14:00:00", with_attachments=False)

    _create_sample_exp_db(exp_db, [exp_new, exp_dup, exp_newer, exp_local_wins])
    _create_sample_rev_db(rev_db, count=1)
    _write_local_attachments(uploads, "EXP-NEW")

    remote_newer_json = _sample_experiment("EXP-NEWER", sample_id="SMP-REMOTE-KEEP", updated_at="2026-12-03T15:00:00", with_attachments=False)
    remote_older_json = _sample_experiment("EXP-LOCAL-WINS", sample_id="SMP-OLD", updated_at="2026-11-30T10:00:00", with_attachments=False)

    existing_pg = {
        "EXP-DUP": {
            "experiment_id": "EXP-DUP",
            "sample_id": "SMP-DUP",
            "updated_at": "2026-12-02T10:00:00",
            "json_data": json.dumps(exp_dup, indent=2),
        },
        "EXP-NEWER": {
            "experiment_id": "EXP-NEWER",
            "sample_id": "SMP-REMOTE-KEEP",
            "updated_at": "2026-12-03T15:00:00",
            "json_data": json.dumps(remote_newer_json, indent=2),
        },
        "EXP-LOCAL-WINS": {
            "experiment_id": "EXP-LOCAL-WINS",
            "sample_id": "SMP-OLD",
            "updated_at": "2026-11-30T10:00:00",
            "json_data": json.dumps(remote_older_json, indent=2),
        },
    }

    # Pre-seed one of the two EXP-NEW files to test duplicate upload skip
    fake_session = _FakeStorageSession(
        initial_objects={"experiments/exp_EXP-NEW_sem.png": b"PNGDATA_1234"}
    )
    storage_client = SupabaseStorageClient("https://example.supabase.co", "service_key", "ecmt-uploads", session=fake_session)
    fake_pg = _FakePgConnection(committed_experiments=existing_pg)
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@pooler.supabase.com:6543/postgres")

    manifest = run_migration(
        dry_run=False,
        exp_db_path=exp_db,
        rev_db_path=rev_db,
        uploads_dir=uploads,
        backup_dir=backups,
        manifest_path=manifest_path,
        pg_connect_fn=lambda _url: fake_pg,
        storage_client=storage_client,
    )

    assert manifest["status"] == "completed"
    assert manifest["db_transaction"] == "committed"
    assert fake_pg.commit_called == 1
    assert fake_pg.rollback_called == 0

    # Storage: only the missing CSV was uploaded; pre-existing PNG was skipped without overwrite
    assert fake_session.upload_calls == ["experiments/files/expfile_EXP-NEW_xrd.csv"]
    assert manifest["summary"]["attachments_uploaded"] == 1
    assert manifest["summary"]["attachments_skipped_duplicate"] == 1

    # Newer remote row preserved; older remote row updated; identical duplicate skipped
    assert fake_pg.committed_experiments["EXP-NEWER"]["sample_id"] == "SMP-REMOTE-KEEP"
    assert fake_pg.committed_experiments["EXP-LOCAL-WINS"]["sample_id"] == "SMP-RENAMED"
    assert manifest["summary"]["experiments_inserted"] == 1
    assert manifest["summary"]["experiments_updated"] == 1
    assert manifest["summary"]["experiments_skipped_identical"] == 1
    assert manifest["summary"]["experiments_skipped_newer_remote"] == 1

    # Verify full metadata preservation in EXP-NEW committed json_data
    saved_new = json.loads(fake_pg.committed_experiments["EXP-NEW"]["json_data"])
    assert saved_new["experiment_name"] == "Sol-Gel Trial EXP-NEW"
    assert saved_new["electrochemical_data"]["cap_0_1c"] == 154.6
    assert "Line 2: Clean XRD peaks" in saved_new["notes"]
    assert saved_new["characterization_images"][0]["image_type"] == "SEM Micrograph"
    assert saved_new["characterization_images"][0]["storage_mode"] == "supabase_private"
    assert saved_new["characterization_files"][0]["file_category"] == "XRD Data / Report"


def test_overwrite_newer_flag_allows_explicit_override(tmp_path, monkeypatch):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    exp_local = _sample_experiment("EXP-OV", sample_id="SMP-LOCAL-OVERRIDE", updated_at="2026-12-01T08:00:00", with_attachments=False)
    _create_sample_exp_db(exp_db, [exp_local])
    _create_sample_rev_db(rev_db, count=0)

    existing_pg = {
        "EXP-OV": {
            "experiment_id": "EXP-OV",
            "sample_id": "SMP-REMOTE",
            "updated_at": "2026-12-03T18:00:00",
            "json_data": json.dumps(_sample_experiment("EXP-OV", sample_id="SMP-REMOTE", updated_at="2026-12-03T18:00:00", with_attachments=False)),
        }
    }
    fake_pg = _FakePgConnection(committed_experiments=existing_pg)
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@pooler.supabase.com:6543/postgres")

    manifest = run_migration(
        dry_run=False,
        overwrite_newer=True,
        skip_attachments=True,
        exp_db_path=exp_db,
        rev_db_path=rev_db,
        uploads_dir=uploads,
        backup_dir=backups,
        manifest_path=manifest_path,
        pg_connect_fn=lambda _url: fake_pg,
    )

    assert manifest["summary"]["experiments_updated"] == 1
    assert fake_pg.committed_experiments["EXP-OV"]["sample_id"] == "SMP-LOCAL-OVERRIDE"


def test_missing_attachment_aborts_before_db_write(tmp_path, monkeypatch):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    exp1 = _sample_experiment("EXP-MISS", with_attachments=True)
    _create_sample_exp_db(exp_db, [exp1])
    _create_sample_rev_db(rev_db, count=0)
    # Intentionally do NOT write files to `uploads`

    fake_session = _FakeStorageSession()
    storage_client = SupabaseStorageClient("https://example.supabase.co", "service_key", "ecmt-uploads", session=fake_session)
    pg_called = {"count": 0}

    def _fail_if_called(_url):
        pg_called["count"] += 1
        return _FakePgConnection()

    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@pooler.supabase.com:6543/postgres")

    with pytest.raises(MigrationError, match="Missing local attachment file"):
        run_migration(
            dry_run=False,
            exp_db_path=exp_db,
            rev_db_path=rev_db,
            uploads_dir=uploads,
            backup_dir=backups,
            manifest_path=manifest_path,
            pg_connect_fn=_fail_if_called,
            storage_client=storage_client,
        )

    assert pg_called["count"] == 0
    saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert saved_manifest["status"] == "failed_storage_rollback"
    assert saved_manifest["summary"]["attachments_missing_local"] == 2


def test_partial_upload_failure_rolls_back_only_newly_uploaded_files_and_redacts_tokens(tmp_path, monkeypatch):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    exp1 = _sample_experiment("EXP-FAILUP", with_attachments=True)
    _create_sample_exp_db(exp_db, [exp1])
    _create_sample_rev_db(rev_db, count=0)
    _write_local_attachments(uploads, "EXP-FAILUP")

    preexisting_key = "experiments/keep_existing.jpg"
    fake_session = _FakeStorageSession(
        initial_objects={preexisting_key: b"KEEP_ME"},
        fail_upload_substring="xrd.csv",
    )
    storage_client = SupabaseStorageClient("https://example.supabase.co", "service_key", "ecmt-uploads", session=fake_session)
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@pooler.supabase.com:6543/postgres")

    with pytest.raises(MigrationError, match="Upload failed"):
        run_migration(
            dry_run=False,
            exp_db_path=exp_db,
            rev_db_path=rev_db,
            uploads_dir=uploads,
            backup_dir=backups,
            manifest_path=manifest_path,
            pg_connect_fn=lambda _url: _FakePgConnection(),
            storage_client=storage_client,
        )

    # Pre-existing object kept; partial newly uploaded PNG rolled back
    assert preexisting_key in fake_session.objects
    assert "experiments/exp_EXP-FAILUP_sem.png" not in fake_session.objects
    assert "experiments/exp_EXP-FAILUP_sem.png" in fake_session.delete_calls

    manifest_text = manifest_path.read_text(encoding="utf-8")
    assert "secret_tok_123" not in manifest_text
    saved_manifest = json.loads(manifest_text)
    assert saved_manifest["summary"]["attachments_rolled_back"] == 1
    assert saved_manifest["summary"]["attachments_failed"] == 1


def test_partial_postgres_failure_triggers_full_db_and_storage_rollback(tmp_path, monkeypatch):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    manifest_path = tmp_path / "manifest.json"

    exp1 = _sample_experiment("EXP-OK1", with_attachments=True)
    exp2 = _sample_experiment("EXP-BOOM2", with_attachments=False)
    _create_sample_exp_db(exp_db, [exp1, exp2])
    _create_sample_rev_db(rev_db, count=1)
    _write_local_attachments(uploads, "EXP-OK1")

    fake_session = _FakeStorageSession()
    storage_client = SupabaseStorageClient("https://example.supabase.co", "service_key", "ecmt-uploads", session=fake_session)
    fake_pg = _FakePgConnection(fail_on_exp_id="EXP-BOOM2")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:super_secret_pw@pooler.supabase.com:6543/postgres")

    with pytest.raises(MigrationError, match="Simulated PostgreSQL error"):
        run_migration(
            dry_run=False,
            exp_db_path=exp_db,
            rev_db_path=rev_db,
            uploads_dir=uploads,
            backup_dir=backups,
            manifest_path=manifest_path,
            pg_connect_fn=lambda _url: fake_pg,
            storage_client=storage_client,
        )

    assert fake_pg.commit_called == 0
    assert fake_pg.rollback_called == 1
    # Neither EXP-OK1 nor EXP-BOOM2 exists in committed DB state after rollback
    assert fake_pg.committed_experiments == {}
    assert fake_pg.staged_experiments == {}
    # Newly uploaded attachments for EXP-OK1 were rolled back from storage
    assert fake_session.objects == {}

    manifest_raw = manifest_path.read_text(encoding="utf-8")
    assert "super_secret_pw" not in manifest_raw
    manifest_json = json.loads(manifest_raw)
    assert manifest_json["status"] == "failed_db_rolled_back"
    assert manifest_json["db_transaction"] == "rolled_back"
    assert manifest_json["summary"]["attachments_rolled_back"] == 2


def test_traversal_path_in_attachment_blocked(tmp_path):
    exp_db = tmp_path / "lab_experiments.db"
    rev_db = tmp_path / "literature_review.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"

    bad_exp = _sample_experiment("EXP-TRAV", with_attachments=False)
    bad_exp["characterization_images"] = [
        {"url": "/api/storage/file/../../.env", "filename": "../../.env"}
    ]
    _create_sample_exp_db(exp_db, [bad_exp])
    _create_sample_rev_db(rev_db, count=0)

    with pytest.raises(MigrationError, match="directory traversal"):
        run_migration(
            dry_run=True,
            exp_db_path=exp_db,
            rev_db_path=rev_db,
            uploads_dir=uploads,
            backup_dir=backups,
        )


def test_sanitize_error_message_redacts_secrets():
    raw = "Error connecting postgresql://postgres.abc:MyPass99@aws-0.pooler.supabase.com:6543/postgres Bearer eyJhbGciOi token=xyz123"
    cleaned = sanitize_error_message(raw)
    assert "MyPass99" not in cleaned
    assert "eyJhbGciOi" not in cleaned
    assert "xyz123" not in cleaned
    assert "[REDACTED]" in cleaned
