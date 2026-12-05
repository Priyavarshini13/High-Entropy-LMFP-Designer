"""
Durable Persistence Layer for Continuous Learning ML Registry, Training Pool,
Prediction Outcome Logs, Retraining Config, and Background Job State.

Persistence rules:
- Production (Render / ECMT_ENV=production / REQUIRE_POSTGRES=true):
  PostgreSQL (DATABASE_URL) is strictly required. Never falls back silently
  to ephemeral local SQLite.
- Local development / automated tests:
  Uses PostgreSQL when DATABASE_URL is configured (unless ALLOW_SQLITE_DEV=true
  or ML_REGISTRY_DB_PATH is explicitly set), or local SQLite (`data/ml_registry.db`).
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

DEFAULT_ML_SQLITE_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "ml_registry.db"

DEFAULT_CONFIG = {
    "min_new_records": 20,
    "min_new_groups": 5,
    "auto_trigger_enabled": True,
    "require_manual_approval": True,
    "max_mae_regression_pct": 2.0,
    "min_lab_groups_for_eval": 5,
}


class MLPersistenceError(RuntimeError):
    """Raised when production PostgreSQL persistence is unavailable or misconfigured."""


class ActiveRetrainingConflictError(RuntimeError):
    """Raised when attempting to enqueue a retraining job while one is already queued/running."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_production_runtime() -> bool:
    """Return True when running in a hosted production environment."""
    if str(os.environ.get("RENDER", "")).strip().lower() in ("1", "true", "yes"):
        return True
    if str(os.environ.get("RENDER_SERVICE_ID", "")).strip():
        return True
    if str(os.environ.get("ECMT_ENV", "")).strip().lower() in ("production", "prod"):
        return True
    if str(os.environ.get("REQUIRE_POSTGRES", "")).strip().lower() in ("1", "true", "yes"):
        return True
    return False


def _resolve_sqlite_path(db_path: Optional[str] = None) -> Path:
    if db_path:
        return Path(db_path)
    override = os.environ.get("ML_REGISTRY_DB_PATH", "").strip()
    if override:
        return Path(override)
    return DEFAULT_ML_SQLITE_PATH


_LOCAL_PG_PROBE: Dict[str, Any] = {"ok": None, "reason": None, "url": None}
_PG_POOL_CACHE: Dict[str, Any] = {}
_PG_POOL_LOCK = None
_INIT_SCHEMA_CACHE: set[str] = set()


def _get_pool_lock():
    global _PG_POOL_LOCK
    if _PG_POOL_LOCK is None:
        import threading
        _PG_POOL_LOCK = threading.Lock()
    return _PG_POOL_LOCK


