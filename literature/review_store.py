"""
Persistent storage for reviewed PDF literature extractions.
Supports dual-backend persistence:
- CLOUD MODE (Production): PostgreSQL / Supabase via DATABASE_URL environment variable.
- LOCAL MODE (Development): SQLite local file database ('data/literature_review.db').
"""

import os
import json
import sqlite3
from pathlib import Path
from typing import Optional, Dict, Any, List

DB_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "literature_review.db"
)


def _get_pg_connection():
    """Get PostgreSQL connection if DATABASE_URL is configured."""
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        return None
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
        if "sslmode" not in db_url:
            db_url += ("&" if "?" in db_url else "?") + "sslmode=require"
        return psycopg2.connect(db_url, cursor_factory=RealDictCursor, connect_timeout=5)
    except Exception as exc:
        print(f"[ReviewStore Warning] Failed to connect to PostgreSQL ({exc}), falling back to SQLite.")
        return None


def init_review_db():
    """Create the review database and table if they do not exist."""
    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS extraction_reviews (
                        id SERIAL PRIMARY KEY,
                        source_pdf TEXT NOT NULL,
                        page_number INTEGER,
                        reference TEXT,
                        composition TEXT,
                        extracted_data TEXT NOT NULL,
                        evidence_quote TEXT,
                        status VARCHAR(50) NOT NULL DEFAULT 'pending'
                            CHECK(status IN ('pending', 'approved', 'rejected')),
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        reviewed_at TIMESTAMPTZ
                    );
                    CREATE INDEX IF NOT EXISTS idx_extraction_reviews_status ON extraction_reviews(status);
                    CREATE INDEX IF NOT EXISTS idx_extraction_reviews_source_pdf ON extraction_reviews(source_pdf);
                    """
                )
            pg_conn.commit()
        finally:
            pg_conn.close()
        return

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS extraction_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_pdf TEXT NOT NULL,
                page_number INTEGER,
                reference TEXT,
                composition TEXT,
                extracted_data TEXT NOT NULL,
                evidence_quote TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'approved', 'rejected')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
            )
            """
        )


def save_extraction(
    source_pdf: str,
    record: dict,
    status: str = "pending",
) -> int:
    """Save one extracted record and return its database ID."""
    if status not in {"pending", "approved", "rejected"}:
        raise ValueError("Invalid review status.")

    init_review_db()
    data_json = json.dumps(record, ensure_ascii=False)

    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO extraction_reviews (
                        source_pdf, page_number, reference, composition,
                        extracted_data, evidence_quote, status, reviewed_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s,
                            CASE WHEN %s = 'pending' THEN NULL ELSE CURRENT_TIMESTAMP END)
                    RETURNING id;
                    """,
                    (
                        source_pdf,
                        record.get("page"),
                        record.get("reference"),
                        record.get("composition"),
                        data_json,
                        record.get("evidence_quote"),
                        status,
                        status,
                    ),
                )
                row = cur.fetchone()
                pg_conn.commit()
                return row["id"] if row else 0
        finally:
            pg_conn.close()

    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            """
            INSERT INTO extraction_reviews (
                source_pdf, page_number, reference, composition,
                extracted_data, evidence_quote, status, reviewed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 
                    CASE WHEN ? = 'pending'
                         THEN NULL ELSE CURRENT_TIMESTAMP END)
            """,
            (
                source_pdf,
                record.get("page"),
                record.get("reference"),
                record.get("composition"),
                data_json,
                record.get("evidence_quote"),
                status,
                status,
            ),
        )
        return cursor.lastrowid


def update_review(review_id: int, record: dict, status: str):
    """Update an extracted record and its review decision, safely preserving fields."""
    if status not in {"pending", "approved", "rejected"}:
        raise ValueError("Invalid review status.")

    init_review_db()

    existing = get_review(review_id)
    if not existing:
        raise ValueError(f"Review ID {review_id} does not exist.")

    page_val = record.get("page") if record.get("page") is not None else existing.get("page_number")
    ref_val = record.get("reference") if record.get("reference") is not None else existing.get("reference")
    comp_val = record.get("composition") if record.get("composition") is not None else existing.get("composition")
    quote_val = record.get("evidence_quote") if record.get("evidence_quote") is not None else existing.get("evidence_quote")

    merged_data = existing.get("extracted_data") or {}
    if isinstance(merged_data, str):
        try:
            merged_data = json.loads(merged_data)
        except Exception:
            merged_data = {}
    merged_data.update(record)
    data_json = json.dumps(merged_data, ensure_ascii=False)

    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE extraction_reviews
                    SET page_number = %s,
                        reference = %s,
                        composition = %s,
                        extracted_data = %s,
                        evidence_quote = %s,
                        status = %s,
                        reviewed_at = CASE
                            WHEN %s = 'pending' THEN NULL
                            ELSE CURRENT_TIMESTAMP
                        END
                    WHERE id = %s
                    """,
                    (
                        page_val,
                        ref_val,
                        comp_val,
                        data_json,
                        quote_val,
                        status,
                        status,
                        review_id,
                    ),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Review ID {review_id} does not exist.")
                pg_conn.commit()
                return
        finally:
            pg_conn.close()

    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            """
            UPDATE extraction_reviews
            SET page_number = ?,
                reference = ?,
                composition = ?,
                extracted_data = ?,
                evidence_quote = ?,
                status = ?,
                reviewed_at = CASE
                    WHEN ? = 'pending' THEN NULL
                    ELSE CURRENT_TIMESTAMP
                END
            WHERE id = ?
            """,
            (
                page_val,
                ref_val,
                comp_val,
                data_json,
                quote_val,
                status,
                status,
                review_id,
            ),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"Review ID {review_id} does not exist.")


