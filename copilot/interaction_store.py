"""
Dual-Backend Persistence for Copilot Interactions, Prompts, Questions & Researcher Feedback.

Stores conversations with provenance, citations, timestamps, and researcher feedback.
Only explicitly verified/useful insights (`validation_status = 'approved'`) become
searchable in the Research Copilot index.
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

DEFAULT_SQLITE_PATH = Path(__file__).resolve().parent.parent / "data" / "literature_review.db"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_sqlite_path(db_path: Optional[str] = None) -> Path:
    if db_path:
        return Path(db_path)
    override = os.environ.get("COPILOT_INTERACTIONS_DB_PATH", "").strip()
    return Path(override) if override else DEFAULT_SQLITE_PATH


@contextmanager
def _db_cursor(db_path: Optional[str] = None) -> Iterator[Tuple[Any, str]]:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    prod = is_production_runtime()
    sqlite_override = bool(db_path or os.environ.get("COPILOT_INTERACTIONS_DB_PATH", "").strip())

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
                raise MLPersistenceError(f"PostgreSQL copilot interaction store connection failed: {exc}") from exc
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


_COPILOT_INIT_CACHE: set[str] = set()


def init_copilot_db(db_path: Optional[str] = None) -> None:
    pg_url = os.environ.get("DATABASE_URL", "").strip()
    sqlite_ovr = bool(db_path or os.environ.get("COPILOT_INTERACTIONS_DB_PATH", "").strip())
    cache_key = ("pg:" + pg_url) if (pg_url and (is_production_runtime() or not sqlite_ovr)) else ("sqlite:" + str(_resolve_sqlite_path(db_path)))
    if cache_key in _COPILOT_INIT_CACHE:
        return
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS copilot_interactions (
                interaction_id VARCHAR(128) PRIMARY KEY,
                session_id VARCHAR(128),
                user_email VARCHAR(255),
                current_composition TEXT,
                user_query TEXT NOT NULL,
                assistant_answer TEXT NOT NULL,
                direct_answer TEXT,
                inference_source VARCHAR(128),
                citations_json TEXT NOT NULL DEFAULT '[]',
                attached_doc_name TEXT,
                attached_image_name TEXT,
                attached_experiment_id VARCHAR(255),
                feedback_status VARCHAR(32) NOT NULL DEFAULT 'none'
                    CHECK (feedback_status IN ('none', 'useful', 'not_useful', 'verified_insight')),
                feedback_note TEXT,
                validation_status VARCHAR(32) NOT NULL DEFAULT 'unreviewed'
                    CHECK (validation_status IN ('unreviewed', 'approved', 'rejected')),
                provenance_source VARCHAR(128) NOT NULL DEFAULT 'copilot_chat',
                created_at TEXT NOT NULL,
                reviewed_at TEXT
            )
            """
        )
    _COPILOT_INIT_CACHE.add(cache_key)


def _row_to_interaction(row: Any) -> Dict[str, Any]:
    r = tuple(row)
    citations = []
    try:
        citations = json.loads(r[8] or "[]")
    except Exception:
        citations = []
    return {
        "interaction_id": r[0],
        "session_id": r[1],
        "user_email": r[2],
        "current_composition": r[3],
        "user_query": r[4],
        "assistant_answer": r[5],
        "direct_answer": r[6],
        "inference_source": r[7],
        "citations": citations,
        "attached_doc_name": r[9],
        "attached_image_name": r[10],
        "attached_experiment_id": r[11],
        "feedback_status": r[12] or "none",
        "feedback_note": r[13],
        "validation_status": r[14] or "unreviewed",
        "provenance_source": r[15] or "copilot_chat",
        "created_at": r[16],
        "reviewed_at": r[17],
    }


_SELECT_SQL = (
    "SELECT interaction_id, session_id, user_email, current_composition, user_query, "
    "assistant_answer, direct_answer, inference_source, citations_json, attached_doc_name, "
    "attached_image_name, attached_experiment_id, feedback_status, feedback_note, "
    "validation_status, provenance_source, created_at, reviewed_at FROM copilot_interactions"
)


def save_copilot_interaction(
    user_query: str,
    assistant_answer: str,
    direct_answer: Optional[str] = None,
    session_id: Optional[str] = None,
    user_email: Optional[str] = None,
    current_composition: Optional[str] = None,
    inference_source: Optional[str] = None,
    citations: Optional[List[Dict[str, Any]]] = None,
    attached_doc_name: Optional[str] = None,
    attached_image_name: Optional[str] = None,
    attached_experiment_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> str:
    init_copilot_db(db_path)
    interaction_id = f"CHAT-{uuid.uuid4().hex[:10].upper()}"
    now_iso = _utc_now_iso()
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                INSERT INTO copilot_interactions (
                    interaction_id, session_id, user_email, current_composition, user_query,
                    assistant_answer, direct_answer, inference_source, citations_json,
                    attached_doc_name, attached_image_name, attached_experiment_id,
                    feedback_status, validation_status, provenance_source, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'none', 'unreviewed', 'copilot_chat', %s)
                """,
                dialect,
            ),
            (
                interaction_id,
                session_id,
                user_email,
                current_composition,
                user_query,
                assistant_answer,
                direct_answer,
                inference_source,
                json.dumps(citations or [], ensure_ascii=False),
                attached_doc_name,
                attached_image_name,
                attached_experiment_id,
                now_iso,
            ),
        )
    return interaction_id


def get_copilot_interaction(interaction_id: str, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    init_copilot_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(_q(f"{_SELECT_SQL} WHERE interaction_id = %s", dialect), (interaction_id,))
        row = cur.fetchone()
        return _row_to_interaction(row) if row else None


def record_copilot_feedback(
    interaction_id: str,
    feedback_status: str,
    feedback_note: Optional[str] = None,
    reviewer_is_authorized: bool = False,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if feedback_status not in ("none", "useful", "not_useful", "verified_insight"):
        raise ValueError("Invalid feedback_status.")
    existing = get_copilot_interaction(interaction_id, db_path=db_path)
    if not existing:
        return None

    if feedback_status == "not_useful":
        val_status = "rejected"
        reviewed_at = _utc_now_iso()
    elif feedback_status in ("useful", "verified_insight") and reviewer_is_authorized:
        val_status = "approved"
        reviewed_at = _utc_now_iso()
    else:
        val_status = existing["validation_status"]
        reviewed_at = existing["reviewed_at"]

    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                UPDATE copilot_interactions
                SET feedback_status = %s,
                    feedback_note = COALESCE(%s, feedback_note),
                    validation_status = %s,
                    reviewed_at = %s
                WHERE interaction_id = %s
                """,
                dialect,
            ),
            (feedback_status, feedback_note, val_status, reviewed_at, interaction_id),
        )
    return get_copilot_interaction(interaction_id, db_path=db_path)


def list_copilot_interactions(
    validation_status: Optional[str] = None,
    feedback_status: Optional[str] = None,
    limit: int = 200,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    init_copilot_db(db_path)
    clauses: List[str] = []
    params: List[Any] = []
    if validation_status:
        clauses.append("validation_status = %s")
        params.append(validation_status)
    if feedback_status:
        clauses.append("feedback_status = %s")
        params.append(feedback_status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(_q(f"{_SELECT_SQL} {where} ORDER BY created_at DESC LIMIT %s", dialect), tuple(params))
        return [_row_to_interaction(r) for r in cur.fetchall()]
