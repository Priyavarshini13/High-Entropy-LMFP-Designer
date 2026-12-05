"""
Tests for `scripts/migration_supabase_ecmt_ai.sql` compatibility and audit validator.
"""

from pathlib import Path

from scripts.validate_supabase_migration_sql import (
    DEFAULT_SQL_PATH,
    run_static_sql_audit,
    simulate_fresh_and_existing_sqlite_scenarios,
)


def test_sql_migration_static_audit_passes():
    report = run_static_sql_audit(DEFAULT_SQL_PATH)
    assert report["passed"] is True, f"SQL static audit failures: {report['errors']}"
    assert all(report["checks"].values())


def test_sql_migration_local_fresh_and_existing_simulations():
    sim = simulate_fresh_and_existing_sqlite_scenarios()
    assert sim["fresh_and_existing_guarded_update"] == "PASSED"
    assert sim["multi_active_detection"] == "PASSED"


def test_static_audit_detects_broad_rls_and_missing_prechecks(tmp_path):
    bad_sql = tmp_path / "bad.sql"
    bad_sql.write_text(
        """
        BEGIN;
        CREATE TABLE IF NOT EXISTS public.ml_training_records (id TEXT PRIMARY KEY);
        CREATE POLICY "Bad" ON public.ml_training_records FOR ALL TO authenticated USING (true);
        COMMIT;
        """,
        encoding="utf-8",
    )
    report = run_static_sql_audit(bad_sql)
    assert report["passed"] is False
    assert any("Broad authenticated RLS policy" in err for err in report["errors"])
    assert any("Missing idempotent ALTER TABLE ADD CONSTRAINT" in err for err in report["errors"])
