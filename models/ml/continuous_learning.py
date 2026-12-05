"""
Hybrid Continuous Learning Engine for HE-LMFP Designer.

Handles:
1. Strict validation, unit checks, measured-vs-predicted enforcement, and SHA-256
   deduplication across manual entries, prediction follow-ups, verified experiments,
   and CSV/Excel (.xlsx/.xls) batch uploads.
2. Configurable threshold-based retraining (default: 20 new eligible verified records
   across >= 5 independent sample/batch groups; triggers candidate training only).
3. Durable background job orchestration with heartbeat, single-active-job locking,
   and startup restart recovery suitable for Render Free Tier.
4. Leakage-free GroupKFold candidate evaluation, storage checksum verification,
   and human-readable advantage/reason synthesis.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from chemistry.charge_balance import calculate_charge_balance
from chemistry.formula import generate_formula
from experiments.models import ExperimentStatus, LabExperiment
from experiments.storage import load_experiment, save_experiment
from models.ml.features import TOP_DOPANT_ELEMENTS, extract_features_from_dict
from models.ml.registry import (
    ARTIFACTS_DIR,
    BASELINE_VERSION_ID,
    VERSIONS_DIR,
    ensure_baseline_version_registered,
    load_active_version_bundle,
    save_candidate_artifacts,
)
from models.ml.storage import (
    ActiveRetrainingConflictError,
    MLPersistenceError,
    create_retraining_run,
    find_training_record_by_fingerprint,
    get_active_model_version,
    get_active_retraining_run,
    get_ml_persistence_info,
    get_prediction_log,
    get_retraining_config,
    get_retraining_run,
    has_completed_run_for_fingerprint,
    init_ml_db,
    insert_training_record,
    is_production_runtime,
    list_retraining_runs,
    list_training_records,
    mark_prediction_outcome_submitted,
    recover_interrupted_runs_on_startup,
    update_retraining_run,
    upsert_model_version,
    utc_now_iso,
)
from models.ml.trainer import TARGET_CONFIGS

CSV_DATASET_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "literature_reference.csv"

VALID_MEASURED_STATUSES = {
    "MEASURED",
    "VALIDATED",
    "ELECTROCHEMICAL_TESTED",
    "EXPERIMENTALLY_VALIDATED",
    "VERIFIED",
    "FAILED_EXPERIMENT",
    "MEASURED_FAILURE",
}
REJECTED_NON_MEASURED_STATUSES = {
    "PREDICTED",
    "SIMULATED",
    "DESIGNED",
    "SYNTHESIS_PLANNED",
    "PLANNED",
    "SYNTHESIZED",
    "CHARACTERIZATION_COMPLETE",
}
VALID_CAPACITY_UNITS = {"mah/g", "mah g-1", "mah·g-1", "mah per g", ""}
VALID_PERCENT_UNITS = {"%", "pct", "percent", ""}

_RETRAIN_THREAD_LOCK = threading.Lock()
_WORKER_INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class ContinuousLearningValidationError(ValueError):
    """Raised when an experimental training submission fails validation."""


def _opt_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, float) and pd.isna(val):
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "na", "n/a", "-"):
        return None
    try:
        num = float(s)
        return None if pd.isna(num) else num
    except (TypeError, ValueError):
        return None


def _parse_dopants_input(raw: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Extract normalized dopant dicts from structured list, JSON string, or `dopant_<El>` columns."""
    errors: List[str] = []
    dopants_raw = raw.get("dopants")
    parsed: List[Dict[str, Any]] = []

    if isinstance(dopants_raw, str) and dopants_raw.strip():
        try:
            dopants_raw = json.loads(dopants_raw)
        except json.JSONDecodeError:
            errors.append("Invalid JSON format in 'dopants' column.")
            dopants_raw = []

    if isinstance(dopants_raw, list) and dopants_raw:
        for item in dopants_raw:
            if not isinstance(item, dict):
                errors.append("Each dopant entry must be an object with 'symbol' and 'fraction'.")
                continue
            sym = str(item.get("symbol") or "").strip()
            frac = _opt_float(item.get("fraction"))
            ox = item.get("oxidation_state", 2)
            if not sym:
                continue
            if frac is None or frac < 0.0 or frac > 1.0:
                errors.append(f"Invalid fraction '{item.get('fraction')}' for dopant '{sym}'.")
                continue
            if frac > 0.0:
                parsed.append({"symbol": sym, "fraction": round(float(frac), 6), "oxidation_state": int(ox or 2)})
        return parsed, errors

    # Check explicit `dopant_<El>` columns
    for el in TOP_DOPANT_ELEMENTS:
        val = _opt_float(raw.get(f"dopant_{el}"))
        if val is not None:
            if val < 0.0 or val > 1.0:
                errors.append(f"Invalid dopant_{el} fraction '{val}' (must be between 0 and 1).")
            elif val > 0.0:
                parsed.append({"symbol": el, "fraction": round(float(val), 6), "oxidation_state": 2})

    if parsed:
        return parsed, errors

    # Check literature-style Dopant_Element + Dopant_Molar_Ratio
    d_elem = str(raw.get("Dopant_Element") or raw.get("dopant_element") or "").strip()
    d_ratio = _opt_float(raw.get("Dopant_Molar_Ratio") or raw.get("dopant_molar_ratio"))
    if d_elem and d_elem.lower() not in ("none", "none/undoped", "nan", "unspecified", "-"):
        parts = [p.strip() for p in d_elem.replace(",", ";").split(";") if p.strip()]
        if d_ratio is None or d_ratio <= 0.0:
            errors.append(f"Dopant_Element '{d_elem}' specified without positive Dopant_Molar_Ratio.")
        else:
            per_frac = d_ratio / len(parts)
            for sym in parts:
                parsed.append({"symbol": sym, "fraction": round(float(per_frac), 6), "oxidation_state": 2})

    return parsed, errors


