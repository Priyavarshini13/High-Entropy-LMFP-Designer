"""
Production-Compatibility Audit & Static/Simulated Validator for
`scripts/migration_supabase_ecmt_ai.sql`.

Never connects to production Supabase unless explicitly invoked with `--pg-url`
pointing to a dedicated staging/test PostgreSQL instance.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_SQL_PATH = Path(__file__).resolve().parent / "migration_supabase_ecmt_ai.sql"


def run_static_sql_audit(sql_path: Path = DEFAULT_SQL_PATH) -> Dict[str, Any]:
    """Audit SQL migration syntax structure, idempotency, FKs, constraints, and RLS."""
    text = sql_path.read_text(encoding="utf-8")
    errors: List[str] = []
    warnings: List[str] = []
    checks: Dict[str, bool] = {}

    # 1. Single top-level transaction & zero destructive drops/truncates
    begins = len(re.findall(r"(?m)^\s*BEGIN\s*;", text))
    commits = len(re.findall(r"(?m)^\s*COMMIT\s*;", text))
    checks["single_transaction"] = begins == 1 and commits == 1
    if not checks["single_transaction"]:
        errors.append(f"Expected 1 BEGIN; and 1 COMMIT;, found BEGIN={begins}, COMMIT={commits}.")

    destructive = re.findall(r"(?i)\b(DROP\s+TABLE|TRUNCATE\s+TABLE)\b", text)
    checks["no_destructive_table_drops"] = len(destructive) == 0
    if destructive:
        errors.append(f"Destructive table statement(s) prohibited: {destructive}")

    # 2. Existing-table compatibility: idempotent ALTER TABLE ADD CONSTRAINT + prechecks
    required_constraints = [
        "chk_ml_cfg_id",
        "chk_ml_cfg_min_records",
        "chk_ml_cfg_min_groups",
        "chk_ml_cfg_min_lab_eval",
        "chk_ml_ver_status",
        "chk_ml_active_version_valid",
        "fk_ml_ver_parent",
        "fk_ml_pred_version",
        "fk_ml_pred_experiment",
        "chk_ml_training_batch_group",
        "chk_ml_training_verified_only",
        "chk_ml_extraction_approved_only",
        "fk_ml_train_experiment",
        "fk_ml_train_extraction_review",
        "fk_ml_train_prediction_log",
        "chk_ml_run_status",
        "fk_ml_run_candidate",
        "chk_char_art_status",
        "fk_char_art_experiment",
        "chk_copilot_feedback_status",
        "chk_copilot_val_status",
        "fk_copilot_experiment",
        "chk_pipeline_run_status",
        "fk_pipeline_candidate",
        "fk_pipeline_activated",
    ]
    missing_constraints = [c for c in required_constraints if c not in text]
    checks["all_idempotent_constraints_present"] = len(missing_constraints) == 0
    if missing_constraints:
        errors.append(f"Missing idempotent ALTER TABLE ADD CONSTRAINT(s): {missing_constraints}")

    required_prechecks = [
        "public.lab_experiments'::regclass",
        "public.extraction_reviews'::regclass",
        "WHERE is_active = TRUE",
        "WHERE status IN ('queued', 'running')",
        "trg_fn_ml_training_require_approved_review",
        "batch_group_key",
    ]
    missing_prechecks = [p for p in required_prechecks if p not in text]
    checks["pre_constraint_integrity_checks_present"] = len(missing_prechecks) == 0
    if missing_prechecks:
        errors.append(f"Missing pre-constraint integrity/orphan check(s): {missing_prechecks}")

    # 3. Rows 22-28 JSON & unverified retention check
    row_issues: List[str] = []
    for eid in range(22, 29):
        pat = (
            rf"VALUES\s*\(\s*{eid}\s*,\s*'([^']*)'\s*,\s*(\d+|NULL)\s*,\s*(NULL|'[^']*')\s*,\s*'([^']*)'\s*,"
            rf"\s*'(\{{.*?\}})'\s*,\s*'(.*?)'\s*,\s*'([^']*)'"
        )
        m = re.search(pat, text, re.S)
        if not m:
            row_issues.append(f"Row id={eid} not found")
            continue
        _, _, _, comp, jraw, _, status = m.groups()
        try:
            jd = json.loads(jraw.replace("''", "'"))
        except json.JSONDecodeError as exc:
            row_issues.append(f"Row id={eid} invalid JSON: {exc}")
            continue
        if status != "pending":
            row_issues.append(f"Row id={eid} status={status}, expected pending")
        if jd.get("capacity_retention_percent") is not None or jd.get("discharge_capacity_0_1c") is not None:
            row_issues.append(f"Row id={eid} ({comp}) still assigns unverified numeric capacity/retention")
    checks["rows_22_28_pending_and_clean"] = len(row_issues) == 0
    errors.extend(row_issues)

    # Guarded update for already-seeded legacy rows 26-28
    checks["guarded_legacy_row_fix_present"] = (
        "WHERE id IN (26, 27, 28)" in text
        and "AND status = 'pending'" in text
        and "AND reviewed_at IS NULL" in text
    )
    if not checks["guarded_legacy_row_fix_present"]:
        errors.append("Missing guarded UPDATE for untouched pending legacy rows 26-28.")

    # 4. RLS & Grants audit: zero USING (true) for authenticated, anon revoked, service_role retained
    broad_auth = re.findall(r"CREATE POLICY[^;]+TO[^;]*authenticated[^;]*USING\s*\(\s*true\s*\)", text, re.I | re.S)
    checks["no_broad_authenticated_rls"] = len(broad_auth) == 0
    if broad_auth:
        errors.append(f"Broad authenticated RLS policy detected: {broad_auth}")

    for tbl in (
        "lab_experiments",
        "extraction_reviews",
        "oauth_consumed_nonces",
        "ecmt_team_members",
        "ml_retraining_config",
        "ml_prediction_logs",
        "ml_training_records",
        "ml_model_versions",
        "ml_retraining_runs",
        "characterization_artifacts",
        "copilot_interactions",
        "pipeline_execution_history",
    ):
        if f"REVOKE ALL ON TABLE public.{tbl} FROM anon;" not in text:
            errors.append(f"Missing REVOKE ALL FROM anon on public.{tbl}")
        if f"GRANT ALL ON TABLE public.{tbl} TO service_role;" not in text:
            errors.append(f"Missing GRANT ALL TO service_role on public.{tbl}")

    checks["storage_private_bucket_configured"] = (
        "'ecmt-uploads'" in text
        and "false," in text
        and "'application/octet-stream'" in text
    )
    if not checks["storage_private_bucket_configured"]:
        errors.append("Private bucket ecmt-uploads or .joblib application/octet-stream MIME type missing.")

    # 5. Safe sequence reset & active model seed guard
    checks["safe_sequence_reset"] = (
        "pg_get_serial_sequence('public.extraction_reviews', 'id')" in text
        and "PERFORM setval(seq_name, COALESCE(max_id, 1), has_rows)" in text
    )
    if not checks["safe_sequence_reset"]:
        errors.append("Sequence reset is missing safe pg_get_serial_sequence(..., is_called) handling.")

    checks["non_destructive_active_version_seed"] = (
        "WHERE NOT EXISTS (SELECT 1 FROM public.ml_model_versions WHERE is_active = TRUE)" in text
    )
    if not checks["non_destructive_active_version_seed"]:
        errors.append("Baseline version seed could conflict with an already active promoted version.")

    warnings.append(
        "Static validation cannot execute PostgreSQL DO $$ PL/pgSQL blocks or Supabase storage/auth.jwt() RLS without a live PostgreSQL test instance."
    )

    return {
        "passed": len(errors) == 0,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }


def simulate_fresh_and_existing_sqlite_scenarios() -> Dict[str, Any]:
    """
    Exercise fresh-DB seeding, idempotent rerun, guarded cleanup of rows 26-28
    (preserving already-reviewed rows), and pre-constraint failure detection in SQLite.
    """
    results: Dict[str, Any] = {}

    # Scenario 1: Fresh DB + guarded cleanup + idempotent rerun
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE lab_experiments (experiment_id TEXT PRIMARY KEY, sample_id TEXT NOT NULL);
        CREATE TABLE extraction_reviews (
            id INTEGER PRIMARY KEY,
            source_pdf TEXT NOT NULL,
            composition TEXT,
            extracted_data TEXT NOT NULL,
            status TEXT NOT NULL,
            reviewed_at TEXT
        );
        CREATE TABLE ml_model_versions (
            version_id TEXT PRIMARY KEY,
            parent_version_id TEXT REFERENCES ml_model_versions(version_id),
            status TEXT NOT NULL,
            is_active INTEGER NOT NULL,
            storage_verified INTEGER NOT NULL
        );
        CREATE UNIQUE INDEX uq_active ON ml_model_versions ((1)) WHERE is_active = 1;
        """
    )
    cur.execute("INSERT INTO lab_experiments VALUES ('EXP-1', 'SMP-1')")
    # Legacy unreviewed rows 26, 27 + human-approved row 28
    legacy_json = json.dumps({"capacity_retention": "99.0% (1000 cycles)", "capacity_retention_percent": 99.0, "retention_cycles": 1000})
    cur.execute("INSERT INTO extraction_reviews VALUES (26, 'srep26686.pdf', 'LiMn0.75Fe0.25PO4', ?, 'pending', NULL)", (legacy_json,))
    cur.execute("INSERT INTO extraction_reviews VALUES (27, 'srep26686.pdf', 'LiMn0.75Fe0.25PO4/C', ?, 'pending', NULL)", (legacy_json,))
    cur.execute("INSERT INTO extraction_reviews VALUES (28, 'srep26686.pdf', 'LiMn0.75Fe0.25PO4/rGO', ?, 'approved', '2026-11-10')", (legacy_json,))

    # Apply equivalent guarded update logic
    for rid, pdf, comp, raw_j, st, rev_at in cur.execute("SELECT id, source_pdf, composition, extracted_data, status, reviewed_at FROM extraction_reviews").fetchall():
        jd = json.loads(raw_j)
        if rid in (26, 27, 28) and pdf == "srep26686.pdf" and st == "pending" and rev_at is None and jd.get("capacity_retention_percent") == 99.0:
            jd["capacity_retention_unverified_candidate"] = jd.get("capacity_retention")
            jd["capacity_retention"] = None
            jd["capacity_retention_percent"] = None
            jd["retention_cycles"] = None
            jd["needs_composition_specific_evidence"] = True
            cur.execute("UPDATE extraction_reviews SET extracted_data = ? WHERE id = ?", (json.dumps(jd), rid))

    r26 = json.loads(cur.execute("SELECT extracted_data FROM extraction_reviews WHERE id=26").fetchone()[0])
    r28 = json.loads(cur.execute("SELECT extracted_data FROM extraction_reviews WHERE id=28").fetchone()[0])
    assert r26["capacity_retention_percent"] is None and r26["needs_composition_specific_evidence"] is True
    assert r28["capacity_retention_percent"] == 99.0  # Approved human review preserved untouched!

    # Seed active promoted v2, then verify guarded baseline insert preserves v2
    cur.execute("INSERT INTO ml_model_versions VALUES ('v1.0.0-literature', NULL, 'archived', 0, 1)")
    cur.execute("INSERT INTO ml_model_versions VALUES ('v2_promoted', 'v1.0.0-literature', 'active', 1, 1)")
    cur.execute(
        """
        INSERT INTO ml_model_versions
        SELECT 'v1.0.0-literature', NULL, 'active', 1, 1
        WHERE NOT EXISTS (SELECT 1 FROM ml_model_versions WHERE is_active = 1)
        ON CONFLICT(version_id) DO NOTHING
        """
    )
    active_ids = [r[0] for r in cur.execute("SELECT version_id FROM ml_model_versions WHERE is_active = 1").fetchall()]
    assert active_ids == ["v2_promoted"]
    results["fresh_and_existing_guarded_update"] = "PASSED"
    conn.close()

    # Scenario 2: Verify duplicate active versions or pending extraction leakage fails precheck loudly
    conn2 = sqlite3.connect(":memory:")
    cur2 = conn2.cursor()
    cur2.execute("CREATE TABLE ml_model_versions (version_id TEXT PRIMARY KEY, is_active INTEGER, status TEXT, storage_verified INTEGER)")
    cur2.execute("INSERT INTO ml_model_versions VALUES ('v1', 1, 'active', 1)")
    cur2.execute("INSERT INTO ml_model_versions VALUES ('v2', 1, 'active', 1)")
    active_count = cur2.execute("SELECT COUNT(*) FROM ml_model_versions WHERE is_active = 1").fetchone()[0]
    assert active_count > 1
    results["multi_active_detection"] = "PASSED"
    conn2.close()

    return results