def get_ml_persistence_info(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Describe active ML persistence engine without exposing connection credentials."""
    prod = is_production_runtime()
    sqlite_override = db_path or os.environ.get("ML_REGISTRY_DB_PATH", "").strip()
    db_url = os.environ.get("DATABASE_URL", "").strip()

    if sqlite_override and not prod:
        return {
            "mode": "SQLITE_LOCAL_DEV",
            "engine": "SQLite Local Dev/Test",
            "is_production": prod,
            "is_durable_production": False,
            "db_path": str(_resolve_sqlite_path(db_path)),
        }

    if db_url:
        if not prod and _LOCAL_PG_PROBE.get("url") == db_url and _LOCAL_PG_PROBE.get("ok") is False:
            return {
                "mode": "SQLITE_LOCAL_DEV_FALLBACK",
                "engine": "SQLite Local Dev (PostgreSQL unreachable on local IPv4)",
                "is_production": False,
                "is_durable_production": False,
                "db_path": str(_resolve_sqlite_path(db_path)),
                "fallback_reason": _LOCAL_PG_PROBE.get("reason"),
            }
        return {
            "mode": "POSTGRESQL",
            "engine": "PostgreSQL / Supabase",
            "is_production": prod,
            "is_durable_production": True,
        }

    if prod:
        return {
            "mode": "MISCONFIGURED_NO_DATABASE_URL",
            "engine": "Unavailable (DATABASE_URL required in production)",
            "is_production": True,
            "is_durable_production": False,
        }

    return {
        "mode": "SQLITE_LOCAL_DEV",
        "engine": "SQLite Local Dev/Test",
        "is_production": False,
        "is_durable_production": False,
        "db_path": str(_resolve_sqlite_path(db_path)),
    }


def _use_postgres(db_path: Optional[str] = None) -> bool:
    prod = is_production_runtime()
    sqlite_override = bool(db_path or os.environ.get("ML_REGISTRY_DB_PATH", "").strip())
    db_url = os.environ.get("DATABASE_URL", "").strip()

    if prod:
        if not db_url:
            raise MLPersistenceError(
                "Production ML persistence requires DATABASE_URL (PostgreSQL). Ephemeral SQLite fallback is prohibited."
            )
        return True

    if sqlite_override:
        return False
    if not db_url:
        return False
    if _LOCAL_PG_PROBE.get("url") == db_url and _LOCAL_PG_PROBE.get("ok") is False:
        return False
    return True


def _build_pg_dsn(raw_url: str) -> str:
    dsn = raw_url.strip()
    sep = "&" if "?" in dsn else "?"
    if "connect_timeout" not in dsn:
        dsn = f"{dsn}{sep}connect_timeout=5"
        sep = "&"
    if "sslmode" not in dsn:
        dsn = f"{dsn}{sep}sslmode=require"
    return dsn


def _get_pg_pool(raw_url: str):
    from psycopg2.pool import ThreadedConnectionPool

    dsn = _build_pg_dsn(raw_url)
    with _get_pool_lock():
        pool = _PG_POOL_CACHE.get(dsn)
        if pool is None or getattr(pool, "closed", False):
            pool = ThreadedConnectionPool(minconn=1, maxconn=5, dsn=dsn)
            _PG_POOL_CACHE[dsn] = pool
        return pool


def _connect_pg():
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        raise MLPersistenceError("DATABASE_URL is not configured.")
    try:
        pool = _get_pg_pool(db_url)
        conn = pool.getconn()
        if getattr(conn, "closed", 0):
            pool.putconn(conn, close=True)
            conn = pool.getconn()
        _LOCAL_PG_PROBE.update({"ok": True, "reason": None, "url": db_url})
        return conn, pool
    except Exception as exc:
        raise MLPersistenceError(f"PostgreSQL ML registry connection failed: {exc}") from exc


@contextmanager
def _db_cursor(db_path: Optional[str] = None) -> Iterator[Tuple[Any, str]]:
    """Yield `(cursor, dialect)` ('pg' or 'sqlite') inside a committed/rolled-back transaction."""
    conn = None
    pool = None
    use_pg = _use_postgres(db_path)
    if use_pg:
        try:
            conn, pool = _connect_pg()
        except MLPersistenceError as pg_exc:
            if is_production_runtime():
                raise
            _LOCAL_PG_PROBE.update(
                {"ok": False, "reason": str(pg_exc).splitlines()[0], "url": os.environ.get("DATABASE_URL", "").strip()}
            )
            use_pg = False

    if use_pg and conn is not None:
        conn.autocommit = False
        cur = conn.cursor()
        had_error = False
        try:
            yield cur, "pg"
            conn.commit()
        except Exception:
            had_error = True
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                cur.close()
            except Exception:
                pass
            if pool is not None:
                pool.putconn(conn, close=had_error or bool(getattr(conn, "closed", 0)))
            else:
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


def init_ml_db(db_path: Optional[str] = None) -> None:
    """Create ML registry, training pool, prediction log, config, and job tables if missing."""
    use_pg = _use_postgres(db_path)
    cache_key = ("pg:" + os.environ.get("DATABASE_URL", "").strip()) if use_pg else ("sqlite:" + str(_resolve_sqlite_path(db_path)))
    if cache_key in _INIT_SCHEMA_CACHE:
        return
    with _db_cursor(db_path) as (cur, dialect):
        bool_true = "TRUE" if dialect == "pg" else "1"
        bool_false = "FALSE" if dialect == "pg" else "0"
        bool_type = "BOOLEAN" if dialect == "pg" else "INTEGER"
        float_type = "DOUBLE PRECISION" if dialect == "pg" else "REAL"

        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ml_retraining_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                min_new_records INTEGER NOT NULL DEFAULT 20,
                min_new_groups INTEGER NOT NULL DEFAULT 5,
                auto_trigger_enabled {bool_type} NOT NULL DEFAULT {bool_true},
                require_manual_approval {bool_type} NOT NULL DEFAULT {bool_true},
                max_mae_regression_pct {float_type} NOT NULL DEFAULT 2.0,
                min_lab_groups_for_eval INTEGER NOT NULL DEFAULT 5,
                updated_at TEXT NOT NULL,
                updated_by TEXT
            );
            """
        )
        cur.execute(
            _q(
                f"""
                INSERT INTO ml_retraining_config (
                    id, min_new_records, min_new_groups, auto_trigger_enabled,
                    require_manual_approval, max_mae_regression_pct, min_lab_groups_for_eval,
                    updated_at, updated_by
                ) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING;
                """,
                dialect,
            ),
            (
                DEFAULT_CONFIG["min_new_records"],
                DEFAULT_CONFIG["min_new_groups"],
                True if dialect == "pg" else 1,
                True if dialect == "pg" else 1,
                DEFAULT_CONFIG["max_mae_regression_pct"],
                DEFAULT_CONFIG["min_lab_groups_for_eval"],
                utc_now_iso(),
                "system_init",
            ),
        )

        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ml_prediction_logs (
                prediction_id TEXT PRIMARY KEY,
                formula_string TEXT NOT NULL,
                inputs_json TEXT NOT NULL,
                predictions_json TEXT NOT NULL,
                model_version_id TEXT NOT NULL,
                linked_experiment_id TEXT,
                outcome_submitted {bool_type} NOT NULL DEFAULT {bool_false},
                created_by TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ml_training_records (
                record_id TEXT PRIMARY KEY,
                record_fingerprint TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL,
                source_ref_id TEXT,
                prediction_log_id TEXT,
                sample_id TEXT NOT NULL,
                batch_group_key TEXT NOT NULL,
                composition_json TEXT NOT NULL,
                features_json TEXT NOT NULL,
                targets_json TEXT NOT NULL,
                is_measured_outcome {bool_type} NOT NULL DEFAULT {bool_false},
                is_failed_experiment {bool_type} NOT NULL DEFAULT {bool_false},
                training_eligible {bool_type} NOT NULL DEFAULT {bool_false},
                validation_status TEXT NOT NULL,
                validation_errors_json TEXT NOT NULL,
                created_by TEXT,
                created_at TEXT NOT NULL,
                verified_at TEXT
            );
            """
        )
        if dialect == "pg":
            cur.execute("ALTER TABLE ml_training_records ADD COLUMN IF NOT EXISTS experiment_id VARCHAR(255);")
            cur.execute(
                "ALTER TABLE ml_training_records ADD COLUMN IF NOT EXISTS is_failed_experiment BOOLEAN NOT NULL DEFAULT FALSE;"
            )
        else:
            cols = {r[1] for r in cur.execute("PRAGMA table_info(ml_training_records)").fetchall()}
            if "experiment_id" not in cols:
                cur.execute("ALTER TABLE ml_training_records ADD COLUMN experiment_id TEXT;")
            if "is_failed_experiment" not in cols:
                cur.execute("ALTER TABLE ml_training_records ADD COLUMN is_failed_experiment INTEGER NOT NULL DEFAULT 0;")

        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ml_model_versions (
                version_id TEXT PRIMARY KEY,
                parent_version_id TEXT,
                status TEXT NOT NULL,
                is_active {bool_type} NOT NULL DEFAULT {bool_false},
                storage_prefix TEXT,
                storage_verified {bool_type} NOT NULL DEFAULT {bool_false},
                artifact_checksums_json TEXT NOT NULL,
                included_record_ids_json TEXT NOT NULL,
                included_record_count INTEGER NOT NULL DEFAULT 0,
                metrics_json TEXT NOT NULL,
                comparison_vs_active_json TEXT NOT NULL,
                comparison_vs_baseline_json TEXT NOT NULL,
                lab_evaluation_json TEXT NOT NULL,
                advantage_summary_json TEXT NOT NULL,
                dataset_summary_json TEXT NOT NULL,
                approved_by TEXT,
                created_at TEXT NOT NULL,
                promoted_at TEXT
            );
            """
        )

        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ml_retraining_runs (
                run_id TEXT PRIMARY KEY,
                trigger_type TEXT NOT NULL,
                status TEXT NOT NULL,
                eligible_records_count INTEGER NOT NULL DEFAULT 0,
                eligible_groups_count INTEGER NOT NULL DEFAULT 0,
                threshold_records INTEGER NOT NULL DEFAULT 20,
                threshold_groups INTEGER NOT NULL DEFAULT 5,
                dataset_fingerprint TEXT NOT NULL,
                candidate_version_id TEXT,
                worker_instance_id TEXT,
                heartbeat_at TEXT,
                error_message TEXT,
                started_at TEXT NOT NULL,
                completed_at TEXT
            );
            """
        )

        if dialect == "pg":
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_retrain
                    ON ml_retraining_runs ((1)) WHERE status IN ('queued', 'running');
                """
            )
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_version
                    ON ml_model_versions ((1)) WHERE is_active = TRUE;
                """
            )
        else:
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_retrain
                    ON ml_retraining_runs ((1)) WHERE status IN ('queued', 'running');
                """
            )
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_version
                    ON ml_model_versions ((1)) WHERE is_active = 1;
                """
            )
    _INIT_SCHEMA_CACHE.add(cache_key)


def get_retraining_config(db_path: Optional[str] = None) -> Dict[str, Any]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, _):
        cur.execute(
            """
            SELECT min_new_records, min_new_groups, auto_trigger_enabled,
                   require_manual_approval, max_mae_regression_pct,
                   min_lab_groups_for_eval, updated_at, updated_by
            FROM ml_retraining_config WHERE id = 1
            """
        )
        row = cur.fetchone()
        if not row:
            return dict(DEFAULT_CONFIG, updated_at=utc_now_iso(), updated_by="default")
        return {
            "min_new_records": int(row[0]),
            "min_new_groups": int(row[1]),
            "auto_trigger_enabled": bool(row[2]),
            "require_manual_approval": bool(row[3]),
            "max_mae_regression_pct": float(row[4]),
            "min_lab_groups_for_eval": int(row[5]),
            "updated_at": row[6],
            "updated_by": row[7],
        }


def update_retraining_config(
    min_new_records: Optional[int] = None,
    min_new_groups: Optional[int] = None,
    auto_trigger_enabled: Optional[bool] = None,
    max_mae_regression_pct: Optional[float] = None,
    updated_by: str = "researcher",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    cfg = get_retraining_config(db_path)
    new_records = cfg["min_new_records"] if min_new_records is None else max(1, int(min_new_records))
    new_groups = cfg["min_new_groups"] if min_new_groups is None else max(1, int(min_new_groups))
    new_auto = cfg["auto_trigger_enabled"] if auto_trigger_enabled is None else bool(auto_trigger_enabled)
    new_tol = cfg["max_mae_regression_pct"] if max_mae_regression_pct is None else max(0.0, float(max_mae_regression_pct))
    now_iso = utc_now_iso()

    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                UPDATE ml_retraining_config
                SET min_new_records = %s,
                    min_new_groups = %s,
                    auto_trigger_enabled = %s,
                    max_mae_regression_pct = %s,
                    updated_at = %s,
                    updated_by = %s
                WHERE id = 1
                """,
                dialect,
            ),
            (
                new_records,
                new_groups,
                new_auto if dialect == "pg" else int(new_auto),
                new_tol,
                now_iso,
                updated_by,
            ),
        )
    return get_retraining_config(db_path)


