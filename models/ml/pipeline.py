"""
Operational Daily Continuous Learning & Knowledge Pipeline for HE-LMFP Designer.

Orchestrates:
1. Collect new records (verified experiments, approved literature reviews, verified chat insights)
2. Process & validate evidence (characterization extraction + ML training record sync)
3. Update searchable Copilot knowledge index immediately
4. Check continuous-learning eligibility threshold
5. Train & evaluate candidate models when threshold is reached
6. Safely activate approved / gate-passing candidates while preserving rollback
7. Record execution history, counts, and errors durably in PostgreSQL / SQLite
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from models.ml.continuous_learning import (
    CSV_DATASET_PATH,
    _evaluate_threshold_status,
    _execute_retraining_run,
    sync_verified_experiment_to_training,
)
from models.ml.predictor import invalidate_model_cache
from models.ml.registry import (
    ARTIFACTS_DIR,
    VERSIONS_DIR,
    approve_and_promote_version,
)
from models.ml.storage import (
    _db_cursor,
    _q,
    create_retraining_run,
    get_active_retraining_run,
    get_model_version,
    get_retraining_config,
    init_ml_db,
    list_training_records,
    utc_now_iso,
)

_PIPELINE_THREAD_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_PIPELINE_INIT_CACHE: set[str] = set()


def init_pipeline_db(db_path: Optional[str] = None) -> None:
    init_ml_db(db_path)
    pg_url = os.environ.get("DATABASE_URL", "").strip()
    cache_key = ("pg:" + pg_url) if (pg_url and not db_path) else ("sqlite:" + str(db_path or "default"))
    if cache_key in _PIPELINE_INIT_CACHE:
        return
    with _db_cursor(db_path) as (cur, dialect):
        bool_type = "BOOLEAN" if dialect == "pg" else "INTEGER"
        bool_false = "FALSE" if dialect == "pg" else "0"
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS pipeline_execution_history (
                pipeline_run_id VARCHAR(128) PRIMARY KEY,
                trigger_mode VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'skipped_locked')),
                started_at TEXT NOT NULL,
                completed_at TEXT,
                collected_count INTEGER NOT NULL DEFAULT 0,
                validated_count INTEGER NOT NULL DEFAULT 0,
                indexed_docs_count INTEGER NOT NULL DEFAULT 0,
                eligible_records_count INTEGER NOT NULL DEFAULT 0,
                eligible_groups_count INTEGER NOT NULL DEFAULT 0,
                training_triggered {bool_type} NOT NULL DEFAULT {bool_false},
                candidate_version_id VARCHAR(128),
                evaluation_decision VARCHAR(64),
                activated_version_id VARCHAR(128),
                step_results_json TEXT NOT NULL DEFAULT '{{}}',
                error_message TEXT
            )
            """
        )
    _PIPELINE_INIT_CACHE.add(cache_key)


def _row_to_pipeline_run(row: Any) -> Dict[str, Any]:
    r = tuple(row)
    steps = {}
    try:
        steps = json.loads(r[14] or "{}")
    except Exception:
        steps = {}
    return {
        "pipeline_run_id": r[0],
        "trigger_mode": r[1],
        "status": r[2],
        "started_at": r[3],
        "completed_at": r[4],
        "collected_count": int(r[5] or 0),
        "validated_count": int(r[6] or 0),
        "indexed_docs_count": int(r[7] or 0),
        "eligible_records_count": int(r[8] or 0),
        "eligible_groups_count": int(r[9] or 0),
        "training_triggered": bool(r[10]),
        "candidate_version_id": r[11],
        "evaluation_decision": r[12],
        "activated_version_id": r[13],
        "step_results": steps,
        "error_message": r[15],
    }


_PIPELINE_SELECT = (
    "SELECT pipeline_run_id, trigger_mode, status, started_at, completed_at, "
    "collected_count, validated_count, indexed_docs_count, eligible_records_count, "
    "eligible_groups_count, training_triggered, candidate_version_id, evaluation_decision, "
    "activated_version_id, step_results_json, error_message FROM pipeline_execution_history"
)


