"""
Evaluation module comparing trained ML models against simple baselines.

Implements GroupKFold publication-grouped cross-validation to rigorously compare:
1. Training-fold median baseline (predicting median of training fold targets)
2. Production RandomForest model

Measures MAE, RMSE, and R2 across folds without data leakage.
"""

import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import json
import numpy as np
import pandas as pd
from typing import Any, Dict, List, Optional
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import GroupKFold
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from models.ml.features import extract_features_from_dataframe, get_feature_names
from models.ml.trainer import (
    MIN_INDEPENDENT_GROUPS,
    TARGET_CONFIGS,
    build_combined_training_dataset,
    build_literature_groups,
)


def evaluate_models_against_baseline(
    csv_path: str,
    n_splits: int = 5,
    random_state: int = 42
) -> Dict[str, Any]:
    """
    Perform a strict publication-grouped cross-validation comparing
    RandomForest models against training-fold median baselines.
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Dataset not found at {csv_path}")

    df_raw = pd.read_csv(csv_path)
    X_all, _ = extract_features_from_dataframe(df_raw)

    # Construct publication grouping by DOI with normalized title fallback
    doi_groups = (
        df_raw["DOI"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .str.replace(r"^https?://(?:dx\.)?doi\.org/", "", regex=True)
        .str.replace(r"^doi:\s*", "", regex=True)
    )

    title_groups = (
        df_raw["Paper_Title"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.lower()
        .str.replace(r"\s+", " ", regex=True)
    )

    groups_all = doi_groups.where(
        doi_groups.ne(""),
        "title:" + title_groups
    )

    missing_identity = doi_groups.eq("") & title_groups.eq("")
    groups_all = groups_all.astype(str)
    groups_all.loc[missing_identity] = (
        "unknown:" + df_raw.loc[missing_identity, "Sample_ID"].astype(str)
    )
    groups_all = groups_all.to_numpy()

    results: Dict[str, Any] = {
        "dataset_path": csv_path,
        "total_records": len(df_raw),
        "total_publications": int(pd.Series(groups_all).nunique()),
        "targets": {}
    }

    for target_key, cfg in TARGET_CONFIGS.items():
        col_name = cfg["column"]
        min_v, max_v = cfg["min_val"], cfg["max_val"]

        y_raw = pd.to_numeric(df_raw[col_name], errors="coerce")
        valid_mask = (y_raw >= min_v) & (y_raw <= max_v)

        X_sub = X_all[valid_mask].copy()
        y_sub = y_raw[valid_mask].copy()
        groups_sub = groups_all[valid_mask]

        n_samples = len(y_sub)
        n_papers = len(np.unique(groups_sub))

        if n_samples < cfg["min_samples"] or n_papers < 10:
            results["targets"][target_key] = {
                "target_key": target_key,
                "label": cfg["label"],
                "unit": cfg["unit"],
                "status": "insufficient_data",
                "sample_count": n_samples,
                "paper_count": n_papers,
                "message": "Insufficient literature data for reliable evaluation."
            }
            continue

        actual_splits = min(n_splits, n_papers)
        gkf = GroupKFold(n_splits=actual_splits)

        rf_maes, rf_rmses, rf_r2s = [], [], []
        base_maes, base_rmses, base_r2s = [], [], []

        for train_idx, val_idx in gkf.split(X_sub, y_sub, groups_sub):
            X_tr, X_val = X_sub.iloc[train_idx], X_sub.iloc[val_idx]
            y_tr, y_val = y_sub.iloc[train_idx], y_sub.iloc[val_idx]

            # 1. Baseline: Predict median of training fold targets
            median_pred = float(np.median(y_tr))
            base_preds = np.full_like(y_val, fill_value=median_pred)

            base_maes.append(mean_absolute_error(y_val, base_preds))
            base_rmses.append(np.sqrt(mean_squared_error(y_val, base_preds)))
            base_r2s.append(r2_score(y_val, base_preds))

            # 2. Model: RandomForestRegressor
            rf = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=random_state)
            rf.fit(X_tr, y_tr)
            rf_preds = rf.predict(X_val)

            rf_maes.append(mean_absolute_error(y_val, rf_preds))
            rf_rmses.append(np.sqrt(mean_squared_error(y_val, rf_preds)))
            rf_r2s.append(r2_score(y_val, rf_preds))

        results["targets"][target_key] = {
            "target_key": target_key,
            "label": cfg["label"],
            "unit": cfg["unit"],
            "status": "evaluated",
            "sample_count": n_samples,
            "paper_count": n_papers,
            "cv_strategy": f"GroupKFold ({actual_splits}-fold by publication)",
            "model_metrics": {
                "mae": round(float(np.mean(rf_maes)), 2),
                "mae_std": round(float(np.std(rf_maes)), 2),
                "rmse": round(float(np.mean(rf_rmses)), 2),
                "rmse_std": round(float(np.std(rf_rmses)), 2),
                "r2": round(float(np.mean(rf_r2s)), 3),
                "r2_std": round(float(np.std(rf_r2s)), 3)
            },
            "baseline_metrics": {
                "mae": round(float(np.mean(base_maes)), 2),
                "mae_std": round(float(np.std(base_maes)), 2),
                "rmse": round(float(np.mean(base_rmses)), 2),
                "rmse_std": round(float(np.std(base_rmses)), 2),
                "r2": round(float(np.mean(base_r2s)), 3),
                "r2_std": round(float(np.std(base_r2s)), 3)
            },
            "comparison": {
                "mae_delta": round(float(np.mean(rf_maes) - np.mean(base_maes)), 2),
                "rmse_delta": round(float(np.mean(rf_rmses) - np.mean(base_rmses)), 2),
                "r2_delta": round(float(np.mean(rf_r2s) - np.mean(base_r2s)), 3),
                "model_beats_baseline_mae": bool(np.mean(rf_maes) < np.mean(base_maes))
            }
        }

    return results


def _score_predictions(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    return {
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "rmse": float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "r2": float(r2_score(y_true, y_pred)),
    }


def _aggregate_fold_scores(scores: List[Dict[str, float]]) -> Dict[str, float]:
    return {
        "mae": round(float(np.mean([s["mae"] for s in scores])), 2),
        "mae_std": round(float(np.std([s["mae"] for s in scores])), 2),
        "rmse": round(float(np.mean([s["rmse"] for s in scores])), 2),
        "rmse_std": round(float(np.std([s["rmse"] for s in scores])), 2),
        "r2": round(float(np.mean([s["r2"] for s in scores])), 3),
        "r2_std": round(float(np.std([s["r2"] for s in scores])), 3),
    }


def evaluate_candidate_vs_active_and_baseline(
    df_lit: pd.DataFrame,
    lab_records: List[Dict[str, Any]],
    active_models: Optional[Dict[str, Any]] = None,
    active_dataset_record_ids: Optional[List[str]] = None,
    max_mae_regression_pct: float = 2.0,
    min_lab_groups: int = 5,
    n_splits: int = 5,
    random_state: int = 42,
) -> Dict[str, Any]:
    """
    Evaluate Candidate models against Active model pipeline and Median Baseline on
    identical leakage-free GroupKFold splits, while reporting Laboratory-only holdout
    metrics separately (requiring `>= min_lab_groups` independent lab groups).
    """
    X_comb, y_comb, groups_comb, is_lab_mask, rec_ids, ds_summary = build_combined_training_dataset(
        df_lit, lab_records
    )
    active_id_set = set(active_dataset_record_ids or [])
    active_models = active_models or {}

    targets_report: Dict[str, Any] = {}
    comp_vs_active: Dict[str, Any] = {}
    comp_vs_baseline: Dict[str, Any] = {}
    lab_targets: Dict[str, Any] = {}

    reasons: List[str] = []
    all_trained_gates_passed = True
    improved_targets: List[str] = []
    regressed_targets: List[str] = []

    distinct_lab_groups = {
        str(rec.get("batch_group_key")) for rec in lab_records if rec.get("batch_group_key")
    }
    n_total_lab_groups = len(distinct_lab_groups)

    for target_key, cfg in TARGET_CONFIGS.items():
        col_name = cfg["column"]
        min_v, max_v = cfg["min_val"], cfg["max_val"]
        y_raw = pd.to_numeric(y_comb[col_name], errors="coerce")
        valid_mask = (y_raw >= min_v) & (y_raw <= max_v)

        X_sub = X_comb[valid_mask].reset_index(drop=True)
        y_sub = y_raw[valid_mask].reset_index(drop=True)
        groups_sub = groups_comb[valid_mask]
        is_lab_sub = is_lab_mask[valid_mask]
        rec_ids_sub = rec_ids[valid_mask]

        n_samples = len(y_sub)
        n_groups = int(pd.Series(groups_sub).nunique())

        # Preserve strict target minimum data requirements (never weaken!)
        if n_samples < cfg["min_samples"] or n_groups < MIN_INDEPENDENT_GROUPS:
            targets_report[target_key] = {
                "target_key": target_key,
                "label": cfg["label"],
                "unit": cfg["unit"],
                "status": "insufficient_data",
                "sample_count": n_samples,
                "group_count": n_groups,
                "min_required_samples": cfg["min_samples"],
                "min_required_groups": MIN_INDEPENDENT_GROUPS,
                "message": "Insufficient data for reliable ML training/promotion.",
            }
            continue

        actual_splits = min(n_splits, n_groups)
        gkf = GroupKFold(n_splits=actual_splits)
        shared_splits = list(gkf.split(X_sub, y_sub, groups_sub))

        active_eligible_mask = np.array(
            [(not is_lab) or (rid in active_id_set) for is_lab, rid in zip(is_lab_sub, rec_ids_sub)],
            dtype=bool,
        )

        cand_scores: List[Dict[str, float]] = []
        act_scores: List[Dict[str, float]] = []
        base_scores: List[Dict[str, float]] = []

        for train_idx, val_idx in shared_splits:
            # Verify zero group leakage across folds
            train_groups = set(groups_sub[train_idx])
            val_groups = set(groups_sub[val_idx])
            if train_groups.intersection(val_groups):
                raise RuntimeError(f"GroupKFold leakage detected on target '{target_key}'.")

            X_tr, X_val = X_sub.iloc[train_idx], X_sub.iloc[val_idx]
            y_tr, y_val = y_sub.iloc[train_idx].to_numpy(), y_sub.iloc[val_idx].to_numpy()

            # 1. Baseline (same split)
            med = float(np.median(y_tr))
            base_scores.append(_score_predictions(y_val, np.full_like(y_val, fill_value=med)))

            # 2. Candidate model (same split)
            rf_cand = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=random_state)
            rf_cand.fit(X_tr, y_tr)
            cand_scores.append(_score_predictions(y_val, rf_cand.predict(X_val)))

            # 3. Active reference model restricted to active training records on same train_idx (leakage-free)
            act_train_indices = [idx for idx in train_idx if active_eligible_mask[idx]]
            if len(act_train_indices) >= 10:
                rf_act = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=random_state)
                rf_act.fit(X_sub.iloc[act_train_indices], y_sub.iloc[act_train_indices].to_numpy())
                act_scores.append(_score_predictions(y_val, rf_act.predict(X_val)))
            else:
                act_scores.append(_score_predictions(y_val, np.full_like(y_val, fill_value=med)))

        cand_agg = _aggregate_fold_scores(cand_scores)
        act_agg = _aggregate_fold_scores(act_scores)
        base_agg = _aggregate_fold_scores(base_scores)

        mae_delta_act = round(cand_agg["mae"] - act_agg["mae"], 3)
        mae_reg_pct = round(((cand_agg["mae"] - act_agg["mae"]) / max(act_agg["mae"], 1e-6)) * 100.0, 2)
        mae_delta_base = round(cand_agg["mae"] - base_agg["mae"], 3)
        beats_baseline = bool(cand_agg["mae"] <= base_agg["mae"])
        within_reg_tol = bool(mae_reg_pct <= max_mae_regression_pct)
        target_passed = bool(within_reg_tol and (beats_baseline or cand_agg["mae"] <= act_agg["mae"]))

        if target_key in active_models and not target_passed:
            all_trained_gates_passed = False
            regressed_targets.append(f"{cfg['label']} (MAE {act_agg['mae']} -> {cand_agg['mae']} {cfg['unit']})")
        elif mae_delta_act < 0:
            improved_targets.append(f"{cfg['label']} (MAE {act_agg['mae']} -> {cand_agg['mae']} {cfg['unit']})")

        comp_a = {
            "mae_delta": mae_delta_act,
            "mae_change_pct": mae_reg_pct,
            "rmse_delta": round(cand_agg["rmse"] - act_agg["rmse"], 3),
            "r2_delta": round(cand_agg["r2"] - act_agg["r2"], 3),
            "active_cv_mae": act_agg["mae"],
            "candidate_cv_mae": cand_agg["mae"],
            "passed_regression_gate": within_reg_tol,
        }
        comp_b = {
            "mae_delta": mae_delta_base,
            "rmse_delta": round(cand_agg["rmse"] - base_agg["rmse"], 3),
            "r2_delta": round(cand_agg["r2"] - base_agg["r2"], 3),
            "baseline_cv_mae": base_agg["mae"],
            "beats_baseline_mae": beats_baseline,
        }
        comp_vs_active[target_key] = comp_a
        comp_vs_baseline[target_key] = comp_b

        targets_report[target_key] = {
            "target_key": target_key,
            "label": cfg["label"],
            "unit": cfg["unit"],
            "status": "evaluated",
            "sample_count": n_samples,
            "group_count": n_groups,
            "cv_strategy": f"Identical GroupKFold ({actual_splits}-fold across DOI/title + lab batch groups)",
            "candidate_metrics": cand_agg,
            "active_metrics": act_agg,
            "baseline_metrics": base_agg,
            "comparison_vs_active": comp_a,
            "comparison_vs_baseline": comp_b,
            "passed_target_gate": target_passed,
        }

        # Separate Laboratory-only Evaluation (strictly gated at >= min_lab_groups)
        lab_only_mask = is_lab_sub.astype(bool)
        n_lab_t_samples = int(np.sum(lab_only_mask))
        n_lab_t_groups = int(pd.Series(groups_sub[lab_only_mask]).nunique()) if n_lab_t_samples > 0 else 0
        if n_total_lab_groups >= min_lab_groups and n_lab_t_groups >= min_lab_groups and n_lab_t_samples >= min_lab_groups:
            X_lab_t = X_sub[lab_only_mask].reset_index(drop=True)
            y_lab_t = y_sub[lab_only_mask].reset_index(drop=True)
            g_lab_t = groups_sub[lab_only_mask]
            lit_only_mask = ~lab_only_mask
            X_lit_t = X_sub[lit_only_mask]
            y_lit_t = y_sub[lit_only_mask]

            lab_splits = min(5, n_lab_t_groups)
            lab_gkf = GroupKFold(n_splits=lab_splits)
            lab_cand_scores, lab_act_scores, lab_base_scores = [], [], []

            for l_tr, l_val in lab_gkf.split(X_lab_t, y_lab_t, g_lab_t):
                X_tr_comb = pd.concat([X_lit_t, X_lab_t.iloc[l_tr]], ignore_index=True)
                y_tr_comb = np.concatenate([y_lit_t.to_numpy(), y_lab_t.iloc[l_tr].to_numpy()])
                rf_l = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=random_state)
                rf_l.fit(X_tr_comb, y_tr_comb)

                X_lv = X_lab_t.iloc[l_val]
                y_lv = y_lab_t.iloc[l_val].to_numpy()
                lab_cand_scores.append(_score_predictions(y_lv, rf_l.predict(X_lv)))
                lab_base_scores.append(
                    _score_predictions(y_lv, np.full_like(y_lv, fill_value=float(np.median(y_lab_t.iloc[l_tr]))))
                )
                if target_key in active_models:
                    lab_act_scores.append(_score_predictions(y_lv, active_models[target_key].predict(X_lv)))

            lab_cand_agg = _aggregate_fold_scores(lab_cand_scores)
            lab_base_agg = _aggregate_fold_scores(lab_base_scores)
            lab_act_agg = _aggregate_fold_scores(lab_act_scores) if lab_act_scores else None
            lab_targets[target_key] = {
                "target_key": target_key,
                "label": cfg["label"],
                "unit": cfg["unit"],
                "status": "evaluated",
                "lab_sample_count": n_lab_t_samples,
                "lab_group_count": n_lab_t_groups,
                "candidate_lab_metrics": lab_cand_agg,
                "deployed_active_lab_metrics": lab_act_agg,
                "lab_baseline_metrics": lab_base_agg,
                "beats_active_on_lab": (
                    bool(lab_cand_agg["mae"] <= lab_act_agg["mae"]) if lab_act_agg else None
                ),
            }

    if n_total_lab_groups < min_lab_groups:
        lab_eval_summary: Dict[str, Any] = {
            "status": "insufficient_lab_groups",
            "meaningful_lab_eval": False,
            "independent_lab_groups": n_total_lab_groups,
            "required_lab_groups": min_lab_groups,
            "targets": {},
            "message": (
                f"Found {n_total_lab_groups} independent lab group(s); at least {min_lab_groups} independent "
                "laboratory groups are required before standalone laboratory evaluation is statistically meaningful."
            ),
        }
    else:
        lab_eval_summary = {
            "status": "evaluated" if lab_targets else "insufficient_per_target_lab_groups",
            "meaningful_lab_eval": bool(lab_targets),
            "independent_lab_groups": n_total_lab_groups,
            "required_lab_groups": min_lab_groups,
            "targets": lab_targets,
            "message": (
                f"Separate out-of-group laboratory evaluation completed across {n_total_lab_groups} independent lab groups."
                if lab_targets
                else f"{n_total_lab_groups} lab groups exist overall, but no single target yet has >= {min_lab_groups} lab groups."
            ),
        }

    # Build human-readable Advantage & Decision Reason
    if not all_trained_gates_passed:
        decision = "DO_NOT_PROMOTE"
        headline = f"Candidate failed evaluation gate due to regression on: {', '.join(regressed_targets)}."
        reasons.extend([f"Regression blocked promotion: {r}" for r in regressed_targets])
    elif improved_targets:
        decision = "RECOMMEND_PROMOTE"
        headline = f"Candidate outperformed active reference on {', '.join(improved_targets)} with zero target regressions."
        reasons.extend([f"Advantage gained: {imp}" for imp in improved_targets])
    else:
        decision = "HOLD_REVIEW"
        headline = "Candidate matched active performance without significant MAE gain; review before manual approval."
        reasons.append("Metrics stayed within tolerance but did not lower MAE across active trained targets.")

    reasons.append(lab_eval_summary["message"])

    return {
        "dataset_summary": ds_summary,
        "targets": targets_report,
        "comparison_vs_active": comp_vs_active,
        "comparison_vs_baseline": comp_vs_baseline,
        "lab_evaluation": lab_eval_summary,
        "passed_evaluation_gate": all_trained_gates_passed,
        "advantage_summary": {
            "decision": decision,
            "headline": headline,
            "reasons": reasons,
            "improved_targets": improved_targets,
            "regressed_targets": regressed_targets,
        },
    }


if __name__ == "__main__":
    csv_file = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "data", "literature_reference.csv")
    )
    res = evaluate_models_against_baseline(csv_file)
    print(json.dumps(res, indent=2))