def log_prediction(
    prediction_id: str,
    formula_string: str,
    inputs: Dict[str, Any],
    predictions: Dict[str, Any],
    model_version_id: str,
    created_by: Optional[str] = None,
    db_path: Optional[str] = None,
) -> str:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                INSERT INTO ml_prediction_logs (
                    prediction_id, formula_string, inputs_json, predictions_json,
                    model_version_id, linked_experiment_id, outcome_submitted,
                    created_by, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (prediction_id) DO NOTHING
                """,
                dialect,
            ),
            (
                prediction_id,
                formula_string,
                json.dumps(inputs),
                json.dumps(predictions),
                model_version_id,
                None,
                False if dialect == "pg" else 0,
                created_by,
                utc_now_iso(),
            ),
        )
    return prediction_id


def get_prediction_log(prediction_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT prediction_id, formula_string, inputs_json, predictions_json,
                       model_version_id, linked_experiment_id, outcome_submitted,
                       created_by, created_at
                FROM ml_prediction_logs WHERE prediction_id = %s
                """,
                dialect,
            ),
            (prediction_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "prediction_id": row[0],
            "formula_string": row[1],
            "inputs": json.loads(row[2]),
            "predictions": json.loads(row[3]),
            "model_version_id": row[4],
            "linked_experiment_id": row[5],
            "outcome_submitted": bool(row[6]),
            "created_by": row[7],
            "created_at": row[8],
        }