def list_pipeline_runs(limit: int = 25, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    init_pipeline_db(db_path)
    with _db_cursor(db_path) as (cur, dialect):
        cur.execute(_q(f"{_PIPELINE_SELECT} ORDER BY started_at DESC LIMIT %s", dialect), (limit,))
        return [_row_to_pipeline_run(r) for r in cur.fetchall()]


def get_pipeline_status(db_path: Optional[str] = None) -> Dict[str, Any]:
    runs = list_pipeline_runs(limit=10, db_path=db_path)
    last_completed = next((r for r in runs if r["status"] == "completed"), None)
    running = next((r for r in runs if r["status"] == "running"), None)
    interval_hours = int(os.environ.get("PIPELINE_INTERVAL_HOURS", "24"))
    return {
        "scheduler_active": _SCHEDULER_STARTED,
        "interval_hours": interval_hours,
        "is_running": running is not None,
        "active_run": running,
        "last_completed_run": last_completed,
        "recent_runs": runs,
    }


def run_daily_pipeline(
    trigger_mode: str = "manual",
    auto_activate_if_eligible: Optional[bool] = None,
    ml_db_path: Optional[str] = None,
    exp_db_path: Optional[str] = None,
    csv_path: Path = CSV_DATASET_PATH,
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
    upload_to_cloud: Optional[bool] = None,
    reload_index: bool = True,
) -> Dict[str, Any]:
    """
    Execute all stages of the Continuous Learning & Knowledge Pipeline cleanly,
    recording every step and error into `pipeline_execution_history`.
    """
    init_pipeline_db(ml_db_path)
    run_id = f"PIPE-{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    started_at = utc_now_iso()

    with _PIPELINE_THREAD_LOCK:
        # Check for already-running instance and stale lock recovery (> 2 hours)
        with _db_cursor(ml_db_path) as (cur, dialect):
            cur.execute(_q(f"{_PIPELINE_SELECT} WHERE status = 'running' ORDER BY started_at DESC LIMIT 1", dialect))
            active_row = cur.fetchone()
            if active_row:
                active = _row_to_pipeline_run(active_row)
                try:
                    dt = datetime.fromisoformat(active["started_at"].replace("Z", "+00:00"))
                    stale = (datetime.now(timezone.utc) - dt) > timedelta(hours=2)
                except Exception:
                    stale = False
                if not stale:
                    return {
                        "pipeline_run_id": active["pipeline_run_id"],
                        "status": "skipped_locked",
                        "message": "Another pipeline execution is currently running.",
                    }
                cur.execute(
                    _q(
                        "UPDATE pipeline_execution_history SET status = 'failed', completed_at = %s, error_message = %s WHERE pipeline_run_id = %s",
                        dialect,
                    ),
                    (utc_now_iso(), "Recovered stale running lock (>2h).", active["pipeline_run_id"]),
                )

            cur.execute(
                _q(
                    """
                    INSERT INTO pipeline_execution_history (
                        pipeline_run_id, trigger_mode, status, started_at, step_results_json
                    ) VALUES (%s, %s, 'running', %s, '{}')
                    """,
                    dialect,
                ),
                (run_id, trigger_mode, started_at),
            )

    step_results: Dict[str, Any] = {"errors": []}
    collected_count = 0
    validated_count = 0
    indexed_docs_count = 0
    eligible_records_count = 0
    eligible_groups_count = 0
    training_triggered = False
    candidate_version_id: Optional[str] = None
    evaluation_decision: Optional[str] = None
    activated_version_id: Optional[str] = None
    final_status = "completed"
    err_msg: Optional[str] = None

    try:
        # Step 1 & 2: Collect verified lab experiments + backfill characterization artifacts
        from experiments.characterization_store import backfill_experiment_attachments_to_artifacts
        from experiments.storage import list_experiments

        try:
            backfill_res = backfill_experiment_attachments_to_artifacts(db_path=exp_db_path)
            step_results["characterization_backfill"] = backfill_res
        except Exception as exc:
            step_results["errors"].append(f"characterization_backfill: {exc}")

        experiments = list_experiments(db_path=exp_db_path)
        existing_sources = {
            r.get("source_ref_id")
            for r in list_training_records(eligible_only=False, limit=10000, db_path=ml_db_path)
            if r.get("source_ref_id")
        }

        newly_synced = 0
        sync_skipped_errors: List[Dict[str, str]] = []
        for exp in experiments:
            status_val = exp.status.value if hasattr(exp.status, "value") else str(exp.status)
            if status_val in ("ELECTROCHEMICAL_TESTED", "EXPERIMENTALLY_VALIDATED") and exp.verified_for_ml:
                collected_count += 1
                if exp.experiment_id not in existing_sources:
                    try:
                        sync_res = sync_verified_experiment_to_training(
                            experiment_id=exp.experiment_id,
                            verified_by="daily_pipeline",
                            exp_db_path=exp_db_path,
                            ml_db_path=ml_db_path,
                            auto_trigger=False,
                        )
                        if sync_res.get("inserted"):
                            newly_synced += 1
                        validated_count += 1
                    except Exception as sync_exc:
                        sync_skipped_errors.append({"experiment_id": exp.experiment_id, "error": str(sync_exc)})
                else:
                    validated_count += 1

        step_results["collection"] = {
            "total_experiments_scanned": len(experiments),
            "verified_experiments_found": collected_count,
            "newly_synced_to_training": newly_synced,
            "sync_validation_failures": sync_skipped_errors,
        }
        if sync_skipped_errors:
            step_results["errors"].extend(
                f"sync({item['experiment_id']}): {item['error']}" for item in sync_skipped_errors
            )

        # Step 3: Refresh searchable Copilot knowledge index immediately
        if reload_index:
            try:
                from copilot.engine import reload_copilot_index

                copilot_inst = reload_copilot_index()
                passages = copilot_inst.retriever.index.passages
                indexed_docs_count = len(passages)
                step_results["knowledge_index"] = {
                    "total_passages": indexed_docs_count,
                    "lab_experiments": sum(1 for p in passages if p.source_type == "lab_experiment"),
                    "characterization_artifacts": sum(1 for p in passages if p.source_type == "characterization_artifact"),
                    "verified_chat_insights": sum(1 for p in passages if p.source_type == "copilot_insight"),
                    "approved_reviews": sum(1 for p in passages if p.provenance_type == "APPROVED_REVIEW_QUEUE"),
                }
            except Exception as idx_exc:
                step_results["errors"].append(f"knowledge_index: {idx_exc}")

        # Step 4: Check continuous-learning training eligibility threshold
        cfg = get_retraining_config(db_path=ml_db_path)
        thresh = _evaluate_threshold_status(db_path=ml_db_path)
        eligible_records_count = int(thresh.get("new_eligible_records", thresh.get("unused_eligible_records", 0)))
        eligible_groups_count = int(thresh.get("new_independent_groups", thresh.get("unused_eligible_groups", 0)))
        step_results["eligibility"] = thresh

        # Step 5 & 6: Train & evaluate candidate when threshold reached and enabled
        should_train = bool(thresh.get("threshold_reached")) and bool(cfg.get("auto_trigger_enabled", True))
        if should_train and get_active_retraining_run(db_path=ml_db_path) is None:
            training_triggered = True
            retrain_run_id = f"RETR-{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            create_retraining_run(
                {
                    "run_id": retrain_run_id,
                    "trigger_type": "scheduled_daily",
                    "status": "queued",
                    "eligible_records_count": eligible_records_count,
                    "eligible_groups_count": eligible_groups_count,
                    "threshold_records": thresh["min_new_records"],
                    "threshold_groups": thresh["min_new_groups"],
                    "dataset_fingerprint": thresh["dataset_fingerprint"],
                    "started_at": utc_now_iso(),
                },
                db_path=ml_db_path,
            )
            run_res = _execute_retraining_run(
                run_id=retrain_run_id,
                db_path=ml_db_path,
                csv_path=csv_path,
                versions_dir=versions_dir,
                artifacts_dir=artifacts_dir,
                upload_to_cloud=upload_to_cloud,
            )
            candidate_version_id = run_res.get("candidate_version_id")
            if candidate_version_id:
                cand = get_model_version(candidate_version_id, db_path=ml_db_path)
                if cand:
                    evaluation_decision = (cand.get("advantage_summary") or {}).get("decision") or cand.get("status")
                    step_results["candidate_evaluation"] = {
                        "version_id": candidate_version_id,
                        "status": cand.get("status"),
                        "storage_verified": cand.get("storage_verified"),
                        "decision": evaluation_decision,
                    }

                    # Step 7: Safely activate ONLY if gate passed, storage verified, AND policy allows auto-promotion
                    allow_auto = (
                        auto_activate_if_eligible
                        if auto_activate_if_eligible is not None
                        else (not bool(cfg.get("require_manual_approval", True)))
                    )
                    if (
                        allow_auto
                        and cand.get("status") == "pending_approval"
                        and cand.get("storage_verified") is True
                    ):
                        promoted = approve_and_promote_version(
                            version_id=candidate_version_id,
                            approved_by="daily_pipeline_auto_gate",
                            db_path=ml_db_path,
                            versions_dir=versions_dir,
                            artifacts_dir=artifacts_dir,
                        )
                        invalidate_model_cache()
                        activated_version_id = promoted.get("version_id")
                        evaluation_decision = "PROMOTED"
        else:
            evaluation_decision = (
                "ELIGIBILITY_BELOW_THRESHOLD"
                if not thresh.get("threshold_reached")
                else ("AUTO_TRIGGER_DISABLED" if not cfg.get("auto_trigger_enabled", True) else "RETRAIN_ALREADY_ACTIVE")
            )
    except Exception as exc:
        final_status = "failed"
        err_msg = str(exc)
        step_results["errors"].append(err_msg)

    completed_at = utc_now_iso()
    with _db_cursor(ml_db_path) as (cur, dialect):
        cur.execute(
            _q(
                """
                UPDATE pipeline_execution_history
                SET status = %s,
                    completed_at = %s,
                    collected_count = %s,
                    validated_count = %s,
                    indexed_docs_count = %s,
                    eligible_records_count = %s,
                    eligible_groups_count = %s,
                    training_triggered = %s,
                    candidate_version_id = %s,
                    evaluation_decision = %s,
                    activated_version_id = %s,
                    step_results_json = %s,
                    error_message = %s
                WHERE pipeline_run_id = %s
                """,
                dialect,
            ),
            (
                final_status,
                completed_at,
                collected_count,
                validated_count,
                indexed_docs_count,
                eligible_records_count,
                eligible_groups_count,
                bool(training_triggered) if dialect == "pg" else int(bool(training_triggered)),
                candidate_version_id,
                evaluation_decision,
                activated_version_id,
                json.dumps(step_results, ensure_ascii=False),
                err_msg or ("; ".join(step_results["errors"]) if step_results["errors"] else None),
                run_id,
            ),
        )

    runs = list_pipeline_runs(limit=5, db_path=ml_db_path)
    for r in runs:
        if r["pipeline_run_id"] == run_id:
            return r
    return {"pipeline_run_id": run_id, "status": final_status, "step_results": step_results}


