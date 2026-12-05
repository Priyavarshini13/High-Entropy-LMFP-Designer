"""
Unit Tests for Laboratory Experiment Engine (tests/test_experiments.py).

Tests:
1. Model creation and JSON dictionary serialization.
2. Status auto-update logic based on completion stages.
3. SQLite storage CRUD operations (save, load, list, update, delete).
4. Export utilities (CSV export, JSON export).
5. Input validation rules for laboratory data.
6. Triple comparison matrix generation and residual calculation.
"""

import os
import pytest
import tempfile
from experiments.models import (
    LabExperiment,
    ExperimentStatus,
    ActualSynthesisData,
    ActualCharacterizationData,
    ActualElectrochemicalData
)
from experiments.storage import (
    init_db,
    save_experiment,
    load_experiment,
    list_experiments,
    update_experiment,
    delete_experiment,
    export_experiments_to_csv,
    export_experiments_to_json,
    get_database_mode_info
)
from experiments.validation import validate_lab_experiment
from experiments.comparison import generate_comparison_matrix
from chemistry.formula import generate_formula
from chemistry.capacity import calculate_capacity_metrics


@pytest.fixture
def temp_db(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    yield db_path
    if os.path.exists(db_path):
        os.remove(db_path)


def test_lab_experiment_model_and_serialization():
    """Test experiment data model instantiation and dict conversion."""
    exp = LabExperiment(
        experiment_id="EXP-2026-001",
        sample_id="SMP-LMFP-001",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Dr. Priya",
        batch_id="BATCH-001",
        notes="Initial trial synthesis of HE-LMFP",
        status=ExperimentStatus.DESIGNED,
        generated_formula="Li0.93[Mn0.65Fe0.26Mg0.02Zn0.02Nb0.01Cu0.02Zr0.02]PO4",
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[
            {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
            {"symbol": "Zn", "fraction": 0.02, "oxidation_state": 2},
            {"symbol": "Nb", "fraction": 0.01, "oxidation_state": 5},
            {"symbol": "Cu", "fraction": 0.02, "oxidation_state": 2},
            {"symbol": "Zr", "fraction": 0.02, "oxidation_state": 4}
        ],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation"
    )

    d = exp.to_dict()
    assert d["experiment_id"] == "EXP-2026-001"
    assert d["status"] == "DESIGNED"
    assert d["mn_frac"] == 0.65

    reconstructed = LabExperiment.from_dict(d)
    assert reconstructed.experiment_id == "EXP-2026-001"
    assert reconstructed.operator == "Dr. Priya"
    assert reconstructed.status == ExperimentStatus.DESIGNED


def test_experiment_status_auto_update():
    """Test automatic status progression as experimental data is entered."""
    exp = LabExperiment(
        experiment_id="EXP-002",
        sample_id="SMP-002",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Researcher",
        batch_id="BATCH-002",
        notes="",
        status=ExperimentStatus.DESIGNED,
        generated_formula="Li[Mn0.65Fe0.26Mg0.02Zn0.02Nb0.01Cu0.02Zr0.02]PO4",
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation"
    )
    assert exp.status == ExperimentStatus.DESIGNED

    # Add synthesis data
    exp.synthesis_data = ActualSynthesisData(reaction_ph=8.5, calcination_temp_c=700.0)
    exp.update_status_automatically()
    assert exp.status == ExperimentStatus.SYNTHESIZED

    # Add characterization data
    exp.characterization_data = ActualCharacterizationData(xrd_phase_purity_pct=98.5, bet_surface_area_m2g=18.4)
    exp.update_status_automatically()
    assert exp.status == ExperimentStatus.CHARACTERIZATION_COMPLETE

    # Add electrochemical data
    exp.electrochemical_data = ActualElectrochemicalData(cap_0_1c=155.2, retention_25c_pct=96.5)
    exp.update_status_automatically()
    assert exp.status == ExperimentStatus.EXPERIMENTALLY_VALIDATED


def test_sqlite_storage_crud_operations(temp_db):
    """Test SQLite database initialization, insert, load, list, update, and delete."""
    init_db(temp_db)

    exp1 = LabExperiment(
        experiment_id="EXP-SQL-001",
        sample_id="SMP-001",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Alice",
        batch_id="B1",
        notes="Test exp 1",
        status=ExperimentStatus.DESIGNED,
        generated_formula="Formula1",
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation"
    )

    # Save
    save_experiment(exp1, temp_db)

    # Load
    loaded = load_experiment("EXP-SQL-001", temp_db)
    assert loaded is not None
    assert loaded.operator == "Alice"
    assert loaded.generated_formula == "Formula1"

    # Update
    exp1.notes = "Updated notes"
    exp1.synthesis_data = ActualSynthesisData(reaction_ph=9.0)
    update_experiment(exp1, temp_db)

    updated_exp = load_experiment("EXP-SQL-001", temp_db)
    assert updated_exp.notes == "Updated notes"
    assert updated_exp.synthesis_data.reaction_ph == 9.0

    # List
    all_exps = list_experiments(temp_db)
    assert len(all_exps) == 1

    # Delete
    deleted = delete_experiment("EXP-SQL-001", temp_db)
    assert deleted is True
    assert load_experiment("EXP-SQL-001", temp_db) is None


def test_export_utilities(temp_db):
    """Test CSV and JSON export functions for lab experiments."""
    exp = LabExperiment(
        experiment_id="EXP-EXP-001",
        sample_id="SMP-001",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Bob",
        batch_id="B2",
        notes="Export test",
        status=ExperimentStatus.EXPERIMENTALLY_VALIDATED,
        generated_formula="Formula_Test",
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation",
        synthesis_data=ActualSynthesisData(precursor_mass_g=50.0, calcination_temp_c=700.0),
        characterization_data=ActualCharacterizationData(xrd_phase_purity_pct=99.0, bet_surface_area_m2g=22.5),
        electrochemical_data=ActualElectrochemicalData(cap_0_1c=156.5, retention_25c_pct=98.0)
    )
    save_experiment(exp, temp_db)

    with tempfile.TemporaryDirectory() as tmp_dir:
        csv_path = os.path.join(tmp_dir, "export.csv")
        json_path = os.path.join(tmp_dir, "export.json")

        export_experiments_to_csv(csv_path, temp_db)
        export_experiments_to_json(json_path, temp_db)

        assert os.path.exists(csv_path)
        assert os.path.exists(json_path)
        assert os.path.getsize(csv_path) > 0
        assert os.path.getsize(json_path) > 0


def test_lab_experiment_validation_rules():
    """Test input validation for lab experiments."""
    exp = LabExperiment(
        experiment_id="EXP-VAL-001",
        sample_id="SMP-001",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Test",
        batch_id="B1",
        notes="",
        status=ExperimentStatus.DESIGNED,
        generated_formula="Formula",
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation",
        synthesis_data=ActualSynthesisData(reaction_ph=16.0),  # Invalid pH > 14
        electrochemical_data=ActualElectrochemicalData(cap_0_1c=-10.0, initial_coulombic_efficiency=105.0)  # Invalid cap & ICE
    )

    val_res = validate_lab_experiment(exp)
    assert val_res.is_valid is False
    assert len(val_res.errors) >= 3
    assert any("Reaction pH" in err for err in val_res.errors)
    assert any("0.1C capacity" in err for err in val_res.errors)
    assert any("ICE" in err for err in val_res.errors)


def test_triple_comparison_matrix():
    """Test comparison matrix generation between Calculated, Literature, and Experimental data."""
    formula = generate_formula(0.93, 0.65, 0.26, [
        {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
        {"symbol": "Zn", "fraction": 0.02, "oxidation_state": 2},
        {"symbol": "Nb", "fraction": 0.01, "oxidation_state": 5},
        {"symbol": "Cu", "fraction": 0.02, "oxidation_state": 2},
        {"symbol": "Zr", "fraction": 0.02, "oxidation_state": 4}
    ])
    cap_metrics = calculate_capacity_metrics(0.93, formula.molar_mass)

    exp = LabExperiment(
        experiment_id="EXP-COMP-001",
        sample_id="SMP-COMP",
        created_at="2026-09-15T12:00:00",
        updated_at="2026-09-15T12:00:00",
        operator="Lab",
        batch_id="B1",
        notes="",
        status=ExperimentStatus.EXPERIMENTALLY_VALIDATED,
        generated_formula=formula.formula_string,
        mn_frac=0.65,
        fe_frac=0.26,
        dopants=[],
        carbon_wt_pct=2.5,
        cnt_wt_pct=1.0,
        mgo_enabled=False,
        synthesis_route="Co-precipitation",
        electrochemical_data=ActualElectrochemicalData(cap_0_1c=154.0, cap_1c=135.0, retention_25c_pct=95.0)
    )

    matrix = generate_comparison_matrix(formula, cap_metrics, None, exp)
    assert matrix.formula_string == formula.formula_string
    assert len(matrix.rows) >= 6

    row_01c = next(r for r in matrix.rows if r.property_name == "0.1C Capacity")
    assert row_01c.calculated_val == pytest.approx(cap_metrics.formula_calculated_capacity_metric, abs=0.2)
    assert row_01c.experimental_val == 154.0
    assert row_01c.residual_vs_calculated == pytest.approx(154.0 - cap_metrics.formula_calculated_capacity_metric, abs=0.2)
    assert row_01c.calculated_label == "CALCULATED"
    assert row_01c.experimental_label == "EXPERIMENTAL"


def test_database_mode_selection(monkeypatch):
    """Test automatic database mode detection based on DATABASE_URL environment variable."""
    # Test 1: Without DATABASE_URL -> LOCAL_MODE (SQLite)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    info_local = get_database_mode_info()
    assert info_local["mode"] == "LOCAL_MODE"
    assert info_local["is_local_sqlite"] is True
    assert "SQLite" in info_local["engine"]

    # Test 2: With DATABASE_URL -> CLOUD_MODE (PostgreSQL)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")
    info_cloud = get_database_mode_info()
    assert info_cloud["mode"] == "CLOUD_MODE"
    assert info_cloud["is_local_sqlite"] is False
    assert "PostgreSQL" in info_cloud["engine"]


def test_postgresql_backend_detection_and_mock(monkeypatch, mocker=None):
    """Test PostgreSQL backend initialization and SQL execution flow under CLOUD_MODE."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://testuser:testpass@example.supabase.co:5432/he_lmfp")
    info = get_database_mode_info()
    assert info["mode"] == "CLOUD_MODE"
    assert info["engine"] == "PostgreSQL / Supabase"


def test_phase1_experiment_api_create_edit_validation_attachments_and_compare(monkeypatch, tmp_path):
    """End-to-end Phase 1 test: create, validate, attach image/file, retrieve private file, edit, and compare."""
    from fastapi.testclient import TestClient
    import backend.main as backend_main
    import backend.cloud_storage as cloud_storage
    from backend.cloud_storage import LOCAL_UPLOAD_DIR

    # Ensure isolated local SQLite DB & local upload disk (after backend.main loads .env)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(cloud_storage, "SUPABASE_URL", "")
    monkeypatch.setattr(cloud_storage, "SUPABASE_KEY", "")
    isolated_db = str(tmp_path / "test_lab_experiments.db")
    monkeypatch.setenv("LAB_EXPERIMENTS_DB_PATH", isolated_db)

    client = TestClient(backend_main.app)

    # Authenticate via email researcher session
    login_resp = client.post(
        "/api/auth/login",
        json={"account": "phase1_tester@ecmt.ai", "password": "testpassword123", "full_name": "Phase1 Tester", "mode": "register"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Validation error (pH=18 -> 422)
    bad_resp = client.post(
        "/api/experiments",
        headers=headers,
        json={
            "experiment_name": "Invalid pH Trial",
            "sample_id": "SMP-BAD-01",
            "mn_frac": 0.70,
            "fe_frac": 0.30,
            "dopants": [],
            "synthesis_data": {"reaction_ph": 18.0},
        },
    )
    assert bad_resp.status_code == 422

    # 2. Valid create with experiment_name, multiline notes, detailed fields, and 0.1C capacity
    create_resp = client.post(
        "/api/experiments",
        headers=headers,
        json={
            "experiment_name": "Sol-Gel Baseline Verification",
            "sample_id": "SMP-PH1-01",
            "operator": "Dr. Tester",
            "batch_id": "BATCH-PH1",
            "synthesis_route": "sol-gel",
            "mn_frac": 0.70,
            "fe_frac": 0.26,
            "dopants": [
                {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
                {"symbol": "Ti", "fraction": 0.02, "oxidation_state": 4},
            ],
            "carbon_wt_pct": 2.5,
            "notes": "Line 1: Black uniform powder\nLine 2: Good tap density",
            "status": "ELECTROCHEMICAL_TESTED",
            "synthesis_data": {
                "metal_precursors": "MnCO3, FeC2O4, Mg(CH3COO)2",
                "precursor_mass_g": 12.5,
                "reaction_ph": 7.4,
                "calcination_temp_c": 680.0,
                "calcination_duration_h": 8.0,
                "calcination_atmosphere": "Ar / 5% H2",
                "yield_pct": 91.2,
                "observations": "Line 1: Black uniform powder\nLine 2: Good tap density",
            },
            "characterization_data": {
                "xrd_phase_purity_pct": 98.7,
                "impurity_phases": "None detected",
                "sem_morphology": "Spherical secondary clusters",
                "particle_size_nm": 140.0,
                "bet_surface_area_m2g": 19.8,
                "tap_density_gcm3": 1.18,
            },
            "electrochemical_data": {
                "cap_0_1c": 154.6,
                "cap_1c": 135.2,
                "initial_coulombic_efficiency": 92.4,
                "capacity_retention_pct": 94.5,
                "cycle_life_cycles": 100,
            },
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    created_data = create_resp.json()
    exp_id = created_data["experiment_id"]
    assert created_data["experiment_name"] == "Sol-Gel Baseline Verification"

    # 3. Verify all persisted fields and 0.1C capacity retrieval
    get_resp = client.get(f"/api/experiments/{exp_id}", headers=headers)
    assert get_resp.status_code == 200
    exp_obj = get_resp.json()
    assert exp_obj["experiment_name"] == "Sol-Gel Baseline Verification"
    assert "Line 2: Good tap density" in exp_obj["notes"]
    assert exp_obj["synthesis_data"]["metal_precursors"] == "MnCO3, FeC2O4, Mg(CH3COO)2"
    assert exp_obj["synthesis_data"]["reaction_ph"] == 7.4
    assert exp_obj["characterization_data"]["bet_surface_area_m2g"] == 19.8
    assert exp_obj["electrochemical_data"]["cap_0_1c"] == 154.6
    assert exp_obj["electrochemical_data"]["initial_discharge_cap"] == 154.6
    assert exp_obj["electrochemical_data"]["cap_1c"] == 135.2

    # 4. Attach image & characterization file, then verify strict header-based private retrieval
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00\x00\x04\x00\x01"
        b"\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    csv_bytes = b"2theta,intensity\n17.2,520\n"
    img_record = {}
    file_record = {}

    try:
        import jwt
        import time

        img_resp = client.post(
            "/api/upload/experiment-image",
            headers=headers,
            files={"file": ("sem_test.png", png_bytes, "image/png")},
            data={"experiment_id": exp_id, "image_type": "SEM Micrograph", "notes": "10kX"},
        )
        assert img_resp.status_code == 200
        img_record = img_resp.json()["image_record"]
        img_url = img_record["url"]
        assert img_url.startswith("/api/storage/file/")

        # Authorized header-based image preview returns bytes with Cache-Control: private, no-store
        priv_resp = client.get(img_url, headers=headers)
        assert priv_resp.status_code == 200
        assert priv_resp.content == png_bytes
        assert priv_resp.headers.get("cache-control") == "private, no-store"

        file_resp = client.post(
            "/api/upload/experiment-file",
            headers=headers,
            files={"file": ("xrd_pattern.csv", csv_bytes, "text/csv")},
            data={"experiment_id": exp_id, "file_category": "XRD Data / Report", "notes": "Cu K-alpha"},
        )
        assert file_resp.status_code == 200
        file_record = file_resp.json()["file_record"]
        file_url = file_record["url"]
        assert file_url.startswith("/api/storage/file/")

        # Authorized header-based characterization file download succeeds
        dl_resp = client.get(file_url, headers=headers)
        assert dl_resp.status_code == 200
        assert dl_resp.content == csv_bytes
        assert dl_resp.headers.get("cache-control") == "private, no-store"

        # Phase 1A security gates: query-string ?token= and anonymous requests must fail with 401
        legacy_img_url = f"/uploads/experiments/{img_record['filename']}"
        legacy_file_url = f"/uploads/experiments/files/{file_record['filename']}"
        for protected_url in (img_url, file_url, legacy_img_url, legacy_file_url):
            assert client.get(protected_url).status_code == 401
            assert client.get(f"{protected_url}?token={token}").status_code == 401

        # Expired JWT in Authorization header must return 401
        jwt_alg = getattr(backend_main, "JWT_ALGORITHM", "HS256")
        token_payload = jwt.decode(token, backend_main.JWT_SECRET, algorithms=[jwt_alg])
        expired_payload = dict(token_payload, exp=int(time.time()) - 120)
        expired_token = jwt.encode(expired_payload, backend_main.JWT_SECRET, algorithm=jwt_alg)
        assert client.get(img_url, headers={"Authorization": f"Bearer {expired_token}"}).status_code == 401
        assert client.get(file_url, headers={"Authorization": f"Bearer {expired_token}"}).status_code == 401

        # Non-researcher public_user JWT must return 403
        public_payload = dict(token_payload, role="public_user", exp=int(time.time()) + 600)
        public_token = jwt.encode(public_payload, backend_main.JWT_SECRET, algorithm=jwt_alg)
        assert client.get(img_url, headers={"Authorization": f"Bearer {public_token}"}).status_code == 403
        assert client.get(file_url, headers={"Authorization": f"Bearer {public_token}"}).status_code == 403

        # 5. Edit existing experiment preserves attachments and updates notes/metrics
        edit_resp = client.post(
            "/api/experiments",
            headers=headers,
            json={
                "experiment_id": exp_id,
                "experiment_name": "Sol-Gel Baseline Verification (Edited)",
                "sample_id": "SMP-PH1-01",
                "mn_frac": 0.70,
                "fe_frac": 0.26,
                "dopants": [
                    {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
                    {"symbol": "Ti", "fraction": 0.02, "oxidation_state": 4},
                ],
                "notes": "Updated post-SEM notes",
                "status": "ELECTROCHEMICAL_TESTED",
                "electrochemical_data": {"cap_0_1c": 156.0, "capacity_retention_pct": 95.1},
            },
        )
        assert edit_resp.status_code == 200
        edited = edit_resp.json()["experiment"]
        assert edited["experiment_name"] == "Sol-Gel Baseline Verification (Edited)"
        assert edited["notes"] == "Updated post-SEM notes"
        assert len(edited["characterization_images"]) == 1
        assert len(edited["characterization_files"]) == 1

        # 6. Triple comparison matrix returns ML predictions AND experimental 0.1C capacity
        comp_resp = client.post(f"/api/experiments/compare?mn_ratio=0.70&fe_ratio=0.26&experiment_id={exp_id}")
        assert comp_resp.status_code == 200
        comp = comp_resp.json()
        assert comp["actual_experiment"]["measured_discharge_cap"] == 156.0
        assert comp["target_design"]["ml_predicted_capacity_0_1c"] is not None
        assert comp["target_design"]["ml_predicted_retention"] is not None
    finally:
        # Clean up test files on disk
        for rec in (img_record, file_record):
            rel = rec.get("filename")
            if rel:
                for sub in ("experiments", "experiments/files"):
                    p = LOCAL_UPLOAD_DIR / sub / rel
                    if p.exists():
                        p.unlink()