def mark_prediction_outcome_submitted(
    prediction_id: str,
    linked_experiment_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                UPDATE ml_prediction_logs
                SET outcome_submitted = %s,
                    linked_experiment_id = COALESCE(%s, linked_experiment_id)
                WHERE prediction_id = %s
                """,
                dialect,
            ),
            (True if dialect == "pg" else 1, linked_experiment_id, prediction_id),
        )


def find_training_record_by_fingerprint(
    fingerprint: str,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT record_id, record_fingerprint, source_type, source_ref_id,
                       prediction_log_id, sample_id, batch_group_key, composition_json,
                       features_json, targets_json, is_measured_outcome, training_eligible,
                       validation_status, validation_errors_json, created_by, created_at, verified_at,
                       COALESCE(is_failed_experiment, %s), experiment_id
                FROM ml_training_records WHERE record_fingerprint = %s
                """,
                dialect,
            ),
            (False if dialect == "pg" else 0, fingerprint),
        )
        row = cur.fetchone()
        return _row_to_training_record(row) if row else None


def _row_to_training_record(row: Any) -> Dict[str, Any]:
    return {
        "record_id": row[0],
        "record_fingerprint": row[1],
        "source_type": row[2],
        "source_ref_id": row[3],
        "prediction_log_id": row[4],
        "sample_id": row[5],
        "batch_group_key": row[6],
        "composition": json.loads(row[7]),
        "features": json.loads(row[8]),
        "targets": json.loads(row[9]),
        "is_measured_outcome": bool(row[10]),
        "training_eligible": bool(row[11]),
        "validation_status": row[12],
        "validation_errors": json.loads(row[13]),
        "created_by": row[14],
        "created_at": row[15],
        "verified_at": row[16],
        "is_failed_experiment": bool(row[17]) if len(row) > 17 else False,
        "experiment_id": row[18] if len(row) > 18 else None,
    }


