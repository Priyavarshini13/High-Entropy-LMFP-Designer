"""
Database Persistence Manager for HE-LMFP Laboratory Experiments.

Supports dual-backend persistence:
- LOCAL MODE (Default): SQLite local file database ('data/lab_experiments.db').
- CLOUD MODE: PostgreSQL / Supabase shared database via 'DATABASE_URL' environment variable.
  Includes automatic SQLite fallback if PostgreSQL is unreachable or times out.
"""

import os
import json
import sqlite3
import logging
import pandas as pd
from typing import List, Optional, Dict, Any
from datetime import datetime
from .models import LabExperiment, ExperimentStatus

logger = logging.getLogger("experiments.storage")

DEFAULT_DB_PATH = os.path.join("data", "lab_experiments.db")


def _resolve_db_path(db_path: Optional[str] = None) -> str:
    """Resolve database path, respecting environment overrides for isolated test runs."""
    if db_path is not None:
        return db_path
    return os.environ.get("LAB_EXPERIMENTS_DB_PATH") or DEFAULT_DB_PATH


def _should_use_postgres(db_path: Optional[str] = None) -> bool:
    """Use PostgreSQL when DATABASE_URL is configured, unless an explicit local SQLite override is provided in dev/tests."""
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        return False
    is_prod = (
        str(os.environ.get("RENDER", "")).strip().lower() in ("1", "true", "yes")
        or bool(str(os.environ.get("RENDER_SERVICE_ID", "")).strip())
        or str(os.environ.get("ECMT_ENV", "")).strip().lower() in ("production", "prod")
        or str(os.environ.get("REQUIRE_POSTGRES", "")).strip().lower() in ("1", "true", "yes")
    )
    if not is_prod and (db_path is not None or os.environ.get("LAB_EXPERIMENTS_DB_PATH")):
        return False
    return True


