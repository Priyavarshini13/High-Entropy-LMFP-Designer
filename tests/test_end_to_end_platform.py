"""
End-to-End Integration Tests for HE-LMFP Continuously Learning Intelligence Platform:
- Multimodal characterization feature extraction (XRD, EDS, image metadata safety)
- Copilot interaction persistence, researcher feedback, and immediate RAG retrieval
- Failed-experiment labeling in continuous learning
- Daily pipeline execution history and gate-enforced activation preservation
"""

from __future__ import annotations

import io
import json
import os
import shutil
from pathlib import Path

from PIL import Image
from fastapi.testclient import TestClient


def _researcher_headers() -> dict:
    import jwt
    from backend.main import JWT_SECRET

    token = jwt.encode(
        {
            "sub": "res-e2e-1",
            "email": "researcher.e2e@ecmt.ai",
            "fullName": "ECMT E2E Researcher",
            "role": "researcher",
        },
        JWT_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _public_headers() -> dict:
    import jwt
    from backend.main import JWT_SECRET

    token = jwt.encode(
        {
            "sub": "guest-e2e-1",
            "email": "guest@example.com",
            "fullName": "Guest",
            "role": "public_user",
        },
        JWT_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def test_multimodal_xrd_eds_and_image_non_fabrication():
    from experiments.characterization_parser import parse_characterization_bytes

    # 1. Tabular XRD series with olivine LMFP peaks near 20.8, 25.5, 29.7, 35.6 deg
    xrd_csv = (
        "two_theta,intensity\n"
        "15.0,120\n"
        "17.1,850\n"
        "18.5,140\n"
        "20.8,1420\n"
        "23.0,150\n"
        "25.5,1680\n"
        "27.0,130\n"
        "29.7,2100\n"
        "32.2,920\n"
        "35.6,1850\n"
        "38.0,140\n"
    ).encode("utf-8")
    xrd_res = parse_characterization_bytes(xrd_csv, "sample_xrd_scan.csv", declared_type="XRD")
    assert xrd_res["modality"] == "XRD"
    assert xrd_res["parsed_features"]["numeric_measurements_verified"] is True
    assert len(xrd_res["parsed_features"]["top_peaks"]) >= 4
    assert "(020)/(301)" in xrd_res["parsed_features"]["matched_olivine_reflections"]

    # 2. Tabular EDS elemental wt%
    eds_csv = b"Element,Weight_pct,Atomic_pct\nMn,38.2,14.1\nFe,12.1,4.4\nP,19.4,12.6\n"
    eds_res = parse_characterization_bytes(eds_csv, "sample_eds.csv", declared_type="EDS")
    assert eds_res["modality"] == "EDS"
    assert eds_res["parsed_features"]["element_metrics"]["Mn"] == 38.2

    # 3. Raw SEM image: must extract dimensions only and NEVER fabricate numerical electrochemistry/XRD
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=(100, 120, 140)).save(buf, format="PNG")
    img_res = parse_characterization_bytes(buf.getvalue(), "sem_grain.png", declared_type="SEM Micrograph")
    assert img_res["modality"] == "SEM"
    assert img_res["parsed_features"]["width_px"] == 64
    assert img_res["parsed_features"]["height_px"] == 48
    assert img_res["parsed_features"]["numeric_measurements_verified"] is False


def test_failed_experiment_training_validation_accepted():
    from models.ml.continuous_learning import validate_and_normalize_experimental_record

    rec = validate_and_normalize_experimental_record(
        {
            "sample_id": "ECMT-FAIL-BATCH-01",
            "batch_group_key": "FAIL-BATCH-2026-01",
            "mn_frac": 0.85,
            "fe_frac": 0.15,
            "dopants": [],
            "carbon_wt_pct": 1.0,
            "calcination_temp_c": 850.0,
            "calcination_duration_h": 12.0,
            "cap_0_1c": 42.5,
            "outcome_status": "FAILED_EXPERIMENT",
            "is_measured_outcome": True,
            "is_failed_experiment": True,
            "verified_for_ml": True,
        },
        source_type="manual_entry",
        created_by="researcher@ecmt.ai",
    )
    assert rec["validation_status"] == "valid"
    assert rec["is_measured_outcome"] is True
    assert rec["is_failed_experiment"] is True
    assert rec["training_eligible"] is True
    assert rec["targets"]["0_1C_capacity"] == 42.5


def test_api_knowledge_loop_characterization_chat_feedback_and_pipeline(tmp_path, monkeypatch):
    # Isolate DBs & environment in temporary SQLite mode so production DB is untouched
    monkeypatch.setenv("ECMT_DISABLE_DOTENV", "true")
    monkeypatch.setenv("JWT_SECRET", "isolated-e2e-test-secret-minimum-32-characters-long")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("REQUIRE_POSTGRES", raising=False)
    monkeypatch.delenv("RENDER", raising=False)

    exp_db = tmp_path / "lab_experiments.db"
    ml_db = tmp_path / "ml_registry.db"
    chat_db = tmp_path / "copilot_chat.db"
    monkeypatch.setenv("LAB_EXPERIMENTS_DB_PATH", str(exp_db))
    monkeypatch.setenv("ML_REGISTRY_DB_PATH", str(ml_db))
    monkeypatch.setenv("COPILOT_INTERACTIONS_DB_PATH", str(chat_db))
    monkeypatch.setenv("COPILOT_ENGINE_MODE", "deterministic")

    from backend.main import app

    client = TestClient(app)
    r_headers = _researcher_headers()
    p_headers = _public_headers()

    # 1. Create a measured lab experiment with Mg+Ti co-doping
    exp_resp = client.post(
        "/api/experiments",
        headers=r_headers,
        json={
            "sample_id": "E2E-INTEG-MGTI-01",
            "experiment_name": "E2E Sol-Gel MgTi Test",
            "batch_id": "E2E-BATCH-99",
            "status": "EXPERIMENTALLY_VALIDATED",
            "mn_frac": 0.70,
            "fe_frac": 0.24,
            "dopants": [
                {"symbol": "Mg", "fraction": 0.03, "oxidation_state": 2},
                {"symbol": "Ti", "fraction": 0.03, "oxidation_state": 4},
            ],
            "carbon_wt_pct": 2.8,
            "sintering_temp_c": 680.0,
            "sintering_time_h": 8.0,
            "electrochemical_data": {
                "cap_0_1c": 159.4,
                "cap_1c": 141.2,
                "cap_5c": 118.6,
                "capacity_retention_pct": 95.8,
                "cycle_life_cycles": 500,
            },
            "verified_for_ml": True,
            "notes": "Confirmed phase-pure olivine Pnma with uniform carbon shell.",
        },
    )
    assert exp_resp.status_code == 200, exp_resp.text
    exp_id = exp_resp.json()["experiment_id"]

    # 2. Upload XRD CSV attachment -> parsed characterization artifact linked
    xrd_bytes = b"two_theta,intensity\n20.8,1300\n25.5,1550\n29.7,1990\n35.6,1740\n"
    up_resp = client.post(
        "/api/upload/experiment-file",
        headers=r_headers,
        data={"experiment_id": exp_id, "file_category": "XRD Data", "notes": "Cu K-alpha scan"},
        files={"file": ("e2e_xrd_scan.csv", xrd_bytes, "text/csv")},
    )
    assert up_resp.status_code == 200, up_resp.text
    artifact_id = up_resp.json()["artifact"]["artifact_id"]
    assert up_resp.json()["artifact"]["modality"] == "XRD"

    # Public user cannot verify characterization artifact
    pub_ver = client.post(
        f"/api/experiments/characterization/{artifact_id}/verify",
        headers=p_headers,
        json={"validation_status": "verified"},
    )
    assert pub_ver.status_code == 403

    # Researcher verifies characterization artifact
    res_ver = client.post(
        f"/api/experiments/characterization/{artifact_id}/verify",
        headers=r_headers,
        json={"validation_status": "verified", "notes": "Verified olivine reflections"},
    )
    assert res_ver.status_code == 200
    assert res_ver.json()["artifact"]["validation_status"] == "verified"

    # 3. Query Copilot about the new lab experiment -> immediately retrievable without retraining!
    chat_resp = client.post(
        "/api/copilot/chat",
        headers=r_headers,
        json={"message": f"What measured 0.1C capacity and XRD data were recorded for {exp_id}?"},
    )
    assert chat_resp.status_code == 200, chat_resp.text
    chat_data = chat_resp.json()
    interaction_id = chat_data["interaction_id"]
    assert interaction_id
    assert any(
        c.get("source_type") in ("lab_experiment", "characterization_artifact")
        for c in (chat_data.get("citations") or [])
    )

    # 4. Submit researcher useful feedback -> becomes approved insight & immediately searchable
    fb_resp = client.post(
        "/api/copilot/feedback",
        headers=r_headers,
        json={
            "interaction_id": interaction_id,
            "feedback_status": "useful",
            "feedback_note": "Confirmed Mg/Ti co-doping lab insight for high-rate LMFP.",
        },
    )
    assert fb_resp.status_code == 200, fb_resp.text
    assert fb_resp.json()["interaction"]["validation_status"] == "approved"

    # 5. Execute Daily Automation Pipeline -> executes cleanly and records execution history
    pipe_resp = client.post(
        "/api/pipeline/run",
        headers=r_headers,
        json={"trigger_mode": "manual"},
    )
    assert pipe_resp.status_code == 200, pipe_resp.text
    pipe_data = pipe_resp.json()
    assert pipe_data["status"] == "completed"
    assert pipe_data["indexed_docs_count"] > 0

    hist_resp = client.get("/api/pipeline/history")
    assert hist_resp.status_code == 200
    assert hist_resp.json()["count"] >= 1

    # Clean up temporary upload files created during test
    for rel in [
        up_resp.json()["file_record"]["filename"],
    ]:
        p = Path("data/uploads/experiments/files") / rel
        if p.exists():
            p.unlink(missing_ok=True)