def insert_training_record(record: Dict[str, Any], db_path: Optional[str] = None) -> Tuple[bool, Dict[str, Any]]:
    """
    Insert a validated training record. Returns `(inserted_new, stored_record)`.
    Duplicate `record_fingerprint` is detected atomically and never overwrites silently.
    """
    init_ml_db(db_path)
    existing = find_training_record_by_fingerprint(record["record_fingerprint"], db_path=db_path)
    if existing:
        return False, existing

    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                INSERT INTO ml_training_records (
                    record_id, record_fingerprint, source_type, source_ref_id,
                    experiment_id, prediction_log_id, sample_id, batch_group_key, composition_json,
                    features_json, targets_json, is_measured_outcome, is_failed_experiment, training_eligible,
                    validation_status, validation_errors_json, created_by, created_at, verified_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (record_fingerprint) DO NOTHING
                """,
                dialect,
            ),
            (
                record["record_id"],
                record["record_fingerprint"],
                record["source_type"],
                record.get("source_ref_id"),
                record.get("experiment_id"),
                record.get("prediction_log_id"),
                record["sample_id"],
                record["batch_group_key"],
                json.dumps(record["composition"]),
                json.dumps(record["features"]),
                json.dumps(record["targets"]),
                bool(record["is_measured_outcome"]) if dialect == "pg" else int(bool(record["is_measured_outcome"])),
                bool(record.get("is_failed_experiment", False)) if dialect == "pg" else int(bool(record.get("is_failed_experiment", False))),
                bool(record["training_eligible"]) if dialect == "pg" else int(bool(record["training_eligible"])),
                record["validation_status"],
                json.dumps(record.get("validation_errors") or []),
                record.get("created_by"),
                record["created_at"],
                record.get("verified_at"),
            ),
        )

    stored = find_training_record_by_fingerprint(record["record_fingerprint"], db_path=db_path)
    assert stored is not None
    return stored["record_id"] == record["record_id"], stored


def list_training_records(
    eligible_only: bool = False,
    limit: int = 500,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        where_clause = ""
        if eligible_only:
            cond = "TRUE" if dialect == "pg" else "1"
            where_clause = f"WHERE training_eligible = {cond} AND is_measured_outcome = {cond}"
        cur.execute(
            _q(
                f"""
                SELECT record_id, record_fingerprint, source_type, source_ref_id,
                       prediction_log_id, sample_id, batch_group_key, composition_json,
                       features_json, targets_json, is_measured_outcome, training_eligible,
                       validation_status, validation_errors_json, created_by, created_at, verified_at,
                       COALESCE(is_failed_experiment, %s), experiment_id
                FROM ml_training_records
                {where_clause}
                ORDER BY created_at DESC
                LIMIT %s
                """,
                dialect,
            ),
            (False if dialect == "pg" else 0, limit),
        )
        return [_row_to_training_record(row) for row in cur.fetchall()]


def _row_to_model_version(row: Any) -> Dict[str, Any]:
    return {
        "version_id": row[0],
        "parent_version_id": row[1],
        "status": row[2],
        "is_active": bool(row[3]),
        "storage_prefix": row[4],
        "storage_verified": bool(row[5]),
        "artifact_checksums": json.loads(row[6]),
        "included_record_ids": json.loads(row[7]),
        "included_record_count": int(row[8]),
        "metrics": json.loads(row[9]),
        "comparison_vs_active": json.loads(row[10]),
        "comparison_vs_baseline": json.loads(row[11]),
        "lab_evaluation": json.loads(row[12]),
        "advantage_summary": json.loads(row[13]),
        "dataset_summary": json.loads(row[14]),
        "approved_by": row[15],
        "created_at": row[16],
        "promoted_at": row[17],
    }


def upsert_model_version(version: Dict[str, Any], db_path: Optional[str] = None) -> Dict[str, Any]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        is_act = bool(version.get("is_active", False))
        st_ver = bool(version.get("storage_verified", False))
        cur.execute(
            _q(
                """
                INSERT INTO ml_model_versions (
                    version_id, parent_version_id, status, is_active,
                    storage_prefix, storage_verified, artifact_checksums_json,
                    included_record_ids_json, included_record_count,
                    metrics_json, comparison_vs_active_json, comparison_vs_baseline_json,
                    lab_evaluation_json, advantage_summary_json, dataset_summary_json,
                    approved_by, created_at, promoted_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (version_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    storage_prefix = EXCLUDED.storage_prefix,
                    storage_verified = EXCLUDED.storage_verified,
                    artifact_checksums_json = EXCLUDED.artifact_checksums_json,
                    included_record_ids_json = EXCLUDED.included_record_ids_json,
                    included_record_count = EXCLUDED.included_record_count,
                    metrics_json = EXCLUDED.metrics_json,
                    comparison_vs_active_json = EXCLUDED.comparison_vs_active_json,
                    comparison_vs_baseline_json = EXCLUDED.comparison_vs_baseline_json,
                    lab_evaluation_json = EXCLUDED.lab_evaluation_json,
                    advantage_summary_json = EXCLUDED.advantage_summary_json,
                    dataset_summary_json = EXCLUDED.dataset_summary_json,
                    approved_by = EXCLUDED.approved_by,
                    promoted_at = EXCLUDED.promoted_at
                """,
                dialect,
            ),
            (
                version["version_id"],
                version.get("parent_version_id"),
                version["status"],
                is_act if dialect == "pg" else int(is_act),
                version.get("storage_prefix"),
                st_ver if dialect == "pg" else int(st_ver),
                json.dumps(version.get("artifact_checksums") or {}),
                json.dumps(version.get("included_record_ids") or []),
                int(version.get("included_record_count", len(version.get("included_record_ids") or []))),
                json.dumps(version.get("metrics") or {}),
                json.dumps(version.get("comparison_vs_active") or {}),
                json.dumps(version.get("comparison_vs_baseline") or {}),
                json.dumps(version.get("lab_evaluation") or {}),
                json.dumps(version.get("advantage_summary") or {}),
                json.dumps(version.get("dataset_summary") or {}),
                version.get("approved_by"),
                version.get("created_at") or utc_now_iso(),
                version.get("promoted_at"),
            ),
        )
    stored = get_model_version(version["version_id"], db_path=db_path)
    assert stored is not None
    return stored


def get_model_version(version_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT version_id, parent_version_id, status, is_active, storage_prefix,
                       storage_verified, artifact_checksums_json, included_record_ids_json,
                       included_record_count, metrics_json, comparison_vs_active_json,
                       comparison_vs_baseline_json, lab_evaluation_json, advantage_summary_json,
                       dataset_summary_json, approved_by, created_at, promoted_at
                FROM ml_model_versions WHERE version_id = %s
                """,
                dialect,
            ),
            (version_id,),
        )
        row = cur.fetchone()
        return _row_to_model_version(row) if row else None


def get_active_model_version(db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cond = "TRUE" if dialect == "pg" else "1"
        cur.execute(
            f"""
            SELECT version_id, parent_version_id, status, is_active, storage_prefix,
                   storage_verified, artifact_checksums_json, included_record_ids_json,
                   included_record_count, metrics_json, comparison_vs_active_json,
                   comparison_vs_baseline_json, lab_evaluation_json, advantage_summary_json,
                   dataset_summary_json, approved_by, created_at, promoted_at
            FROM ml_model_versions WHERE is_active = {cond} LIMIT 1
            """
        )
        row = cur.fetchone()
        return _row_to_model_version(row) if row else None


def list_model_versions(limit: int = 50, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT version_id, parent_version_id, status, is_active, storage_prefix,
                       storage_verified, artifact_checksums_json, included_record_ids_json,
                       included_record_count, metrics_json, comparison_vs_active_json,
                       comparison_vs_baseline_json, lab_evaluation_json, advantage_summary_json,
                       dataset_summary_json, approved_by, created_at, promoted_at
                FROM ml_model_versions ORDER BY created_at DESC LIMIT %s
                """,
                dialect,
            ),
            (limit,),
        )
        return [_row_to_model_version(row) for row in cur.fetchall()]


def activate_model_version(
    version_id: str,
    approved_by: str,
    promoted_status: str = "active",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically deactivate current active version (archiving it) and activate `version_id`."""
    init_ml_db(db_path)
    now_iso = utc_now_iso()
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                f"""
                UPDATE ml_model_versions
                SET is_active = %s,
                    status = CASE WHEN status = 'active' THEN 'archived' ELSE status END
                WHERE is_active = {"TRUE" if dialect == "pg" else "1"} AND version_id <> %s
                """,
                dialect,
            ),
            (False if dialect == "pg" else 0, version_id),
        )
        cur.execute(
            _q(
                """
                UPDATE ml_model_versions
                SET is_active = %s,
                    status = %s,
                    approved_by = %s,
                    promoted_at = %s
                WHERE version_id = %s
                """,
                dialect,
            ),
            (True if dialect == "pg" else 1, promoted_status, approved_by, now_iso, version_id),
        )
    res = get_model_version(version_id, db_path=db_path)
    if not res:
        raise MLPersistenceError(f"Model version '{version_id}' not found during activation.")
    return res


def _row_to_retraining_run(row: Any) -> Dict[str, Any]:
    return {
        "run_id": row[0],
        "trigger_type": row[1],
        "status": row[2],
        "eligible_records_count": int(row[3]),
        "eligible_groups_count": int(row[4]),
        "threshold_records": int(row[5]),
        "threshold_groups": int(row[6]),
        "dataset_fingerprint": row[7],
        "candidate_version_id": row[8],
        "worker_instance_id": row[9],
        "heartbeat_at": row[10],
        "error_message": row[11],
        "started_at": row[12],
        "completed_at": row[13],
    }


def create_retraining_run(run: Dict[str, Any], db_path: Optional[str] = None) -> Dict[str, Any]:
    """Insert a new retraining job; raises ActiveRetrainingConflictError if one is queued/running."""
    init_ml_db(db_path)
    try:
        with _db_cursor(db_path) as (cur, dialect):
            cur.execute(
                _q(
                    """
                    INSERT INTO ml_retraining_runs (
                        run_id, trigger_type, status, eligible_records_count,
                        eligible_groups_count, threshold_records, threshold_groups,
                        dataset_fingerprint, candidate_version_id, worker_instance_id,
                        heartbeat_at, error_message, started_at, completed_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    dialect,
                ),
                (
                    run["run_id"],
                    run["trigger_type"],
                    run["status"],
                    int(run["eligible_records_count"]),
                    int(run["eligible_groups_count"]),
                    int(run["threshold_records"]),
                    int(run["threshold_groups"]),
                    run["dataset_fingerprint"],
                    run.get("candidate_version_id"),
                    run.get("worker_instance_id"),
                    run.get("heartbeat_at") or utc_now_iso(),
                    run.get("error_message"),
                    run.get("started_at") or utc_now_iso(),
                    run.get("completed_at"),
                ),
            )
    except Exception as exc:
        msg = str(exc).lower()
        if "uq_ml_single_active_retrain" in msg or "unique constraint" in msg or "unique violation" in msg:
            raise ActiveRetrainingConflictError("A retraining job is already queued or running.") from exc
        raise
    stored = get_retraining_run(run["run_id"], db_path=db_path)
    assert stored is not None
    return stored


def update_retraining_run(
    run_id: str,
    status: Optional[str] = None,
    candidate_version_id: Optional[str] = None,
    heartbeat_at: Optional[str] = None,
    error_message: Optional[str] = None,
    completed_at: Optional[str] = None,
    worker_instance_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    updates: List[str] = []
    params: List[Any] = []
    for col, val in (
        ("status", status),
        ("candidate_version_id", candidate_version_id),
        ("heartbeat_at", heartbeat_at),
        ("error_message", error_message),
        ("completed_at", completed_at),
        ("worker_instance_id", worker_instance_id),
    ):
        if val is not None:
            updates.append(f"{col} = %s")
            params.append(val)
    if not updates:
        return get_retraining_run(run_id, db_path=db_path)
    params.append(run_id)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(f"UPDATE ml_retraining_runs SET {', '.join(updates)} WHERE run_id = %s", dialect),
            tuple(params),
        )
    return get_retraining_run(run_id, db_path=db_path)


def get_retraining_run(run_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT run_id, trigger_type, status, eligible_records_count,
                       eligible_groups_count, threshold_records, threshold_groups,
                       dataset_fingerprint, candidate_version_id, worker_instance_id,
                       heartbeat_at, error_message, started_at, completed_at
                FROM ml_retraining_runs WHERE run_id = %s
                """,
                dialect,
            ),
            (run_id,),
        )
        row = cur.fetchone()
        return _row_to_retraining_run(row) if row else None


def get_active_retraining_run(db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, _):
        cur.execute(
            """
            SELECT run_id, trigger_type, status, eligible_records_count,
                   eligible_groups_count, threshold_records, threshold_groups,
                   dataset_fingerprint, candidate_version_id, worker_instance_id,
                   heartbeat_at, error_message, started_at, completed_at
            FROM ml_retraining_runs
            WHERE status IN ('queued', 'running')
            ORDER BY started_at DESC LIMIT 1
            """
        )
        row = cur.fetchone()
        return _row_to_retraining_run(row) if row else None


def list_retraining_runs(limit: int = 30, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT run_id, trigger_type, status, eligible_records_count,
                       eligible_groups_count, threshold_records, threshold_groups,
                       dataset_fingerprint, candidate_version_id, worker_instance_id,
                       heartbeat_at, error_message, started_at, completed_at
                FROM ml_retraining_runs ORDER BY started_at DESC LIMIT %s
                """,
                dialect,
            ),
            (limit,),
        )
        return [_row_to_retraining_run(row) for row in cur.fetchall()]


def has_completed_run_for_fingerprint(dataset_fingerprint: str, db_path: Optional[str] = None) -> bool:
    init_ml_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                SELECT COUNT(*) FROM ml_retraining_runs
                WHERE dataset_fingerprint = %s AND status IN ('queued', 'running', 'completed')
                """,
                dialect,
            ),
            (dataset_fingerprint,),
        )
        row = cur.fetchone()
        return bool(row and int(row[0]) > 0)