def get_database_mode_info(db_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Return database connection mode details.
    
    LOCAL MODE: Default SQLite file database ('data/lab_experiments.db').
    CLOUD MODE: External PostgreSQL/Supabase database via DATABASE_URL environment variable.
    """
    if _should_use_postgres(db_path):
        return {
            "mode": "CLOUD_MODE",
            "engine": "PostgreSQL / Supabase",
            "connection": "DATABASE_URL environment variable active",
            "is_local_sqlite": False
        }

    return {
        "mode": "LOCAL_MODE",
        "engine": "SQLite File Database",
        "db_path": _resolve_db_path(db_path),
        "is_local_sqlite": True
    }


_EXP_PG_POOL_CACHE: Dict[str, Any] = {}
_EXP_PG_POOL_LOCK = None


def _build_pg_dsn(db_url: str) -> str:
    sep = "&" if "?" in db_url else "?"
    if "connect_timeout" not in db_url:
        db_url = f"{db_url}{sep}connect_timeout=5"
        sep = "&"
    if "sslmode" not in db_url:
        db_url = f"{db_url}{sep}sslmode=require"
    return db_url


def _get_pg_connection(db_url: str):
    import psycopg2
    from psycopg2.pool import ThreadedConnectionPool
    import threading

    global _EXP_PG_POOL_LOCK
    if _EXP_PG_POOL_LOCK is None:
        _EXP_PG_POOL_LOCK = threading.Lock()
    dsn = _build_pg_dsn(db_url.strip())
    try:
        with _EXP_PG_POOL_LOCK:
            pool = _EXP_PG_POOL_CACHE.get(dsn)
            if pool is None or getattr(pool, "closed", False):
                pool = ThreadedConnectionPool(minconn=1, maxconn=4, dsn=dsn)
                _EXP_PG_POOL_CACHE[dsn] = pool
        conn = pool.getconn()
        if getattr(conn, "closed", 0):
            pool.putconn(conn, close=True)
            conn = pool.getconn()
        conn._ecmt_pool = pool  # type: ignore[attr-defined]
        return conn
    except psycopg2.OperationalError as err:
        err_msg = str(err)
        if "could not translate host name" in err_msg or "Name or service not known" in err_msg:
            raise RuntimeError(
                "Supabase PostgreSQL Connection Error (DNS / IPv6 issue):\n"
                "Direct Supabase hostnames ('db.<ref>.supabase.co') are IPv6-only.\n"
                "To connect from an IPv4 network/laptop, use the Supabase Connection Pooler connection string:\n"
                "  Hostname: aws-0-[region].pooler.supabase.com (or pooler.supabase.com)\n"
                "  Port: 6543 (Session Mode)\n"
                "  Username format: postgres.[project_ref]\n"
                f"Original Driver Error: {err_msg}"
            ) from err
        elif "timed out" in err_msg.lower() or "10060" in err_msg:
            raise RuntimeError(
                "Supabase PostgreSQL Connection Timeout Error:\n"
                "TCP connection to the host timed out.\n"
                f"Original Driver Error: {err_msg}"
            ) from err
        raise


def _release_pg_connection(conn, failed: bool = False) -> None:
    pool = getattr(conn, "_ecmt_pool", None)
    if pool is not None:
        try:
            if failed:
                conn.rollback()
        except Exception:
            pass
        pool.putconn(conn, close=failed or bool(getattr(conn, "closed", 0)))
    else:
        conn.close()


def _get_sqlite_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    resolved_path = _resolve_db_path(db_path)
    os.makedirs(os.path.dirname(resolved_path), exist_ok=True)
    conn = sqlite3.connect(resolved_path)
    conn.row_factory = sqlite3.Row
    return conn


_EXP_INIT_CACHE: set = set()


def init_db(db_path: Optional[str] = None):
    """Initialize database schema (SQLite or PostgreSQL) if missing."""
    use_pg = _should_use_postgres(db_path)
    cache_key = ("pg:" + (os.environ.get("DATABASE_URL") or "")) if use_pg else ("sqlite:" + str(_resolve_db_path(db_path)))
    if cache_key in _EXP_INIT_CACHE:
        return
    if use_pg:
        db_url = os.environ.get("DATABASE_URL", "")
        try:
            conn = _get_pg_connection(db_url)
            cursor = conn.cursor()
            cursor.execute("""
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
            """)
            conn.commit()
            _release_pg_connection(conn)
            _EXP_INIT_CACHE.add(cache_key)
            return
        except Exception as pg_exc:
            logger.warning("PostgreSQL init_db unavailable (%s); falling back to SQLite.", pg_exc)

    conn = _get_sqlite_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS lab_experiments (
        experiment_id TEXT PRIMARY KEY,
        sample_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        operator TEXT,
        batch_id TEXT,
        status TEXT NOT NULL,
        generated_formula TEXT NOT NULL,
        json_data TEXT NOT NULL
    );
    """)
    conn.commit()
    conn.close()
    _EXP_INIT_CACHE.add(cache_key)