def _extract_targets(raw: Dict[str, Any]) -> Tuple[Dict[str, float], List[str]]:
    """
    Map incoming measured properties strictly to canonical `TARGET_CONFIGS` keys.
    Explicitly preserves `5C_capacity` and `0_05C_capacity` with zero cross-rate substitution.
    """
    errors: List[str] = []
    targets: Dict[str, float] = {}

    cap_unit = str(raw.get("capacity_unit") or raw.get("unit_capacity") or "").strip().lower()
    if cap_unit and cap_unit not in VALID_CAPACITY_UNITS:
        errors.append(f"Unsupported capacity_unit '{cap_unit}'. Expected 'mAh/g'.")

    ret_unit = str(raw.get("retention_unit") or raw.get("percent_unit") or "").strip().lower()
    if ret_unit and ret_unit not in VALID_PERCENT_UNITS:
        errors.append(f"Unsupported retention_unit '{ret_unit}'. Expected '%'.")

    field_aliases = {
        "0_1C_capacity": ("0_1C_capacity", "cap_0_1c", "measured_cap_0_1c", "Discharge_Capacity_0_1C_mAh_g"),
        "1C_capacity": ("1C_capacity", "cap_1c", "measured_cap_1c", "Discharge_Capacity_1C_mAh_g"),
        "5C_capacity": ("5C_capacity", "cap_5c", "measured_cap_5c", "Discharge_Capacity_5C_mAh_g"),
        "capacity_retention": ("capacity_retention", "capacity_retention_pct", "measured_retention", "retention_25c_pct", "Capacity_Retention_percent"),
        "0_05C_capacity": ("0_05C_capacity", "cap_0_05c", "measured_cap_0_05c", "Discharge_Capacity_0_05C_mAh_g"),
        "initial_ice": ("initial_ice", "initial_coulombic_efficiency", "measured_ice", "Initial_Coulombic_Efficiency_percent"),
    }

    for target_key, aliases in field_aliases.items():
        cfg = TARGET_CONFIGS[target_key]
        val: Optional[float] = None
        for alias in aliases:
            val = _opt_float(raw.get(alias))
            if val is not None:
                break
        if val is None:
            continue
        if val < cfg["min_val"] or val > cfg["max_val"]:
            errors.append(
                f"{cfg['label']} value {val} {cfg['unit']} is outside valid physical range [{cfg['min_val']}, {cfg['max_val']}]."
            )
            continue
        targets[target_key] = round(float(val), 4)

    if not targets and not errors:
        errors.append(
            "At least one valid measured electrochemical target (0.1C, 1C, 5C, 0.05C, retention %, or ICE %) is required."
        )

    return targets, errors