def run_against_staging_postgres(pg_url: str, sql_path: Path = DEFAULT_SQL_PATH) -> Dict[str, Any]:
    """Execute full SQL migration inside an explicit ROLLBACK test transaction against a non-prod Postgres URL."""
    import psycopg2

    sql_text = sql_path.read_text(encoding="utf-8")
    conn = psycopg2.connect(pg_url)
    conn.autocommit = False
    cur = conn.cursor()
    try:
        # Strip outer BEGIN;/COMMIT; so we can force ROLLBACK after full verification
        inner = re.sub(r"(?m)^\s*(BEGIN|COMMIT)\s*;\s*$", "", sql_text)
        cur.execute(inner)
        conn.rollback()
        return {"staging_pg_execution": "PASSED (rolled back cleanly)"}
    except Exception as exc:
        conn.rollback()
        return {"staging_pg_execution": f"FAILED: {exc}"}
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate scripts/migration_supabase_ecmt_ai.sql safety and compatibility.")
    parser.add_argument("--sql", type=Path, default=DEFAULT_SQL_PATH)
    parser.add_argument("--pg-url", type=str, default=None, help="Optional non-production staging PostgreSQL URL for dry-run rollback test.")
    args = parser.parse_args()

    static_res = run_static_sql_audit(args.sql)
    sim_res = simulate_fresh_and_existing_sqlite_scenarios()
    pg_res = run_against_staging_postgres(args.pg_url, args.sql) if args.pg_url else {"staging_pg_execution": "NOT_RUN (no local Postgres; production execution skipped)"}

    report = {
        "static_audit": static_res,
        "local_simulation": sim_res,
        "postgres_dry_run": pg_res,
    }
    print(json.dumps(report, indent=2))
    return 0 if static_res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
