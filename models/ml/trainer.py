"""
Model Training & GroupKFold Cross-Validation Pipeline for Literature ML Stage.

Strictly enforces Paper-Level GroupKFold splitting to prevent data leakage across papers.
Saves serialized model artifacts and metadata JSON for inference.
"""

import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import GroupKFold

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from models.ml.features import extract_features_from_dataframe, get_feature_names

ARTIFACTS_DIR = os.path.join(os.path.dirname(__file__), "artifacts")
MIN_INDEPENDENT_GROUPS = 10

TARGET_CONFIGS = {
    "0_1C_capacity": {
        "column": "Discharge_Capacity_0_1C_mAh_g",
        "label": "0.1C Discharge Capacity",
        "unit": "mAh/g",
        "min_val": 10.0,
        "max_val": 220.0,
        "min_samples": 80
    },
    "1C_capacity": {
        "column": "Discharge_Capacity_1C_mAh_g",
        "label": "1C Discharge Capacity",
        "unit": "mAh/g",
        "min_val": 10.0,
        "max_val": 220.0,
        "min_samples": 80
    },
    "5C_capacity": {
        "column": "Discharge_Capacity_5C_mAh_g",
        "label": "5C Discharge Capacity",
        "unit": "mAh/g",
        "min_val": 5.0,
        "max_val": 220.0,
        "min_samples": 80
    },
    "capacity_retention": {
        "column": "Capacity_Retention_percent",
        "label": "Capacity Retention",
        "unit": "%",
        "min_val": 10.0,
        "max_val": 110.0,
        "min_samples": 80
    },
    "0_05C_capacity": {
        "column": "Discharge_Capacity_0_05C_mAh_g",
        "label": "0.05C Discharge Capacity",
        "unit": "mAh/g",
        "min_val": 10.0,
        "max_val": 220.0,
        "min_samples": 80
    },
    "initial_ice": {
        "column": "Initial_Coulombic_Efficiency_percent",
        "label": "Initial Coulombic Efficiency",
        "unit": "%",
        "min_val": 50.0,
        "max_val": 100.0,
        "min_samples": 80
    }
}

def train_and_evaluate_target(
    X_all: pd.DataFrame,
    groups_all: np.ndarray,
    df_raw: pd.DataFrame,
    target_key: str,
    cfg: Dict[str, Any]
) -> Tuple[Any, Dict[str, Any]]:
    """
    Quality filter data, perform GroupKFold CV grouped by Paper_ID, and fit full RandomForest model.
    """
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
        meta = {
            "target_key": target_key,
            "label": cfg["label"],
            "unit": cfg["unit"],
            "status": "insufficient_data",
            "message": "Insufficient literature data for reliable ML model.",
            "sample_count": n_samples,
            "paper_count": n_papers
        }
        return None, meta
        
    n_splits = min(5, n_papers)
    gkf = GroupKFold(n_splits=n_splits)
    
    maes, rmses, r2s = [], [], []
    
    for train_idx, val_idx in gkf.split(X_sub, y_sub, groups_sub):
        X_tr, X_val = X_sub.iloc[train_idx], X_sub.iloc[val_idx]
        y_tr, y_val = y_sub.iloc[train_idx], y_sub.iloc[val_idx]
        
        rf = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=42)
        rf.fit(X_tr, y_tr)
        preds = rf.predict(X_val)
        
        maes.append(mean_absolute_error(y_val, preds))
        rmses.append(np.sqrt(mean_squared_error(y_val, preds)))
        r2s.append(r2_score(y_val, preds))
        
    # Fit final production model on full quality-filtered subset
    final_rf = RandomForestRegressor(n_estimators=100, max_depth=8, random_state=42)
    final_rf.fit(X_sub, y_sub)
    
    meta = {
        "target_key": target_key,
        "label": cfg["label"],
        "unit": cfg["unit"],
        "status": "trained",
        "sample_count": n_samples,
        "paper_count": n_papers,
        "cv_strategy": f"GroupKFold ({n_splits}-fold by normalized DOI/title)",
        "metrics": {
            "mae": round(float(np.mean(maes)), 2),
            "mae_std": round(float(np.std(maes)), 2),
            "rmse": round(float(np.mean(rmses)), 2),
            "rmse_std": round(float(np.std(rmses)), 2),
            "r2": round(float(np.mean(r2s)), 3),
            "r2_std": round(float(np.std(r2s)), 3)
        }
    }
    return final_rf, meta