def compute_record_fingerprint(
    mn_frac: float,
    fe_frac: float,
    dopants: List[Dict[str, Any]],
    carbon_wt_pct: float,
    calc_temp_c: Optional[float],
    calc_time_h: Optional[float],
    targets: Dict[str, float],
) -> str:
    canonical = {
        "mn_frac": round(float(mn_frac), 6),
        "fe_frac": round(float(fe_frac), 6),
        "dopants": sorted(
            [{"symbol": d["symbol"], "fraction": round(float(d["fraction"]), 6)} for d in dopants],
            key=lambda x: x["symbol"],
        ),
        "carbon_wt_pct": round(float(carbon_wt_pct), 4),
        "calc_temp_c": round(float(calc_temp_c), 2) if calc_temp_c is not None else None,
        "calc_time_h": round(float(calc_time_h), 2) if calc_time_h is not None else None,
        "targets": {k: round(float(targets[k]), 4) for k in sorted(targets.keys())},
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _normalize_batch_group_key(raw: Dict[str, Any], formula_string: str) -> str:
    explicit = str(
        raw.get("batch_group_key")
        or raw.get("DOI")
        or raw.get("doi")
        or raw.get("Paper_ID")
        or ""
    ).strip()
    if explicit:
        return f"lab:{explicit.lower().replace(' ', '_')}"

    batch_id = str(raw.get("batch_id") or "").strip()
    norm_formula = formula_string.lower().replace(" ", "")
    if batch_id and batch_id.lower() not in ("batch-01", "batch-001", "b-01", "default", "unspecified"):
        return f"lab:{batch_id.lower()}|{norm_formula}"

    sample_id = str(raw.get("sample_id") or "").strip()
    if sample_id:
        return f"lab:{sample_id.lower()}|{norm_formula}"
    return f"lab:formula:{norm_formula}"


def validate_and_normalize_experimental_record(
    raw: Dict[str, Any],
    source_type: str,
    created_by: Optional[str] = None,
    source_ref_id: Optional[str] = None,
    prediction_log_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validate raw experimental input against physical chemistry, target bounds,
    units, and measured-outcome status rules. Returns a normalized record dictionary
    ready for `ml_training_records` (or inspection in dry-run preview).
    """
    errors: List[str] = []

    sample_id = str(raw.get("sample_id") or raw.get("Sample_ID") or "").strip()
    if not sample_id:
        errors.append("Missing required 'sample_id'.")

    # Enforce actual measured outcome vs predicted/planned placeholder
    raw_status = str(
        raw.get("outcome_status")
        or raw.get("record_type")
        or raw.get("status")
        or raw.get("Record_Classification")
        or "MEASURED"
    ).strip().upper()
    is_measured_flag = raw.get("is_measured_outcome", True)
    if isinstance(is_measured_flag, str):
        is_measured_flag = is_measured_flag.strip().lower() in ("true", "1", "yes", "measured")

    if not is_measured_flag or raw_status in REJECTED_NON_MEASURED_STATUSES or "PREDICT" in raw_status:
        errors.append(
            f"Record status '{raw_status}' represents predicted/planned data, not a verified actual measurement."
        )
    elif raw_status not in VALID_MEASURED_STATUSES and raw_status != "EXPERIMENTAL_MEASURED":
        errors.append(
            f"Unrecognized measurement status '{raw_status}'. Expected MEASURED or EXPERIMENTALLY_VALIDATED."
        )

    mn_frac = _opt_float(raw.get("mn_frac") if raw.get("mn_frac") is not None else raw.get("Mn_Ratio"))
    fe_frac = _opt_float(raw.get("fe_frac") if raw.get("fe_frac") is not None else raw.get("Fe_Ratio"))
    if mn_frac is None or fe_frac is None:
        errors.append("Both 'mn_frac' (Mn_Ratio) and 'fe_frac' (Fe_Ratio) are required.")
        mn_frac = mn_frac or 0.0
        fe_frac = fe_frac or 0.0
    elif mn_frac < 0.0 or mn_frac > 1.0 or fe_frac < 0.0 or fe_frac > 1.0:
        errors.append("mn_frac and fe_frac must be between 0.0 and 1.0.")

    dopants, dopant_errors = _parse_dopants_input(raw)
    errors.extend(dopant_errors)

    carbon_wt = _opt_float(
        raw.get("carbon_wt_pct") if raw.get("carbon_wt_pct") is not None else raw.get("Carbon_wt_percent")
    )
    if carbon_wt is None:
        carbon_wt = 0.0
    elif carbon_wt < 0.0 or carbon_wt > 30.0:
        errors.append(f"carbon_wt_pct ({carbon_wt}%) must be between 0 and 30%.")

    calc_temp = _opt_float(
        raw.get("calcination_temp_c") if raw.get("calcination_temp_c") is not None else raw.get("Calcination_Temp_1_C")
    )
    if calc_temp is not None and (calc_temp < 200.0 or calc_temp > 1200.0):
        errors.append(f"calcination_temp_c ({calc_temp} °C) must be between 200 and 1200 °C.")

    calc_time = _opt_float(
        raw.get("calcination_duration_h")
        if raw.get("calcination_duration_h") is not None
        else raw.get("Calcination_Time_1_h")
    )
    if calc_time is not None and (calc_time <= 0.0 or calc_time > 100.0):
        errors.append(f"calcination_duration_h ({calc_time} h) must be between 0 and 100 h.")

    formula_str = str(raw.get("generated_formula") or raw.get("Composition_Formula") or "").strip()
    molar_mass = 157.7
    if not dopant_errors and mn_frac >= 0.0 and fe_frac >= 0.0:
        cb = calculate_charge_balance(mn_frac, fe_frac, dopants)
        if not cb.m2_occupancy_valid:
            errors.append(
                f"M2 site occupancy ({cb.m2_occupancy:.4f}) must equal 1.0000 ± 0.01."
            )
        else:
            form_res = generate_formula(cb.adjusted_li, mn_frac, fe_frac, dopants)
            if not formula_str:
                formula_str = form_res.formula_string
            molar_mass = form_res.molar_mass

    targets, target_errors = _extract_targets(raw)
    errors.extend(target_errors)

    features_dict: Dict[str, float] = {}
    if not errors:
        feat_df = extract_features_from_dict(
            mn_ratio=mn_frac,
            fe_ratio=fe_frac,
            dopants=dopants,
            carbon_wt=carbon_wt,
            calc_temp=calc_temp,
            calc_time=calc_time,
            molar_mass=molar_mass,
        )
        features_dict = {col: float(feat_df[col].iloc[0]) for col in feat_df.columns}

    fingerprint = compute_record_fingerprint(
        mn_frac=mn_frac,
        fe_frac=fe_frac,
        dopants=dopants,
        carbon_wt_pct=carbon_wt,
        calc_temp_c=calc_temp,
        calc_time_h=calc_time,
        targets=targets,
    )
    is_valid = len(errors) == 0
    is_verified = bool(raw.get("verified_for_ml", True)) and is_valid
    is_failed_exp = bool(raw.get("is_failed_experiment", False)) or raw_status in ("FAILED_EXPERIMENT", "MEASURED_FAILURE")
    now_iso = utc_now_iso()

    return {
        "record_id": f"MLREC-{uuid.uuid4().hex[:10].upper()}",
        "record_fingerprint": fingerprint,
        "source_type": source_type,
        "source_ref_id": source_ref_id or raw.get("experiment_id"),
        "experiment_id": raw.get("experiment_id") if source_type == "experiment_log" else None,
        "prediction_log_id": prediction_log_id or raw.get("prediction_log_id"),
        "sample_id": sample_id or "UNSPECIFIED",
        "batch_group_key": _normalize_batch_group_key(raw, formula_str or "unknown"),
        "composition": {
            "generated_formula": formula_str,
            "mn_frac": mn_frac,
            "fe_frac": fe_frac,
            "dopants": dopants,
            "carbon_wt_pct": carbon_wt,
            "calcination_temp_c": calc_temp,
            "calcination_duration_h": calc_time,
            "molar_mass": round(float(molar_mass), 4),
            "is_failed_experiment": is_failed_exp,
        },
        "features": features_dict,
        "targets": targets,
        "is_measured_outcome": bool(is_measured_flag and is_valid),
        "is_failed_experiment": is_failed_exp,
        "training_eligible": bool(is_measured_flag and is_verified and is_valid),
        "validation_status": "valid" if is_valid else "invalid",
        "validation_errors": errors,
        "created_by": created_by,
        "created_at": now_iso,
        "verified_at": now_iso if (is_valid and is_verified) else None,
    }


def _evaluate_threshold_status(db_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Compute unused eligible record & independent group counts relative to the
    currently active model version's `included_record_ids` snapshot.
    """
    init_ml_db(db_path)
    cfg = get_retraining_config(db_path=db_path)
    active_ver = ensure_baseline_version_registered(db_path=db_path)
    active_included_ids = set(active_ver.get("included_record_ids") or [])

    all_eligible = list_training_records(eligible_only=True, limit=5000, db_path=db_path)
    new_eligible = [rec for rec in all_eligible if rec["record_id"] not in active_included_ids]
    new_groups = {rec["batch_group_key"] for rec in new_eligible}
    all_groups = {rec["batch_group_key"] for rec in all_eligible}

    per_target_new: Dict[str, int] = {k: 0 for k in TARGET_CONFIGS.keys()}
    per_target_total_lab: Dict[str, int] = {k: 0 for k in TARGET_CONFIGS.keys()}
    for rec in all_eligible:
        for t_key in rec["targets"].keys():
            if t_key in per_target_total_lab:
                per_target_total_lab[t_key] += 1
    for rec in new_eligible:
        for t_key in rec["targets"].keys():
            if t_key in per_target_new:
                per_target_new[t_key] += 1

    threshold_records = int(cfg["min_new_records"])
    threshold_groups = int(cfg["min_new_groups"])
    threshold_reached = (
        len(new_eligible) >= threshold_records and len(new_groups) >= threshold_groups
    )

    dataset_fp = hashlib.sha256(
        json.dumps(sorted([r["record_id"] for r in all_eligible]), separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    return {
        "active_version_id": active_ver["version_id"],
        "total_eligible_records": len(all_eligible),
        "total_independent_lab_groups": len(all_groups),
        "new_eligible_records": len(new_eligible),
        "new_independent_groups": len(new_groups),
        "threshold_records": threshold_records,
        "threshold_groups": threshold_groups,
        "threshold_reached": threshold_reached,
        "auto_trigger_enabled": cfg["auto_trigger_enabled"],
        "require_manual_approval": cfg["require_manual_approval"],
        "per_target_new_records": per_target_new,
        "per_target_total_lab_records": per_target_total_lab,
        "dataset_fingerprint": dataset_fp,
        "min_lab_groups_for_eval": cfg["min_lab_groups_for_eval"],
    }


def _maybe_trigger_threshold_retraining(
    db_path: Optional[str] = None,
    run_sync: bool = False,
) -> Optional[Dict[str, Any]]:
    status = _evaluate_threshold_status(db_path=db_path)
    if not status["auto_trigger_enabled"] or not status["threshold_reached"]:
        return None
    if has_completed_run_for_fingerprint(status["dataset_fingerprint"], db_path=db_path):
        return get_active_retraining_run(db_path=db_path)
    return enqueue_retraining_job(
        trigger_type="threshold",
        db_path=db_path,
        run_sync=run_sync,
    )


def ingest_manual_record(
    raw: Dict[str, Any],
    created_by: str,
    source_type: str = "manual_entry",
    db_path: Optional[str] = None,
    auto_trigger: bool = True,
    run_sync_retrain: bool = False,
) -> Dict[str, Any]:
    """Validate and store a single experimental training record with duplicate & threshold checks."""
    record = validate_and_normalize_experimental_record(
        raw, source_type=source_type, created_by=created_by
    )
    if record["validation_status"] != "valid":
        raise ContinuousLearningValidationError("; ".join(record["validation_errors"]))

    inserted, stored = insert_training_record(record, db_path=db_path)
    triggered_run = (
        _maybe_trigger_threshold_retraining(db_path=db_path, run_sync=run_sync_retrain)
        if (inserted and auto_trigger)
        else None
    )
    return {
        "status": "inserted" if inserted else "duplicate_skipped",
        "inserted": inserted,
        "record": stored,
        "threshold_status": _evaluate_threshold_status(db_path=db_path),
        "triggered_retraining_run": triggered_run,
    }


def submit_prediction_outcome(
    prediction_id: str,
    measured_data: Dict[str, Any],
    created_by: str,
    db_path: Optional[str] = None,
    auto_trigger: bool = True,
    run_sync_retrain: bool = False,
) -> Dict[str, Any]:
    """Attach actual measured outcomes to a previously logged ML prediction."""
    pred_log = get_prediction_log(prediction_id, db_path=db_path)
    if not pred_log:
        raise ContinuousLearningValidationError(f"Prediction log '{prediction_id}' not found.")

    inputs = pred_log.get("inputs") or {}
    merged = {
        "sample_id": measured_data.get("sample_id") or f"OUT-{prediction_id[-6:]}",
        "batch_id": measured_data.get("batch_id"),
        "batch_group_key": measured_data.get("batch_group_key"),
        "generated_formula": pred_log.get("formula_string"),
        "mn_frac": inputs.get("mn_ratio"),
        "fe_frac": inputs.get("fe_ratio"),
        "dopants": inputs.get("dopants", []),
        "carbon_wt_pct": inputs.get("carbon_wt", 0.0),
        "calcination_temp_c": inputs.get("calc_temp"),
        "calcination_duration_h": inputs.get("calc_time"),
        "outcome_status": measured_data.get("outcome_status") or "MEASURED",
        "is_measured_outcome": measured_data.get("is_measured_outcome", True),
        "verified_for_ml": measured_data.get("verified_for_ml", True),
        "capacity_unit": measured_data.get("capacity_unit", "mAh/g"),
        "retention_unit": measured_data.get("retention_unit", "%"),
        "cap_0_05c": measured_data.get("cap_0_05c"),
        "cap_0_1c": measured_data.get("cap_0_1c"),
        "cap_1c": measured_data.get("cap_1c"),
        "cap_5c": measured_data.get("cap_5c"),
        "capacity_retention_pct": measured_data.get("capacity_retention_pct"),
        "initial_coulombic_efficiency": measured_data.get("initial_coulombic_efficiency"),
    }

    record = validate_and_normalize_experimental_record(
        merged,
        source_type="prediction_followup",
        created_by=created_by,
        source_ref_id=prediction_id,
        prediction_log_id=prediction_id,
    )
    if record["validation_status"] != "valid":
        raise ContinuousLearningValidationError("; ".join(record["validation_errors"]))

    inserted, stored = insert_training_record(record, db_path=db_path)
    mark_prediction_outcome_submitted(
        prediction_id=prediction_id,
        linked_experiment_id=measured_data.get("experiment_id"),
        db_path=db_path,
    )

    # Compare measured outcomes against predicted values for immediate feedback
    comparisons = {}
    pred_map = pred_log.get("predictions") or {}
    for t_key, actual_val in stored["targets"].items():
        p_entry = pred_map.get(t_key)
        pred_val = p_entry.get("predicted_value") if isinstance(p_entry, dict) else None
        comparisons[t_key] = {
            "predicted": pred_val,
            "actual": actual_val,
            "error": round(actual_val - pred_val, 2) if pred_val is not None else None,
        }

    triggered_run = (
        _maybe_trigger_threshold_retraining(db_path=db_path, run_sync=run_sync_retrain)
        if (inserted and auto_trigger)
        else None
    )
    return {
        "status": "inserted" if inserted else "duplicate_skipped",
        "inserted": inserted,
        "prediction_id": prediction_id,
        "record": stored,
        "prediction_vs_actual": comparisons,
        "threshold_status": _evaluate_threshold_status(db_path=db_path),
        "triggered_retraining_run": triggered_run,
    }


def sync_verified_experiment_to_training(
    experiment_id: str,
    verified_by: str,
    exp_db_path: Optional[str] = None,
    ml_db_path: Optional[str] = None,
    auto_trigger: bool = True,
    run_sync_retrain: bool = False,
) -> Dict[str, Any]:
    """Promote an existing verified LabExperiment into `ml_training_records` cleanly."""
    exp: Optional[LabExperiment] = load_experiment(experiment_id, db_path=exp_db_path)
    if not exp:
        raise ContinuousLearningValidationError(f"Experiment '{experiment_id}' not found.")

    exp_status_str = exp.status.value if isinstance(exp.status, ExperimentStatus) else str(exp.status)
    if exp_status_str not in ("ELECTROCHEMICAL_TESTED", "EXPERIMENTALLY_VALIDATED"):
        raise ContinuousLearningValidationError(
            f"Experiment '{experiment_id}' has status '{exp_status_str}'. Only measured/validated experiments may enter training."
        )

    elec = exp.electrochemical_data
    syn = exp.synthesis_data
    raw_payload = {
        "experiment_id": exp.experiment_id,
        "sample_id": exp.sample_id,
        "batch_id": exp.batch_id,
        "generated_formula": exp.generated_formula,
        "mn_frac": exp.mn_frac,
        "fe_frac": exp.fe_frac,
        "dopants": exp.dopants,
        "carbon_wt_pct": exp.carbon_wt_pct,
        "calcination_temp_c": syn.calcination_temp_c if syn else None,
        "calcination_duration_h": syn.calcination_duration_h if syn else None,
        "outcome_status": exp_status_str,
        "is_measured_outcome": True,
        "verified_for_ml": True,
        "cap_0_05c": elec.cap_0_05c if elec else None,
        "cap_0_1c": (elec.cap_0_1c if elec and elec.cap_0_1c is not None else (elec.initial_discharge_cap if elec else None)),
        "cap_1c": elec.cap_1c if elec else None,
        "cap_5c": elec.cap_5c if elec else None,
        "capacity_retention_pct": (
            elec.capacity_retention_pct
            if elec and elec.capacity_retention_pct is not None
            else (elec.retention_25c_pct if elec else None)
        ),
        "initial_coulombic_efficiency": elec.initial_coulombic_efficiency if elec else None,
    }
    record = validate_and_normalize_experimental_record(
        raw_payload,
        source_type="experiment_log",
        created_by=verified_by,
        source_ref_id=exp.experiment_id,
        prediction_log_id=exp.prediction_log_id,
    )
    if record["validation_status"] != "valid":
        raise ContinuousLearningValidationError("; ".join(record["validation_errors"]))

    if not exp.verified_for_ml:
        exp.verified_for_ml = True
        save_experiment(exp, db_path=exp_db_path)

    inserted, stored = insert_training_record(record, db_path=ml_db_path)
    triggered_run = (
        _maybe_trigger_threshold_retraining(db_path=ml_db_path, run_sync=run_sync_retrain)
        if (inserted and auto_trigger)
        else None
    )
    return {
        "status": "inserted" if inserted else "duplicate_skipped",
        "inserted": inserted,
        "experiment_id": exp.experiment_id,
        "record": stored,
        "threshold_status": _evaluate_threshold_status(db_path=ml_db_path),
        "triggered_retraining_run": triggered_run,
    }


def ingest_tabular_upload(
    file_bytes: bytes,
    filename: str,
    created_by: str,
    dry_run: bool = False,
    db_path: Optional[str] = None,
    auto_trigger: bool = True,
    run_sync_retrain: bool = False,
) -> Dict[str, Any]:
    """
    Parse CSV or Excel (.xlsx/.xls) experimental data, validate every row,
    detect intra-file and DB duplicates, and optionally persist valid rows.
    """
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        df = pd.read_csv(io.BytesIO(file_bytes))
        source_type = "csv_upload"
    elif ext in (".xlsx", ".xls"):
        engine = "openpyxl" if ext == ".xlsx" else None
        df = pd.read_excel(io.BytesIO(file_bytes), engine=engine)
        source_type = "excel_upload"
    else:
        raise ContinuousLearningValidationError(
            f"Unsupported tabular format '{ext}'. Upload .csv, .xlsx, or .xls."
        )

    if df.empty:
        raise ContinuousLearningValidationError("Uploaded dataset contains 0 rows.")

    seen_in_batch = set()
    rows_report: List[Dict[str, Any]] = []
    accepted_count = 0
    duplicate_count = 0
    rejected_count = 0

    for idx, row_series in df.iterrows():
        raw_dict = row_series.to_dict()
        rec = validate_and_normalize_experimental_record(
            raw_dict,
            source_type=source_type,
            created_by=created_by,
            source_ref_id=f"{filename}#row_{idx + 1}",
        )
        fp = rec["record_fingerprint"]
        if rec["validation_status"] != "valid":
            rejected_count += 1
            rows_report.append(
                {
                    "row_number": int(idx) + 1,
                    "sample_id": rec["sample_id"],
                    "formula": rec["composition"].get("generated_formula"),
                    "status": "rejected",
                    "errors": rec["validation_errors"],
                    "targets": rec["targets"],
                }
            )
            continue

        existing = find_training_record_by_fingerprint(fp, db_path=db_path)
        if fp in seen_in_batch or existing is not None:
            duplicate_count += 1
            rows_report.append(
                {
                    "row_number": int(idx) + 1,
                    "sample_id": rec["sample_id"],
                    "formula": rec["composition"].get("generated_formula"),
                    "status": "duplicate_skipped",
                    "errors": [],
                    "targets": rec["targets"],
                }
            )
            continue

        seen_in_batch.add(fp)
        if not dry_run:
            inserted, _ = insert_training_record(rec, db_path=db_path)
            if not inserted:
                duplicate_count += 1
                rows_report.append(
                    {
                        "row_number": int(idx) + 1,
                        "sample_id": rec["sample_id"],
                        "formula": rec["composition"].get("generated_formula"),
                        "status": "duplicate_skipped",
                        "errors": [],
                        "targets": rec["targets"],
                    }
                )
                continue

        accepted_count += 1
        rows_report.append(
            {
                "row_number": int(idx) + 1,
                "sample_id": rec["sample_id"],
                "formula": rec["composition"].get("generated_formula"),
                "status": "would_insert" if dry_run else "inserted",
                "errors": [],
                "targets": rec["targets"],
                "batch_group_key": rec["batch_group_key"],
            }
        )

    triggered_run = None
    if not dry_run and accepted_count > 0 and auto_trigger:
        triggered_run = _maybe_trigger_threshold_retraining(
            db_path=db_path, run_sync=run_sync_retrain
        )

    return {
        "dry_run": dry_run,
        "filename": filename,
        "total_rows": len(df),
        "accepted_count": accepted_count,
        "duplicate_count": duplicate_count,
        "rejected_count": rejected_count,
        "rows": rows_report,
        "threshold_status": _evaluate_threshold_status(db_path=db_path),
        "triggered_retraining_run": triggered_run,
    }


def generate_upload_template(fmt: str = "csv") -> Tuple[bytes, str, str]:
    """Generate downloadable CSV or Excel template matching canonical schema."""
    sample_rows = [
        {
            "sample_id": "ECMT-EXP-2026-01",
            "batch_group_key": "BATCH-SOLGEL-2026-A",
            "mn_frac": 0.65,
            "fe_frac": 0.26,
            "dopant_Mg": 0.02,
            "dopant_Ti": 0.02,
            "dopant_Zn": 0.02,
            "dopant_Nb": 0.01,
            "dopant_Cu": 0.02,
            "carbon_wt_pct": 2.5,
            "calcination_temp_c": 680.0,
            "calcination_duration_h": 8.0,
            "cap_0_05c": "",
            "cap_0_1c": 154.6,
            "cap_1c": 135.2,
            "cap_5c": 108.4,
            "capacity_retention_pct": 94.5,
            "initial_coulombic_efficiency": 92.1,
            "capacity_unit": "mAh/g",
            "retention_unit": "%",
            "outcome_status": "MEASURED",
        }
    ]
    df = pd.DataFrame(sample_rows)
    if fmt.lower() == "xlsx":
        buf = io.BytesIO()
        df.to_excel(buf, index=False, engine="openpyxl")
        return (
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "he_lmfp_ml_training_template.xlsx",
        )
    return (
        df.to_csv(index=False).encode("utf-8"),
        "text/csv",
        "he_lmfp_ml_training_template.csv",
    )


def _execute_retraining_run(
    run_id: str,
    db_path: Optional[str] = None,
    csv_path: Path = CSV_DATASET_PATH,
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
    upload_to_cloud: Optional[bool] = None,
) -> Dict[str, Any]:
    """Execute candidate training, identical-split evaluation, storage verification, and registration."""
    from models.ml.evaluator import evaluate_candidate_vs_active_and_baseline
    from models.ml.trainer import train_combined_models

    stop_heartbeat = threading.Event()

    def _heartbeat_loop():
        while not stop_heartbeat.wait(10.0):
            try:
                update_retraining_run(run_id, heartbeat_at=utc_now_iso(), db_path=db_path)
            except Exception:
                break

    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    try:
        update_retraining_run(
            run_id,
            status="running",
            worker_instance_id=_WORKER_INSTANCE_ID,
            heartbeat_at=utc_now_iso(),
            db_path=db_path,
        )
        hb_thread.start()

        cfg = get_retraining_config(db_path=db_path)
        active_ver = ensure_baseline_version_registered(artifacts_dir=artifacts_dir, db_path=db_path)
        _, active_models, _ = load_active_version_bundle(
            artifacts_dir=artifacts_dir, versions_dir=versions_dir, db_path=db_path
        )

        df_lit = pd.read_csv(csv_path)
        lab_records = list_training_records(eligible_only=True, limit=10000, db_path=db_path)

        # 1. Leakage-free identical GroupKFold evaluation + separate lab evaluation
        eval_report = evaluate_candidate_vs_active_and_baseline(
            df_lit=df_lit,
            lab_records=lab_records,
            active_models=active_models,
            active_dataset_record_ids=active_ver.get("included_record_ids") or [],
            max_mae_regression_pct=cfg["max_mae_regression_pct"],
            min_lab_groups=cfg["min_lab_groups_for_eval"],
        )

        # 2. Fit full candidate models strictly honoring target minimum sample/group constraints
        candidate_id = f"v_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        candidate_dir = Path(versions_dir) / candidate_id
        trained_models, metadata = train_combined_models(
            df_lit=df_lit,
            lab_records=lab_records,
            output_dir=str(candidate_dir),
            eval_report=eval_report,
        )

        # 3. Upload & SHA-256 checksum-verify candidate artifacts
        storage_res = save_candidate_artifacts(
            version_id=candidate_id,
            trained_models=trained_models,
            metadata=metadata,
            evaluation_report=eval_report,
            versions_dir=versions_dir,
            upload_to_cloud=upload_to_cloud,
        )

        adv = dict(eval_report["advantage_summary"])
        passed_eval = bool(eval_report["passed_evaluation_gate"])
        storage_ok = bool(storage_res["storage_verified"])

        if not storage_ok:
            cand_status = "failed_persistence"
            adv["decision"] = "DO_NOT_PROMOTE"
            adv["headline"] = (
                f"Persistence verification failed: {storage_res.get('storage_error') or 'Storage checksum unverified.'}"
            )
            adv.setdefault("reasons", []).append(adv["headline"])
        elif not passed_eval:
            cand_status = "failed_gate"
        else:
            cand_status = "pending_approval"

        upsert_model_version(
            {
                "version_id": candidate_id,
                "parent_version_id": active_ver["version_id"],
                "status": cand_status,
                "is_active": False,
                "storage_prefix": storage_res["storage_prefix"],
                "storage_verified": storage_ok,
                "artifact_checksums": storage_res["artifact_checksums"],
                "included_record_ids": [r["record_id"] for r in lab_records],
                "included_record_count": len(lab_records),
                "metrics": metadata.get("targets", {}),
                "comparison_vs_active": eval_report.get("comparison_vs_active", {}),
                "comparison_vs_baseline": eval_report.get("comparison_vs_baseline", {}),
                "lab_evaluation": eval_report.get("lab_evaluation", {}),
                "advantage_summary": adv,
                "dataset_summary": eval_report.get("dataset_summary", {}),
                "approved_by": None,
                "created_at": utc_now_iso(),
                "promoted_at": None,
            },
            db_path=db_path,
        )

        final_run_status = "completed" if storage_ok else "failed"
        run_res = update_retraining_run(
            run_id,
            status=final_run_status,
            candidate_version_id=candidate_id,
            heartbeat_at=utc_now_iso(),
            error_message=storage_res.get("storage_error"),
            completed_at=utc_now_iso(),
            db_path=db_path,
        )
        return run_res or {}
    except Exception as exc:
        update_retraining_run(
            run_id,
            status="failed",
            heartbeat_at=utc_now_iso(),
            error_message=str(exc),
            completed_at=utc_now_iso(),
            db_path=db_path,
        )
        raise
    finally:
        stop_heartbeat.set()


def enqueue_retraining_job(
    trigger_type: str = "manual",
    db_path: Optional[str] = None,
    run_sync: bool = False,
    csv_path: Path = CSV_DATASET_PATH,
    versions_dir: Path = VERSIONS_DIR,
    artifacts_dir: Path = ARTIFACTS_DIR,
    upload_to_cloud: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Create a persistent retraining job guarding against concurrent/duplicate runs.
    """
    with _RETRAIN_THREAD_LOCK:
        active_job = get_active_retraining_run(db_path=db_path)
        if active_job:
            raise ActiveRetrainingConflictError(
                f"Retraining job '{active_job['run_id']}' is already {active_job['status']}."
            )

        t_status = _evaluate_threshold_status(db_path=db_path)
        if trigger_type == "threshold" and not t_status["threshold_reached"]:
            raise ContinuousLearningValidationError(
                f"Threshold not reached ({t_status['new_eligible_records']}/{t_status['threshold_records']} records, "
                f"{t_status['new_independent_groups']}/{t_status['threshold_groups']} groups)."
            )

        run_id = f"RETRAIN-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6].upper()}"
        job = create_retraining_run(
            {
                "run_id": run_id,
                "trigger_type": trigger_type,
                "status": "queued",
                "eligible_records_count": t_status["new_eligible_records"],
                "eligible_groups_count": t_status["new_independent_groups"],
                "threshold_records": t_status["threshold_records"],
                "threshold_groups": t_status["threshold_groups"],
                "dataset_fingerprint": t_status["dataset_fingerprint"],
                "worker_instance_id": _WORKER_INSTANCE_ID,
                "started_at": utc_now_iso(),
            },
            db_path=db_path,
        )

    if run_sync:
        return _execute_retraining_run(
            run_id,
            db_path=db_path,
            csv_path=csv_path,
            versions_dir=versions_dir,
            artifacts_dir=artifacts_dir,
            upload_to_cloud=upload_to_cloud,
        )

    worker = threading.Thread(
        target=_execute_retraining_run,
        args=(run_id, db_path, csv_path, versions_dir, artifacts_dir, upload_to_cloud),
        daemon=True,
    )
    worker.start()
    return job


def recover_jobs_on_startup(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Recover stale running jobs on boot and resume a queued job if present."""
    if is_production_runtime() and not os.environ.get("DATABASE_URL", "").strip():
        raise MLPersistenceError("DATABASE_URL missing in production during retraining recovery.")

    recovery = recover_interrupted_runs_on_startup(
        current_worker_id=_WORKER_INSTANCE_ID, db_path=db_path
    )
    queued = recovery.get("queued_run_to_resume")
    if queued:
        run_id = queued["run_id"]
        worker = threading.Thread(
            target=_execute_retraining_run,
            args=(run_id, db_path, CSV_DATASET_PATH, VERSIONS_DIR, ARTIFACTS_DIR, None),
            daemon=True,
        )
        worker.start()
    return recovery


def generate_prediction_advantage_analysis(
    mn_ratio: float,
    fe_ratio: float,
    dopants: List[Dict[str, Any]],
    predictions: Dict[str, Any],
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compare ML predictions against literature/theoretical expectations and any
    relevant verified lab observations, returning a structured advantage & reason summary.
    """
    p01 = (predictions.get("0_1C_capacity") or {}).get("predicted_value")
    p5 = (predictions.get("5C_capacity") or {}).get("predicted_value")
    pret = (predictions.get("capacity_retention") or {}).get("predicted_value")
    u01 = (predictions.get("0_1C_capacity") or {}).get("std_uncertainty")
    dop_count = len([d for d in dopants if float(d.get("fraction", 0.0)) > 0.0])

    # Literature reference anchors observed in baseline corpus
    lit_01_avg = 145.2
    lit_ret_avg = 89.8
    reasons: List[str] = []
    score = 0

    if p01 is not None:
        diff_01 = round(p01 - lit_01_avg, 1)
        if diff_01 >= 3.0:
            score += 1
            reasons.append(
                f"Projected 0.1C capacity ({p01:.1f} mAh/g) beats the curated literature mean ({lit_01_avg} mAh/g) by +{diff_01:.1f} mAh/g."
            )
        elif diff_01 <= -3.0:
            score -= 1
            reasons.append(
                f"Projected 0.1C capacity ({p01:.1f} mAh/g) trails the curated literature mean ({lit_01_avg} mAh/g) by {diff_01:.1f} mAh/g."
            )
        else:
            reasons.append(
                f"Projected 0.1C capacity ({p01:.1f} mAh/g) is near the literature mean ({lit_01_avg} mAh/g)."
            )

    if pret is not None:
        diff_ret = round(pret - lit_ret_avg, 1)
        if diff_ret >= 1.5:
            score += 1
            reasons.append(
                f"Predicted cycle retention ({pret:.1f}%) exceeds the literature baseline ({lit_ret_avg}%) by +{diff_ret:.1f}%."
            )
        elif diff_ret <= -2.0:
            score -= 1
            reasons.append(
                f"Predicted cycle retention ({pret:.1f}%) is {abs(diff_ret):.1f}% below the literature average ({lit_ret_avg}%)."
            )

    if p5 is not None and p01:
        rate_ratio = round((p5 / p01) * 100.0, 1)
        if rate_ratio >= 65.0:
            score += 1
            reasons.append(f"Strong high-rate capability: predicted 5C retains {rate_ratio}% of 0.1C capacity ({p5:.1f} mAh/g).")
        elif rate_ratio < 50.0:
            reasons.append(f"Fast-rate drop at 5C ({p5:.1f} mAh/g, {rate_ratio}% of 0.1C) suggests carbon/particle optimization is needed.")

    # Check verified in-house lab matches in continuous learning pool
    try:
        lab_recs = list_training_records(eligible_only=True, limit=500, db_path=db_path)
    except Exception:
        lab_recs = []
    near_lab = [
        r for r in lab_recs
        if abs(float(r["composition"].get("mn_frac", 0)) - mn_ratio) <= 0.08
        and abs(float(r["composition"].get("fe_frac", 0)) - fe_ratio) <= 0.08
    ]
    if near_lab:
        caps = [r["targets"]["0_1C_capacity"] for r in near_lab if "0_1C_capacity" in r["targets"]]
        if caps and p01 is not None:
            lab_mean = round(sum(caps) / len(caps), 1)
            reasons.append(
                f"Matched {len(caps)} verified ECMT lab measurement(s) in similar Mn/Fe window (lab mean 0.1C = {lab_mean} mAh/g vs predicted {p01:.1f} mAh/g)."
            )

    if dop_count >= 3 or (u01 is not None and u01 >= 15.0):
        reasons.append(
            f"Caution: {'High-entropy multi-dopant extrapolation' if dop_count >= 3 else 'Elevated tree dispersion'} "
            f"(±{u01 if u01 is not None else 'N/A'} mAh/g) requires lab verification before scale-up."
        )

    verdict = (
        "FAVORABLE_CANDIDATE" if score >= 2 else ("BALANCED_CANDIDATE" if score >= 0 else "NEEDS_OPTIMIZATION")
    )
    return {
        "verdict": verdict,
        "headline": reasons[0] if reasons else "Surrogate evaluation completed.",
        "reasons": reasons,
        "matched_verified_lab_records": len(near_lab),
    }


def get_continuous_learning_dashboard(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Assemble full continuous learning status for API & UI."""
    ensure_baseline_version_registered(db_path=db_path)
    threshold_status = _evaluate_threshold_status(db_path=db_path)
    cfg = get_retraining_config(db_path=db_path)
    active_run = get_active_retraining_run(db_path=db_path)
    recent_runs = list_retraining_runs(limit=15, db_path=db_path)
    records = list_training_records(eligible_only=False, limit=100, db_path=db_path)
    return {
        "persistence": get_ml_persistence_info(db_path=db_path),
        "threshold_status": threshold_status,
        "config": cfg,
        "active_retraining_run": active_run,
        "recent_retraining_runs": recent_runs,
        "recent_training_records": records[:25],
    }