def save_experiment(exp: LabExperiment, db_path: Optional[str] = None) -> str:
    """Save or update a LabExperiment record in current database backend."""
    init_db(db_path)
    exp.updated_at = datetime.now().isoformat()
    json_str = json.dumps(exp.to_dict(), indent=2)
    status_str = exp.status.value if isinstance(exp.status, ExperimentStatus) else str(exp.status)

    if _should_use_postgres(db_path):
        db_url = os.environ.get("DATABASE_URL", "")
        try:
            conn = _get_pg_connection(db_url)
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO lab_experiments (
                experiment_id, sample_id, created_at, updated_at, operator, batch_id, status, generated_formula, json_data
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (experiment_id) DO UPDATE SET
                sample_id = EXCLUDED.sample_id,
                updated_at = EXCLUDED.updated_at,
                operator = EXCLUDED.operator,
                batch_id = EXCLUDED.batch_id,
                status = EXCLUDED.status,
                generated_formula = EXCLUDED.generated_formula,
                json_data = EXCLUDED.json_data;
            """, (
                exp.experiment_id, exp.sample_id, exp.created_at, exp.updated_at,
                exp.operator, exp.batch_id, status_str, exp.generated_formula, json_str
            ))
            conn.commit()
            _release_pg_connection(conn)
            return exp.experiment_id
        except Exception as pg_exc:
            logger.warning("PostgreSQL save_experiment unavailable (%s); falling back to SQLite.", pg_exc)

    conn = _get_sqlite_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("""
    INSERT OR REPLACE INTO lab_experiments (
        experiment_id, sample_id, created_at, updated_at, operator, batch_id, status, generated_formula, json_data
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
    """, (
        exp.experiment_id, exp.sample_id, exp.created_at, exp.updated_at,
        exp.operator, exp.batch_id, status_str, exp.generated_formula, json_str
    ))
    conn.commit()
    conn.close()

    return exp.experiment_id


def load_experiment(experiment_id: str, db_path: Optional[str] = None) -> Optional[LabExperiment]:
    """Load a single LabExperiment by ID."""
    init_db(db_path)
    if _should_use_postgres(db_path):
        db_url = os.environ.get("DATABASE_URL", "")
        try:
            conn = _get_pg_connection(db_url)
            cursor = conn.cursor()
            cursor.execute("SELECT json_data FROM lab_experiments WHERE experiment_id = %s;", (experiment_id,))
            row = cursor.fetchone()
            _release_pg_connection(conn)
            if row:
                data_dict = json.loads(row[0])
                return LabExperiment.from_dict(data_dict)
            return None
        except Exception as pg_exc:
            logger.warning("PostgreSQL load_experiment unavailable (%s); falling back to SQLite.", pg_exc)

    conn = _get_sqlite_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT json_data FROM lab_experiments WHERE experiment_id = ?;", (experiment_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    json_data = row["json_data"]

    data_dict = json.loads(json_data)
    return LabExperiment.from_dict(data_dict)


def list_experiments(db_path: Optional[str] = None) -> List[LabExperiment]:
    """Return all stored LabExperiment records sorted by updated_at descending."""
    init_db(db_path)
    if _should_use_postgres(db_path):
        db_url = os.environ.get("DATABASE_URL", "")
        try:
            conn = _get_pg_connection(db_url)
            cursor = conn.cursor()
            cursor.execute("SELECT json_data FROM lab_experiments ORDER BY updated_at DESC;")
            rows = cursor.fetchall()
            _release_pg_connection(conn)
            experiments = []
            for r in rows:
                data_dict = json.loads(r[0])
                experiments.append(LabExperiment.from_dict(data_dict))
            return experiments
        except Exception as pg_exc:
            logger.warning("PostgreSQL list_experiments unavailable (%s); falling back to SQLite.", pg_exc)

    conn = _get_sqlite_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT json_data FROM lab_experiments ORDER BY updated_at DESC;")
    rows = cursor.fetchall()
    conn.close()
    experiments = []
    for r in rows:
        data_dict = json.loads(r["json_data"])
        experiments.append(LabExperiment.from_dict(data_dict))
    return experiments


def update_experiment(exp: LabExperiment, db_path: Optional[str] = None) -> str:
    """Update an existing LabExperiment record."""
    return save_experiment(exp, db_path)


def delete_experiment(experiment_id: str, db_path: Optional[str] = None) -> bool:
    """Delete a LabExperiment record by ID."""
    init_db(db_path)
    if _should_use_postgres(db_path):
        db_url = os.environ.get("DATABASE_URL", "")
        try:
            conn = _get_pg_connection(db_url)
            cursor = conn.cursor()
            cursor.execute("DELETE FROM lab_experiments WHERE experiment_id = %s;", (experiment_id,))
            deleted = cursor.rowcount > 0
            conn.commit()
            _release_pg_connection(conn)
            return deleted
        except Exception as pg_exc:
            logger.warning("PostgreSQL delete_experiment unavailable (%s); falling back to SQLite.", pg_exc)

    conn = _get_sqlite_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM lab_experiments WHERE experiment_id = ?;", (experiment_id,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def export_experiments_to_csv(filepath: str, db_path: Optional[str] = None) -> str:
    """Export all stored experiments to a CSV file."""
    experiments = list_experiments(db_path)
    records = [exp.to_flat_dict() for exp in experiments]
    df = pd.DataFrame(records)
    dir_name = os.path.dirname(filepath)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)
    df.to_csv(filepath, index=False)
    return filepath


def export_experiments_to_json(filepath: str, db_path: Optional[str] = None) -> str:
    """Export all stored experiments to a JSON file."""
    experiments = list_experiments(db_path)
    records = [exp.to_dict() for exp in experiments]
    dir_name = os.path.dirname(filepath)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    return filepath