def build_literature_groups(df_raw: pd.DataFrame) -> np.ndarray:
    """Build deterministic paper-level GroupKFold identifiers from DOI/Paper_Title/Sample_ID."""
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
    groups_all = doi_groups.where(doi_groups.ne(""), "title:" + title_groups)
    missing_identity = doi_groups.eq("") & title_groups.eq("")
    groups_all = groups_all.astype(str)
    groups_all.loc[missing_identity] = (
        "unknown:" + df_raw.loc[missing_identity, "Sample_ID"].astype(str)
    )
    return groups_all.to_numpy()


def build_combined_training_dataset(
    df_lit: pd.DataFrame,
    lab_records: List[Dict[str, Any]],
) -> Tuple[pd.DataFrame, pd.DataFrame, np.ndarray, np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Combine curated literature dataframe with eligible verified lab records while
    preserving exact 25 features, all 6 targets, and leakage-safe group labels.
    """
    feat_cols = get_feature_names()
    X_lit, _ = extract_features_from_dataframe(df_lit)
    groups_lit = np.array([f"lit:{g}" for g in build_literature_groups(df_lit)], dtype=object)
    lit_record_ids = np.array([f"lit_row_{i}" for i in range(len(df_lit))], dtype=object)

    target_cols = {cfg["column"] for cfg in TARGET_CONFIGS.values()}
    y_lit_df = pd.DataFrame(index=df_lit.index)
    for col in target_cols:
        y_lit_df[col] = pd.to_numeric(df_lit[col], errors="coerce") if col in df_lit.columns else np.nan

    if not lab_records:
        is_lab = np.zeros(len(X_lit), dtype=bool)
        summary = {
            "literature_records": int(len(df_lit)),
            "literature_papers": int(pd.Series(groups_lit).nunique()),
            "experimental_records": 0,
            "experimental_groups": 0,
        }
        return X_lit[feat_cols], y_lit_df, groups_lit, is_lab, lit_record_ids, summary

    # Deterministic ordering of lab records
    sorted_lab = sorted(lab_records, key=lambda r: (str(r.get("created_at") or ""), str(r.get("record_id") or "")))
    lab_feat_rows: List[Dict[str, float]] = []
    lab_target_rows: List[Dict[str, float]] = []
    lab_groups: List[str] = []
    lab_ids: List[str] = []

    for rec in sorted_lab:
        feats = rec.get("features") or {}
        lab_feat_rows.append({col: float(feats.get(col, 0.0)) for col in feat_cols})
        t_row: Dict[str, float] = {}
        t_map = rec.get("targets") or {}
        for t_key, cfg in TARGET_CONFIGS.items():
            val = t_map.get(t_key)
            t_row[cfg["column"]] = float(val) if val is not None else np.nan
        lab_target_rows.append(t_row)
        lab_groups.append(str(rec.get("batch_group_key") or f"lab:{rec.get('record_id')}"))
        lab_ids.append(str(rec.get("record_id")))

    X_lab = pd.DataFrame(lab_feat_rows)[feat_cols]
    y_lab_df = pd.DataFrame(lab_target_rows)

    X_combined = pd.concat([X_lit[feat_cols], X_lab[feat_cols]], ignore_index=True)
    y_combined = pd.concat([y_lit_df, y_lab_df], ignore_index=True)
    groups_combined = np.concatenate([groups_lit, np.array(lab_groups, dtype=object)])
    record_ids_combined = np.concatenate([lit_record_ids, np.array(lab_ids, dtype=object)])
    is_lab_mask = np.concatenate([np.zeros(len(X_lit), dtype=bool), np.ones(len(X_lab), dtype=bool)])

    summary = {
        "literature_records": int(len(df_lit)),
        "literature_papers": int(pd.Series(groups_lit).nunique()),
        "experimental_records": int(len(sorted_lab)),
        "experimental_groups": int(len(set(lab_groups))),
    }
    return X_combined, y_combined, groups_combined, is_lab_mask, record_ids_combined, summary


def train_combined_models(
    df_lit: pd.DataFrame,
    lab_records: List[Dict[str, Any]],
    output_dir: str,
    eval_report: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Train candidate RandomForest models on combined literature + verified lab records.
    Strictly preserves all target `min_samples` (80) and `min_groups` (10) gates.
    """
    X_comb, y_comb, groups_comb, _, _, ds_summary = build_combined_training_dataset(df_lit, lab_records)
    os.makedirs(output_dir, exist_ok=True)

    trained_models: Dict[str, Any] = {}
    metadata: Dict[str, Any] = {
        "total_records": int(len(X_comb)),
        "total_papers": int(pd.Series(groups_comb).nunique()),
        "dataset_summary": ds_summary,
        "feature_names": get_feature_names(),
        "model_type": "RandomForestRegressor(n_estimators=100, max_depth=8)",
        "validation_strategy": "GroupKFold by normalized DOI/title and lab batch/composition group",
        "targets": {},
    }

    eval_targets = (eval_report or {}).get("targets", {})
    for key, cfg in TARGET_CONFIGS.items():
        model, meta = train_and_evaluate_target(X_comb, groups_comb, y_comb, key, cfg)
        if key in eval_targets and isinstance(eval_targets[key], dict):
            ev_t = eval_targets[key]
            if ev_t.get("status") == "evaluated" and meta.get("status") == "trained":
                meta["comparison_vs_active"] = ev_t.get("comparison_vs_active")
                meta["comparison_vs_baseline"] = ev_t.get("comparison_vs_baseline")
        metadata["targets"][key] = meta
        if model is not None:
            trained_models[key] = model
            joblib.dump(model, os.path.join(output_dir, f"model_{key}.joblib"))

    with open(os.path.join(output_dir, "ml_metadata.json"), "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    return trained_models, metadata


def train_all_models(csv_path: str, artifacts_dir: str = ARTIFACTS_DIR) -> Dict[str, Any]:
    """
    Execute full dataset loading, feature matrix extraction, model training, and artifact serialization.
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Literature dataset not found at {csv_path}")

    df_raw = pd.read_csv(csv_path)
    X_all, _ = extract_features_from_dataframe(df_raw)
    groups_all = build_literature_groups(df_raw)

    os.makedirs(artifacts_dir, exist_ok=True)

    metadata = {
        "dataset_path": csv_path,
        "total_records": len(df_raw),
        "total_papers": int(pd.Series(groups_all).nunique()),
        "feature_names": get_feature_names(),
        "model_type": "RandomForestRegressor(n_estimators=100, max_depth=8)",
        "validation_strategy": "GroupKFold by normalized DOI/title",
        "targets": {}
    }

    for key, cfg in TARGET_CONFIGS.items():
        model, meta = train_and_evaluate_target(X_all, groups_all, df_raw, key, cfg)
        metadata["targets"][key] = meta

        if model is not None:
            model_path = os.path.join(artifacts_dir, f"model_{key}.joblib")
            joblib.dump(model, model_path)

    meta_path = os.path.join(artifacts_dir, "ml_metadata.json")
    with open(meta_path, "w") as f:
        json.dump(metadata, f, indent=2)

    return metadata

if __name__ == "__main__":
    csv_file = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "data", "literature_reference.csv"))
    res = train_all_models(csv_file)
    print("Training finished successfully. Summary:")
    print(json.dumps(res, indent=2))