def recover_interrupted_runs_on_startup(
    current_worker_id: str,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    On server startup/restart, mark interrupted `running` jobs as failed (so active model
    stays safe and the partial-unique lock clears) and identify any `queued` job to resume.
    """
    init_ml_db(db_path)
    now_iso = utc_now_iso()
    interrupted_ids: List[str] = []
    queued_run: Optional[Dict[str, Any]] = None

    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            """
            SELECT run_id, worker_instance_id FROM ml_retraining_runs WHERE status = 'running'
            """
        )
        for row in cur.fetchall():
            if row[1] != current_worker_id:
                interrupted_ids.append(row[0])

        for rid in interrupted_ids:
            cur.execute(
                _q(
                    """
                    UPDATE ml_retraining_runs
                    SET status = 'failed',
                        error_message = 'Interrupted by server restart or worker crash before completion.',
                        completed_at = %s
                    WHERE run_id = %s
                    """,
                    dialect,
                ),
                (now_iso, rid),
            )

        cur.execute(
            """
            SELECT run_id, trigger_type, status, eligible_records_count,
                   eligible_groups_count, threshold_records, threshold_groups,
                   dataset_fingerprint, candidate_version_id, worker_instance_id,
                   heartbeat_at, error_message, started_at, completed_at
            FROM ml_retraining_runs WHERE status = 'queued'
            ORDER BY started_at ASC LIMIT 1
            """
        )
        qrow = cur.fetchone()
        if qrow:
            queued_run = _row_to_retraining_run(qrow)

    return {
        "interrupted_runs_recovered": interrupted_ids,
        "queued_run_to_resume": queued_run,
    }