def start_daily_pipeline_scheduler() -> bool:
    """Start daemon background scheduler if enabled outside unit test runs."""
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    enabled = str(os.environ.get("ENABLE_DAILY_PIPELINE", "true")).strip().lower() in ("1", "true", "yes")
    if not enabled:
        return False

    poll_seconds = max(300, int(os.environ.get("PIPELINE_POLL_SECONDS", "1800")))
    interval_hours = max(1, int(os.environ.get("PIPELINE_INTERVAL_HOURS", "24")))

    def _loop():
        import time

        # Delay briefly after startup so web server binds port immediately
        time.sleep(20)
        while True:
            try:
                runs = list_pipeline_runs(limit=10)
                last_sched = next((r for r in runs if r["trigger_mode"] == "scheduled_daily" and r["status"] in ("completed", "running")), None)
                due = True
                if last_sched:
                    try:
                        last_dt = datetime.fromisoformat(last_sched["started_at"].replace("Z", "+00:00"))
                        due = (datetime.now(timezone.utc) - last_dt) >= timedelta(hours=interval_hours)
                    except Exception:
                        due = True
                if due:
                    run_daily_pipeline(trigger_mode="scheduled_daily")
            except Exception as exc:
                print(f"[Daily Pipeline Scheduler] Error: {exc}")
            time.sleep(poll_seconds)

    t = threading.Thread(target=_loop, name="ecmt-daily-pipeline", daemon=True)
    t.start()
    _SCHEDULER_STARTED = True
    return True