def list_reviews(status: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return saved review records, optionally filtered by status."""
    init_review_db()

    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                if status is None:
                    cur.execute("SELECT * FROM extraction_reviews ORDER BY id DESC")
                else:
                    if status not in {"pending", "approved", "rejected"}:
                        raise ValueError("Invalid review status.")
                    cur.execute(
                        "SELECT * FROM extraction_reviews WHERE status = %s ORDER BY id DESC",
                        (status,),
                    )
                rows = cur.fetchall()
                results = []
                for row in rows:
                    item = dict(row)
                    if isinstance(item["extracted_data"], str):
                        try:
                            item["extracted_data"] = json.loads(item["extracted_data"])
                        except Exception:
                            item["extracted_data"] = {}
                    if item.get("created_at") and not isinstance(item["created_at"], str):
                        item["created_at"] = str(item["created_at"])
                    if item.get("reviewed_at") and not isinstance(item["reviewed_at"], str):
                        item["reviewed_at"] = str(item["reviewed_at"])
                    results.append(item)
                return results
        finally:
            pg_conn.close()

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        if status is None:
            rows = conn.execute(
                "SELECT * FROM extraction_reviews ORDER BY id DESC"
            ).fetchall()
        else:
            if status not in {"pending", "approved", "rejected"}:
                raise ValueError("Invalid review status.")
            rows = conn.execute(
                """
                SELECT * FROM extraction_reviews
                WHERE status = ?
                ORDER BY id DESC
                """,
                (status,),
            ).fetchall()

    results = []
    for row in rows:
        item = dict(row)
        if isinstance(item["extracted_data"], str):
            try:
                item["extracted_data"] = json.loads(item["extracted_data"])
            except Exception:
                item["extracted_data"] = {}
        results.append(item)
    return results


def get_review(review_id: int) -> Optional[Dict[str, Any]]:
    """Return a single review record by ID or None if not found."""
    init_review_db()

    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                cur.execute("SELECT * FROM extraction_reviews WHERE id = %s", (review_id,))
                row = cur.fetchone()
                if row is None:
                    return None
                item = dict(row)
                if isinstance(item["extracted_data"], str):
                    try:
                        item["extracted_data"] = json.loads(item["extracted_data"])
                    except Exception:
                        item["extracted_data"] = {}
                if item.get("created_at") and not isinstance(item["created_at"], str):
                    item["created_at"] = str(item["created_at"])
                if item.get("reviewed_at") and not isinstance(item["reviewed_at"], str):
                    item["reviewed_at"] = str(item["reviewed_at"])
                return item
        finally:
            pg_conn.close()

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM extraction_reviews WHERE id = ?",
            (review_id,),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        if isinstance(item["extracted_data"], str):
            try:
                item["extracted_data"] = json.loads(item["extracted_data"])
            except Exception:
                item["extracted_data"] = {}
        return item


def find_matching_review(
    source_pdf: str,
    page_number: Optional[int] = None,
    composition: Optional[str] = None,
    reference: Optional[str] = None,
) -> Optional[int]:
    """Find the most recent review ID matching the source PDF and record identity."""
    init_review_db()

    pg_conn = _get_pg_connection()
    if pg_conn:
        try:
            with pg_conn.cursor() as cur:
                query = "SELECT id FROM extraction_reviews WHERE source_pdf = %s"
                params: List[Any] = [source_pdf]
                if page_number is not None:
                    query += " AND page_number = %s"
                    params.append(page_number)
                if composition is not None:
                    query += " AND composition = %s"
                    params.append(composition)
                if reference is not None:
                    query += " AND reference = %s"
                    params.append(reference)
                query += " ORDER BY id DESC LIMIT 1"
                cur.execute(query, params)
                row = cur.fetchone()
                return row["id"] if row else None
        finally:
            pg_conn.close()

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        query = "SELECT id FROM extraction_reviews WHERE source_pdf = ?"
        params = [source_pdf]
        if page_number is not None:
            query += " AND page_number = ?"
            params.append(page_number)
        if composition is not None:
            query += " AND composition = ?"
            params.append(composition)
        if reference is not None:
            query += " AND reference = ?"
            params.append(reference)
        query += " ORDER BY id DESC LIMIT 1"
        row = conn.execute(query, params).fetchone()
        return row["id"] if row else None

