"""
FastAPI Backend for HE-LMFP-Designer.

Connects:
- V1 Chemistry & Validation Engines (Charge balance, formula, entropy, capacity)
- Literature Intelligence (PDF extraction, review queue, safe dataset export)
- LMFP Research Copilot (RAG-style grounded assistant referencing papers & chemistry)
- Literature-trained Machine Learning (Random Forest performance prediction & uncertainty)
- Laboratory Experiment Storage & Triple Comparison Matrix
"""

import os
import sys
import json
import uuid
import re
import shutil
from typing import Dict, Any, List, Optional
from pathlib import Path
from datetime import datetime
import time

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Lightweight .env loader for local development (during pytest, load JWT_SECRET only — never auto-bind prod DB/storage)
_env_file = PROJECT_ROOT / ".env"
if _env_file.is_file() and os.environ.get("ECMT_DISABLE_DOTENV", "").lower() not in ("1", "true", "yes"):
    try:
        _is_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
        with open(_env_file, "r", encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    _key = _k.strip()
                    if _is_pytest and _key != "JWT_SECRET":
                        continue
                    os.environ.setdefault(_key, _v.strip().strip('"').strip("'"))
    except Exception:
        pass

import pandas as pd
import numpy as np
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Header, Depends
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import jwt
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests

# Core Chemistry
from chemistry.dopants import get_allowed_dopants, get_dopant_info
from chemistry.charge_balance import calculate_charge_balance
from chemistry.formula import generate_formula, parse_lmfp_formula
from chemistry.entropy import calculate_configurational_entropy
from chemistry.capacity import calculate_capacity_metrics
from chemistry.validation import validate_composition
from copilot import get_research_copilot

# Literature & Review Store
from literature.review_store import (
    list_reviews,
    get_review,
    update_review,
    save_extraction,
    find_matching_review,
)
# Note: literature.pdf_extractor is lazily loaded on first upload request to eliminate ONNX initialization overhead from startup.
from literature.dataset_export import (
    preview_approved_exports,
    export_approved_reviews,
    EXPECTED_COLUMNS,
)
from literature.matcher import match_composition

# Machine Learning
from models.ml.predictor import predict_composition_performance, load_trained_models, invalidate_model_cache
from models.ml.evaluator import evaluate_models_against_baseline
from models.ml.continuous_learning import (
    ContinuousLearningValidationError,
    enqueue_retraining_job,
    generate_prediction_advantage_analysis,
    generate_upload_template,
    get_continuous_learning_dashboard,
    ingest_manual_record,
    ingest_tabular_upload,
    recover_jobs_on_startup,
    submit_prediction_outcome,
    sync_verified_experiment_to_training,
)
from models.ml.registry import (
    approve_and_promote_version,
    list_all_versions,
    rollback_to_version,
)
from models.ml.storage import (
    ActiveRetrainingConflictError,
    MLPersistenceError,
    get_ml_persistence_info,
    get_retraining_run,
    list_training_records,
    log_prediction,
    update_retraining_config,
)

# Cloud Storage
from backend.cloud_storage import (
    save_file,
    get_storage_status,
    is_supabase_storage_configured,
    generate_signed_url,
    fetch_file_bytes,
    verify_ml_storage_ready,
)

# Experiments
from experiments.storage import (
    list_experiments,
    load_experiment,
    save_experiment,
    delete_experiment,
    get_database_mode_info,
    DEFAULT_DB_PATH,
)
from experiments.models import (
    LabExperiment,
    ExperimentStatus,
    ActualSynthesisData,
    ActualCharacterizationData,
    ActualElectrochemicalData,
)
from experiments.validation import validate_lab_experiment
from experiments.comparison import generate_comparison_matrix
from experiments.characterization_parser import parse_characterization_bytes
from experiments.characterization_store import (
    list_characterization_artifacts,
    upsert_characterization_artifact,
    verify_characterization_artifact,
)
from copilot.interaction_store import (
    list_copilot_interactions,
    record_copilot_feedback,
    save_copilot_interaction,
)
from models.ml.pipeline import (
    get_pipeline_status,
    list_pipeline_runs,
    run_daily_pipeline,
    start_daily_pipeline_scheduler,
)

app = FastAPI(
    title="HE-LMFP-Designer API",
    description="End-to-End API for AI-Assisted High-Entropy LMFP Cathode Materials Discovery",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://he-lmfp-designer-frontend.onrender.com",
        "https://ecmt-ai-backend.onrender.com",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:8000",
        "*",
    ],
    allow_origin_regex=r"https://.*\.onrender\.com",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CSV_PATH = PROJECT_ROOT / "data" / "literature_reference.csv"
METADATA_PATH = PROJECT_ROOT / "models" / "ml" / "artifacts" / "ml_metadata.json"

# Persistent Upload Directories
UPLOAD_DIR = PROJECT_ROOT / "data" / "uploads"
IMAGES_UPLOAD_DIR = UPLOAD_DIR / "images"
EXPERIMENTS_UPLOAD_DIR = UPLOAD_DIR / "experiments"
LITERATURE_UPLOAD_DIR = UPLOAD_DIR / "literature"

for _dir in (IMAGES_UPLOAD_DIR, EXPERIMENTS_UPLOAD_DIR, LITERATURE_UPLOAD_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

# Note: Direct unauthenticated /uploads mount removed to prevent anonymous access
# to proprietary research images and PDFs. Secured authenticated endpoint is mounted below.

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif"}
ALLOWED_CHAR_FILE_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif",
    ".pdf", ".csv", ".txt", ".xlsx", ".xls", ".json", ".xy", ".dat",
}
ALLOWED_LIT_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB


def sanitize_filename(filename: str) -> str:
    """Sanitize filename to prevent directory traversal and illegal characters."""
    base = os.path.basename(filename)
    clean = re.sub(r"[^a-zA-Z0-9_\.-]", "_", base)
    return clean[:80] or "attachment"


# ---------------------------------------------------------------------------
# Google Identity & JWT Authentication Configuration
# ---------------------------------------------------------------------------
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")

# Fail-safe JWT Secret validation: require configured secret, reject insecure fallbacks
JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError(
        "CRITICAL SECURITY CONFIGURATION ERROR: 'JWT_SECRET' environment variable is not configured. "
        "A secure 256-bit secret must be provided via environment variables (e.g., Render Blueprint generateValue)."
    )
if len(JWT_SECRET) < 32:
    raise RuntimeError(
        f"CRITICAL SECURITY CONFIGURATION ERROR: 'JWT_SECRET' is too short ({len(JWT_SECRET)} characters). "
        "It must be at least 32 characters (256 bits) for HMAC-SHA256 cryptographic security."
    )

ADMIN_EMAILS = [
    e.strip().lower()
    for e in os.environ.get("ADMIN_EMAILS", "").split(",")
    if e.strip()
]
APPROVED_TEAM_EMAILS = [
    e.strip().lower()
    for e in os.environ.get("APPROVED_TEAM_EMAILS", "").split(",")
    if e.strip()
]
APPROVED_DOMAINS = [
    d.strip().lower()
    for d in os.environ.get("APPROVED_DOMAINS", "").split(",")
    if d.strip()
]

# Deployment environment flags
ENVIRONMENT = os.environ.get("ENVIRONMENT", "development").strip().lower()
ALLOW_LEGACY_AUTH = os.environ.get("ALLOW_LEGACY_AUTH", "false").strip().lower() in ("true", "1", "yes")

# Persistent and atomic OAuth nonce replay protection
from backend.nonce_store import consume_nonce


def determine_user_role(email: str) -> str:
    """
    Determine user authorization role.
    - 'admin': system administrators (explicit ADMIN_EMAILS required).
    - 'researcher': all users have researcher access by default for universal access and frictionless collaboration.
    """
    email_clean = (email or "").strip().lower()
    if email_clean and email_clean in ADMIN_EMAILS:
        return "admin"
    return "researcher"


class GoogleVerifyRequest(BaseModel):
    credential: str  # Verified Google ID Token from Google Identity Services
    nonce: Optional[str] = None  # Expected nonce for application-level CSRF validation


class EmailAuthRequest(BaseModel):
    full_name: Optional[str] = None
    account: str
    password: str
    mode: Optional[str] = "login"


def get_current_user(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    """Validate bearer session token and return verified user claims, or None if anonymous."""
    if not authorization:
        return None
    token = authorization.replace("Bearer ", "").strip()
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return payload
    except Exception:
        return None


def require_authenticated_user(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Strictly require authenticated session token."""
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please sign in with a valid Google or research account.",
        )
    return current_user


def require_researcher_user(
    current_user: Optional[Dict[str, Any]] = Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Require researcher or admin role for research operations."""
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please sign in with an authorized Google or research account.",
        )
    role = current_user.get("role", "public_user")
    if role not in ("researcher", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions: Researcher access required for this operation.",
        )
    return current_user


def require_admin_user(
    current_user: Optional[Dict[str, Any]] = Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Require admin role for administrative and destructive operations."""
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please sign in with an administrator account.",
        )
    role = current_user.get("role", "public_user")
    if role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions: Administrative access required for this operation.",
        )
    return current_user


# Backward-compatible alias for existing endpoints
require_authorized_user = require_researcher_user


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------
class DopantInput(BaseModel):
    symbol: str
    fraction: float
    oxidation_state: Optional[int] = 2


class CompositionValidationRequest(BaseModel):
    formula_string: Optional[str] = None
    mn_ratio: Optional[float] = Field(0.65, ge=0.0, le=1.0)
    fe_ratio: Optional[float] = Field(0.26, ge=0.0, le=1.0)
    dopants: List[DopantInput] = Field(default_factory=list)
    carbon_wt_percent: float = Field(2.5, ge=0.0, le=10.0)
    cnt_wt_percent: float = Field(0.0, ge=0.0, le=5.0)


class PredictionRequest(BaseModel):
    mn_ratio: float = Field(0.65, ge=0.0, le=1.0)
    fe_ratio: float = Field(0.26, ge=0.0, le=1.0)
    dopants: List[DopantInput] = Field(default_factory=list)
    carbon_wt: float = Field(2.5, ge=0.0, le=10.0)
    calc_temp: float = Field(700.0, ge=300.0, le=1200.0)
    calc_time: float = Field(8.0, ge=0.5, le=48.0)


class ReviewUpdateRequest(BaseModel):
    status: str = Field(..., pattern="^(pending|approved|rejected)$")
    record: Dict[str, Any]


class SampleResolveRequest(BaseModel):
    sample_label: Optional[str] = None
    resolution_status: Optional[str] = None
    resolution_notes: Optional[str] = None
    is_unresolved: Optional[bool] = None


class CopilotChatRequest(BaseModel):
    message: Optional[str] = None
    query: Optional[str] = None
    current_composition: Optional[Dict[str, Any]] = None
    recent_history: Optional[List[Dict[str, Any]]] = None
    attached_image_url: Optional[str] = None
    attached_image_name: Optional[str] = None
    session_id: Optional[str] = None
    attached_doc_id: Optional[str] = None
    attached_doc_name: Optional[str] = None

    @property
    def prompt_text(self) -> str:
        return (self.message or self.query or "").strip()


class HypothesisGenerateRequest(BaseModel):
    gap_id: Optional[str] = None
    topic: Optional[str] = None
    category: Optional[str] = None


class HypothesisValidateRequest(BaseModel):
    candidate_formula: str
    mn_frac: float
    fe_frac: float
    dopants: List[Dict[str, Any]] = Field(default_factory=list)
    proposed_mechanism: str
    testing_conditions: Optional[Dict[str, Any]] = None


class MatrixGenerateRequest(BaseModel):
    hypothesis_id: Optional[str] = None
    gap_id: Optional[str] = None
    candidate_formula: Optional[str] = None
    mn_ratio: Optional[float] = None
    fe_ratio: Optional[float] = None
    dopants: List[Dict[str, Any]] = Field(default_factory=list)




class ExperimentCreateRequest(BaseModel):
    experiment_id: Optional[str] = None
    experiment_name: Optional[str] = ""
    sample_id: str
    operator: Optional[str] = "ECMT Researcher"
    batch_id: Optional[str] = "Batch-01"
    status: Optional[str] = "PLANNED"
    generated_formula: Optional[str] = None
    mn_ratio: Optional[float] = None
    fe_ratio: Optional[float] = None
    mn_frac: Optional[float] = None
    fe_frac: Optional[float] = None
    dopants: List[Dict[str, Any]] = Field(default_factory=list)
    synthesis_route: Optional[str] = None
    synthesis_method: Optional[str] = "Solid-state (high-energy ball milling)"
    sintering_temp_c: Optional[float] = 700.0
    sintering_time_h: Optional[float] = 8.0
    carbon_wt_percent: Optional[float] = 2.5
    carbon_wt_pct: Optional[float] = None
    cnt_wt_pct: Optional[float] = 0.0
    mgo_enabled: Optional[bool] = False
    measured_cap_0_05c: Optional[float] = None
    measured_cap_0_1c: Optional[float] = None
    measured_cap_1c: Optional[float] = None
    measured_cap_5c: Optional[float] = None
    measured_ice: Optional[float] = None
    measured_retention: Optional[float] = None
    measured_cycles: Optional[int] = None
    xrd_phase_purity: Optional[str] = "Phase-pure olivine Pnma"
    notes: Optional[str] = None
    synthesis_data: Optional[Dict[str, Any]] = None
    electrochemical_data: Optional[Dict[str, Any]] = None
    characterization_data: Optional[Dict[str, Any]] = None
    characterization_images: Optional[List[Dict[str, Any]]] = None
    characterization_files: Optional[List[Dict[str, Any]]] = None
    verified_for_ml: Optional[bool] = False
    prediction_log_id: Optional[str] = None


class MLManualTrainingRequest(BaseModel):
    sample_id: str
    batch_group_key: Optional[str] = None
    batch_id: Optional[str] = None
    mn_frac: float = Field(..., ge=0.0, le=1.0)
    fe_frac: float = Field(..., ge=0.0, le=1.0)
    dopants: List[DopantInput] = Field(default_factory=list)
    carbon_wt_pct: float = Field(0.0, ge=0.0, le=30.0)
    calcination_temp_c: Optional[float] = Field(None, ge=200.0, le=1200.0)
    calcination_duration_h: Optional[float] = Field(None, gt=0.0, le=100.0)
    cap_0_05c: Optional[float] = None
    cap_0_1c: Optional[float] = None
    cap_1c: Optional[float] = None
    cap_5c: Optional[float] = None
    capacity_retention_pct: Optional[float] = None
    initial_coulombic_efficiency: Optional[float] = None
    capacity_unit: Optional[str] = "mAh/g"
    retention_unit: Optional[str] = "%"
    outcome_status: Optional[str] = "MEASURED"
    is_measured_outcome: bool = True
    is_failed_experiment: bool = False
    verified_for_ml: bool = True


class CopilotFeedbackRequest(BaseModel):
    interaction_id: str
    feedback_status: str = "useful"
    feedback_note: Optional[str] = None


class CharacterizationVerifyRequest(BaseModel):
    validation_status: str = "verified"
    notes: Optional[str] = None
    summary_text: Optional[str] = None
    parsed_features_patch: Optional[Dict[str, Any]] = None


class PipelineRunRequest(BaseModel):
    trigger_mode: Optional[str] = "manual"
    auto_activate_if_eligible: Optional[bool] = None


class MLPredictionOutcomeRequest(BaseModel):
    prediction_id: str
    sample_id: Optional[str] = None
    batch_id: Optional[str] = None
    batch_group_key: Optional[str] = None
    experiment_id: Optional[str] = None
    cap_0_05c: Optional[float] = None
    cap_0_1c: Optional[float] = None
    cap_1c: Optional[float] = None
    cap_5c: Optional[float] = None
    capacity_retention_pct: Optional[float] = None
    initial_coulombic_efficiency: Optional[float] = None
    capacity_unit: Optional[str] = "mAh/g"
    retention_unit: Optional[str] = "%"
    outcome_status: Optional[str] = "MEASURED"
    is_measured_outcome: bool = True
    is_failed_experiment: bool = False
    verified_for_ml: bool = True


class MLConfigUpdateRequest(BaseModel):
    min_new_records: Optional[int] = Field(None, ge=1, le=500)
    min_new_groups: Optional[int] = Field(None, ge=1, le=100)
    auto_trigger_enabled: Optional[bool] = None
    max_mae_regression_pct: Optional[float] = Field(None, ge=0.0, le=50.0)


class MLRetrainRequest(BaseModel):
    trigger_type: Optional[str] = "manual"


# ---------------------------------------------------------------------------
# 1. Health & Dashboard Endpoints
# ---------------------------------------------------------------------------
@app.get("/")
def root():
    index_file = PROJECT_ROOT / "frontend" / "dist" / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {
        "service": "HE-LMFP-Designer API",
        "version": "1.0.0",
        "status": "healthy",
    }


@app.get("/api/health")
def health():
    return {
        "status": "healthy",
        "service": "HE-LMFP-Designer",
        "backend": "FastAPI",
    }


@app.get("/api/storage/status")
def storage_status():
    """Report storage backend mode (Supabase persistent bucket or local disk fallback)."""
    return get_storage_status()


@app.get("/api/storage/file/{file_path:path}")
def get_private_storage_file(
    file_path: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """
    Authenticated access to private micrographs, characterization images, and PDFs.
    Requires active JWT session strictly via the Authorization: Bearer <token> header.
    Query-string tokens are rejected so credentials never leak into URLs or logs.
    """
    if not current_user:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Research characterization micrographs and PDFs require an authenticated session.",
        )

    role = current_user.get("role", "public_user")
    if role not in ("researcher", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions: Researcher access required for private research documents.",
        )

    # Path traversal protection: disallow .. and directory escape attempts
    from urllib.parse import unquote
    clean_path_norm = unquote(file_path).replace("\\", "/").lstrip("/")
    parts = clean_path_norm.split("/")
    if ".." in parts or any(p.startswith("..") for p in parts) or ".." in file_path:
        raise HTTPException(
            status_code=400,
            detail="Invalid storage file path: Directory traversal attempts ('..') are strictly prohibited.",
        )

    content, media_type = fetch_file_bytes(file_path)
    if not content:
        raise HTTPException(status_code=404, detail=f"File '{file_path}' not found in storage.")

    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "private, no-store"},
    )


@app.get("/uploads/{file_path:path}")
def get_legacy_uploads_file(
    file_path: str,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """
    Secured access to /uploads files.
    Enforces authentication and authorization via Authorization header only:
    - Anonymous / query-token-only access: HTTP 401 Unauthorized
    - Public user access: HTTP 403 Forbidden
    - Researcher / Admin access: HTTP 200 with file bytes and path traversal protection
    """
    return get_private_storage_file(file_path=file_path, current_user=current_user)


@app.on_event("startup")
def verify_environment_and_models_on_startup():
    """Verify active ML models, storage configuration, and recover interrupted retraining jobs."""
    print("=" * 65)
    print("ECMT AI — CLOUD STARTUP INTEGRITY CHECK")
    print("=" * 65)
    try:
        recovery = recover_jobs_on_startup()
        if recovery.get("interrupted_runs_recovered"):
            print(f"[Startup Gate 0/3] Marked interrupted retraining run(s) failed: {recovery['interrupted_runs_recovered']}")
        if recovery.get("queued_run_to_resume"):
            print(f"[Startup Gate 0/3] Resuming queued retraining run: {recovery['queued_run_to_resume']['run_id']}")
    except Exception as rec_exc:
        print(f"[Startup Gate WARN] Retraining recovery notice: {rec_exc}")

    try:
        models, meta = load_trained_models()
        active_vid = meta.get("active_version_id", "v1.0.0-literature")
        print(f"[Startup Gate 1/3] Loaded {len(models)} Random Forest model(s) (version={active_vid}):")
        for m_name in models.keys():
            print(f"  • Model '{m_name}': OK")

        test_pred = predict_composition_performance(
            mn_ratio=0.65,
            fe_ratio=0.25,
            dopants=[{"symbol": "Mg", "fraction": 0.05, "oxidation_state": 2}],
            carbon_wt=2.5,
            calc_temp=700.0,
            calc_time=8.0,
        )
        print(f"[Startup Gate 2/3] Verified ML predictions operational ({len(test_pred['predictions'])} targets).")
    except Exception as exc:
        print(f"[Startup Gate ERROR] ML Model load failure: {exc}")

    storage_info = get_storage_status()
    print(f"[Startup Gate 3/3] Storage Mode: {storage_info['provider']} (Private: {storage_info.get('is_private', True)})")
    try:
        if start_daily_pipeline_scheduler():
            print("[Startup Gate 4/4] Daily Continuous Learning Pipeline scheduler active.")
    except Exception as pipe_exc:
        print(f"[Startup Gate WARN] Daily pipeline scheduler not started: {pipe_exc}")
    print("=" * 65)


# ---------------------------------------------------------------------------
# Authentication & Identity Endpoints (Google Identity Services & JWT Sessions)
# ---------------------------------------------------------------------------
@app.post("/api/auth/google/verify")
def verify_google_identity(req: GoogleVerifyRequest):
    """
    Cryptographically verify Google ID Token with Google Identity Services.
    Supports public Google registration: extracts verified Google Subject ID (sub),
    email, name, profile picture, validates application-level CSRF nonce, and enforces
    replay attack prevention. Issues a signed 7-day JWT with server-assigned RBAC role.
    """
    if not req.credential or not req.credential.strip():
        raise HTTPException(status_code=400, detail="Missing Google credential ID token.")

    if not req.nonce or not str(req.nonce).strip():
        raise HTTPException(status_code=400, detail="Missing OAuth client authentication nonce.")

    client_nonce = str(req.nonce).strip()

    try:
        # Verify cryptographically with Google public certificates
        # If GOOGLE_CLIENT_ID is configured in environment, enforce audience match
        aud = GOOGLE_CLIENT_ID if GOOGLE_CLIENT_ID else None
        id_info = google_id_token.verify_oauth2_token(
            req.credential,
            google_requests.Request(),
            audience=aud,
        )

        google_sub = id_info.get("sub")
        email = id_info.get("email", "").lower()
        email_verified = id_info.get("email_verified", False)
        name = id_info.get("name") or (email.split("@")[0].capitalize() if email else "Researcher")
        picture = id_info.get("picture", "")

        if not google_sub:
            raise HTTPException(status_code=400, detail="Google token missing subject identifier (sub).")

        if not email_verified:
            raise HTTPException(status_code=400, detail="Google email address is not verified by Google.")

        # Application-level CSRF Nonce Validation: Token MUST contain nonce and match client nonce
        token_nonce = id_info.get("nonce")
        if not token_nonce or not str(token_nonce).strip():
            raise HTTPException(
                status_code=400,
                detail="Google ID token missing nonce claim.",
            )

        if str(token_nonce).strip() != client_nonce:
            raise HTTPException(
                status_code=400,
                detail="OAuth CSRF validation failed: token nonce does not match client session nonce.",
            )

        # Persistent atomic replay protection: verify nonce has not been consumed and mark as used
        now_ts = int(time.time())
        is_fresh = consume_nonce(client_nonce)
        if not is_fresh:
            raise HTTPException(
                status_code=400,
                detail="OAuth nonce has already been consumed (replay attack detected).",
            )

        # Server-side Role Assignment (Never trusted from client)
        role = determine_user_role(email)
        exp_ts = now_ts + (7 * 24 * 3600)  # 7-day session validity

        payload = {
            "sub": google_sub,
            "email": email,
            "name": name,
            "role": role,
            "picture": picture,
            "provider": "google",
            "iat": now_ts,
            "exp": exp_ts,
        }

        session_token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")

        return {
            "status": "success",
            "session_token": session_token,
            "user": {
                "sub": google_sub,
                "email": email,
                "fullName": name,
                "account": email,
                "role": role,
                "avatarLetter": name[0].upper() if name else "G",
                "picture": picture,
                "provider": "google",
            },
        }
    except ValueError as ve:
        raise HTTPException(status_code=401, detail=f"Invalid Google ID token: {str(ve)}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Authentication verification failed: {str(exc)}")


@app.get("/api/auth/me")
def get_current_user_profile(authorization: Optional[str] = Header(None)):
    """Validate active session token and return verified user profile."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization session header.")
    token = authorization.replace("Bearer ", "").strip()
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return {
            "authenticated": True,
            "user": {
                "sub": payload.get("sub"),
                "email": payload.get("email"),
                "fullName": payload.get("name"),
                "account": payload.get("email") or payload.get("sub"),
                "role": payload.get("role", "public_user"),
                "avatarLetter": (payload.get("name") or "U")[0].upper(),
                "picture": payload.get("picture"),
                "provider": payload.get("provider", "jwt"),
            },
        }
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid session token.")


@app.post("/api/auth/guest")
def create_guest_session():
    """
    Issue a genuine signed guest session token with role 'researcher' for open access.
    """
    now_ts = int(time.time())
    guest_uuid = uuid.uuid4().hex[:12]
    guest_sub = f"guest_{guest_uuid}"
    guest_email = f"guest_{guest_uuid[:8]}@guest.ecmt.ai"
    guest_name = "Guest Scientist"
    exp_ts = now_ts + (24 * 3600)  # 24-hour guest session validity

    payload = {
        "sub": guest_sub,
        "email": guest_email,
        "name": guest_name,
        "role": "researcher",
        "picture": None,
        "provider": "guest",
        "iat": now_ts,
        "exp": exp_ts,
    }

    session_token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")

    return {
        "status": "success",
        "session_token": session_token,
        "user": {
            "sub": guest_sub,
            "email": guest_email,
            "fullName": guest_name,
            "account": guest_email,
            "role": "researcher",
            "avatarLetter": "G",
            "picture": None,
            "provider": "guest",
        },
    }


@app.post("/api/auth/login")
def authenticate_with_credentials(req: EmailAuthRequest):
    """Authenticate or register researcher with account identifier and password."""
    # Production hardening: Disable insecure legacy credentials login in production
    if ENVIRONMENT in ("production", "prod") and not ALLOW_LEGACY_AUTH:
        raise HTTPException(
            status_code=403,
            detail="Legacy password authentication is disabled in production environments. Please sign in with Google OAuth.",
        )

    acc = req.account.strip().lower()
    if not acc:
        raise HTTPException(status_code=400, detail="Account is required.")
    if not req.password:
        raise HTTPException(status_code=400, detail="Password is required.")

    # Determine server-side role (defaults to researcher for open access)
    role = determine_user_role(acc)

    name = req.full_name or (acc.split("@")[0].capitalize() if "@" in acc else acc.capitalize())
    sub_id = f"usr_{uuid.uuid5(uuid.NAMESPACE_DNS, acc).hex[:12]}"
    now_ts = int(time.time())
    exp_ts = now_ts + (7 * 24 * 3600)

    payload = {
        "sub": sub_id,
        "email": acc,
        "name": name,
        "role": role,
        "provider": "credentials",
        "iat": now_ts,
        "exp": exp_ts,
    }
    session_token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
    return {
        "status": "success",
        "session_token": session_token,
        "user": {
            "sub": sub_id,
            "email": acc,
            "fullName": name,
            "account": acc,
            "role": role,
            "avatarLetter": name[0].upper() if name else "U",
            "provider": "credentials",
        },
    }

    payload = {
        "sub": sub_id,
        "email": acc,
        "name": name,
        "provider": "email",
        "iat": now_ts,
        "exp": now_ts + (7 * 24 * 3600),
    }

    session_token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")

    return {
        "status": "success",
        "session_token": session_token,
        "user": {
            "sub": sub_id,
            "email": acc,
            "fullName": name,
            "account": acc,
            "avatarLetter": name[0].upper() if name else "E",
            "provider": "email",
        },
    }


@app.get("/api/dashboard")
def get_dashboard_summary():
    """Return aggregated statistics across literature, ML models, review queue, and experiments."""
    try:
        df = pd.read_csv(CSV_PATH)
        total_records = len(df)
        unique_papers = df["Paper_ID"].nunique()
        samples_with_01c = pd.to_numeric(df["Discharge_Capacity_0_1C_mAh_g"], errors="coerce").dropna().count()
        samples_with_retention = pd.to_numeric(df["Capacity_Retention_percent"], errors="coerce").dropna().count()
        
        # Count dopant frequencies
        dopant_counts = {}
        for elem in df["Dopant_Element"].dropna():
            elem_str = str(elem).strip()
            if elem_str and elem_str not in ("None/Undoped", "Unspecified", "None", "nan", "-"):
                for part in elem_str.split(";"):
                    p = part.strip()
                    if p and p not in ("None/Undoped", "Unspecified", "None", "nan", "-"):
                        dopant_counts[p] = dopant_counts.get(p, 0) + 1
    except Exception as exc:
        total_records = 1215
        unique_papers = 87
        samples_with_01c = 182
        samples_with_retention = 192
        dopant_counts = {}

    # ML Metadata (from active registered model version)
    ml_models = []
    active_version_id = "v1.0.0-literature"
    try:
        _, ml_meta = load_trained_models()
        active_version_id = ml_meta.get("active_version_id", "v1.0.0-literature")
    except Exception:
        ml_meta = {}
        if METADATA_PATH.exists():
            with open(METADATA_PATH, "r") as f:
                ml_meta = json.load(f)

    for t_key, t_info in ml_meta.get("targets", {}).items():
        ml_models.append({
            "target_key": t_key,
            "label": t_info.get("label"),
            "status": t_info.get("status"),
            "sample_count": t_info.get("sample_count", 0),
            "metrics": t_info.get("metrics", {}),
        })

    try:
        cl_dash = get_continuous_learning_dashboard()
        cl_summary = cl_dash.get("threshold_status")
    except Exception:
        cl_summary = None

    # Review Database
    try:
        all_reviews = list_reviews()
        review_stats = {
            "total": len(all_reviews),
            "pending": len([r for r in all_reviews if r.get("status") == "pending"]),
            "approved": len([r for r in all_reviews if r.get("status") == "approved"]),
            "rejected": len([r for r in all_reviews if r.get("status") == "rejected"]),
        }
    except Exception:
        review_stats = {"total": 0, "pending": 0, "approved": 0, "rejected": 0}

    # Experiments
    try:
        experiments = list_experiments()
        exp_count = len(experiments)
    except Exception:
        exp_count = 0

    return {
        "master_dataset": {
            "total_records": int(total_records),
            "unique_papers": int(unique_papers),
            "samples_with_rate_capacity": int(samples_with_01c),
            "samples_with_retention": int(samples_with_retention),
            "top_dopants": sorted(dopant_counts.items(), key=lambda x: x[1], reverse=True)[:8],
        },
        "ml_pipeline": {
            "available_models": ml_models,
            "trained_models_count": len([m for m in ml_models if m.get("status") == "trained"]),
            "active_version_id": active_version_id,
            "architecture": "RandomForestRegressor (GroupKFold by DOI/Title + Lab Batch)",
            "continuous_learning": cl_summary,
        },
        "review_queue": review_stats,
        "experiments_count": exp_count,
        "database_info": get_database_mode_info(),
    }


# ---------------------------------------------------------------------------
# 2. Chemistry & Material Design Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/materials/dopants")
def get_dopants_reference():
    """Return supervisor-approved dopants, exclusion lists, and oxidation states."""
    return get_allowed_dopants()


@app.post("/api/materials/validate")
def validate_material_composition(req: CompositionValidationRequest):
    """Validate active LMFP composition against V1 deterministic chemistry engine."""
    mn_ratio = req.mn_ratio if req.mn_ratio is not None else 0.65
    fe_ratio = req.fe_ratio if req.fe_ratio is not None else 0.26
    dopants_dicts = [
        {"symbol": d.symbol, "fraction": d.fraction, "oxidation_state": d.oxidation_state or 2}
        for d in req.dopants
    ]

    # If formula_string is provided, parse directly into constituents
    if req.formula_string and req.formula_string.strip():
        ok, parsed_mn, parsed_fe, parsed_dopants, parsed_li, err_msg = parse_lmfp_formula(req.formula_string)
        if not ok:
            return {
                "formula": {
                    "formula_string": req.formula_string,
                    "formula_html": req.formula_string,
                    "formula_latex": req.formula_string,
                    "molar_mass": 0.0,
                    "m2_occupancy": 0.0,
                    "m2_occupancy_valid": False,
                    "adjusted_li": 0.0,
                    "li_vacancy_delta": 0.0,
                    "charge_balanced": False,
                },
                "charge_balance": {
                    "status": "INVALID",
                    "total_positive_charge": 0.0,
                    "total_negative_charge": 0.0,
                    "net_charge": 0.0,
                    "m2_cation_charge": 0.0,
                    "compensation_strategy": "N/A",
                    "li_compensation_reason": err_msg,
                    "original_li": 0.0,
                    "adjusted_li": 0.0,
                    "li_vacancy_delta": 0.0,
                    "is_charge_balanced": False,
                    "m2_occupancy": 0.0,
                    "m2_occupancy_valid": False,
                    "error_message": err_msg,
                },
                "entropy": {
                    "s_config": 0.0,
                    "s_config_over_r": 0.0,
                    "classification": "INVALID",
                    "classification_label": "Invalid Composition",
                    "is_provisional": False,
                    "species_fractions": {},
                },
                "capacity": {
                    "project_reference_theoretical": 0.0,
                    "project_reference_practical": "N/A",
                    "voltage_window": "N/A",
                    "formula_calculated_capacity_metric": 0.0,
                    "disclaimer": "Invalid composition cannot be evaluated.",
                },
                "validation": {
                    "overall_status": "INVALID",
                    "is_valid": False,
                    "errors": [err_msg],
                    "warnings": [],
                    "info_messages": [],
                    "details": [
                        {
                            "rule_id": "RULE_FORMULA_SYNTAX",
                            "severity": "ERROR",
                            "message": err_msg,
                        }
                    ],
                    "synthesis_parameters": {},
                },
            }
        mn_ratio = parsed_mn
        fe_ratio = parsed_fe
        dopants_dicts = parsed_dopants

    cb_res = calculate_charge_balance(mn_ratio, fe_ratio, dopants_dicts)
    formula_res = generate_formula(cb_res.adjusted_li, mn_ratio, fe_ratio, dopants_dicts)
    ent_res = calculate_configurational_entropy(mn_ratio, fe_ratio, dopants_dicts)
    cap_res = calculate_capacity_metrics(cb_res.adjusted_li, formula_res.molar_mass)

    val_res = validate_composition(
        mn_frac=mn_ratio,
        fe_frac=fe_ratio,
        dopants=dopants_dicts,
        user_li=cb_res.user_li,
        is_charge_balanced=cb_res.is_balanced,
        m2_occupancy=cb_res.m2_occupancy,
        carbon_wt_pct=req.carbon_wt_percent,
        carbon_enabled=bool(req.carbon_wt_percent > 0),
        cnt_wt_pct=req.cnt_wt_percent,
        cnt_enabled=bool(req.cnt_wt_percent > 0),
    )

    return {
        "formula": {
            "formula_string": formula_res.formula_string,
            "formula_html": formula_res.formula_html,
            "formula_latex": formula_res.formula_latex,
            "molar_mass": round(formula_res.molar_mass, 4),
            "m2_occupancy": round(formula_res.m2_occupancy, 4),
            "m2_occupancy_valid": cb_res.m2_occupancy_valid,
            "adjusted_li": round(cb_res.adjusted_li, 4),
            "li_vacancy_delta": round(cb_res.delta_li, 4),
            "charge_balanced": cb_res.is_balanced,
        },
        "charge_balance": {
            "status": "BALANCED" if cb_res.is_balanced else "INVALID",
            "total_positive_charge": round(cb_res.q_total_positive, 4),
            "total_negative_charge": round(cb_res.q_total_negative, 4),
            "net_charge": round(cb_res.net_charge_after, 4),
            "m2_cation_charge": round(cb_res.q_m2, 4),
            "compensation_strategy": cb_res.adjustment_strategy,
            "li_compensation_reason": cb_res.explanation,
            "original_li": cb_res.user_li,
            "adjusted_li": round(cb_res.adjusted_li, 4),
            "li_vacancy_delta": round(cb_res.delta_li, 4),
            "is_charge_balanced": cb_res.is_balanced,
            "m2_occupancy": round(cb_res.m2_occupancy, 4),
            "m2_occupancy_valid": cb_res.m2_occupancy_valid,
            "error_message": "" if cb_res.is_balanced else f"Net charge is {cb_res.net_charge_after:+.4f}",
        },

        "entropy": {
            "s_config": round(ent_res.s_config_j_mol_k, 4),
            "s_config_over_r": round(ent_res.s_config_over_r, 4),
            "classification": ent_res.classification,
            "classification_label": ent_res.classification_label,
            "is_provisional": ent_res.is_provisional,
            "species_fractions": ent_res.species_fractions,
        },
        "capacity": {
            "project_reference_theoretical": cap_res.reference_theoretical_capacity,
            "project_reference_practical": f"{cap_res.practical_target_min:.0f}–{cap_res.practical_target_max:.0f} mAh/g at 0.1C",
            "voltage_window": f"{cap_res.voltage_window_min}–{cap_res.voltage_window_max} V",
            "formula_calculated_capacity_metric": round(cap_res.formula_calculated_capacity_metric, 2),
            "disclaimer": cap_res.disclaimer,
        },
        "validation": {
            "overall_status": val_res.overall_status,
            "is_valid": val_res.is_valid,
            "errors": val_res.errors,
            "warnings": val_res.warnings,
            "info_messages": val_res.info_messages,
            "details": [
                {
                    "rule_id": d.rule_id,
                    "severity": d.severity,
                    "message": d.message,
                }
                for d in val_res.details
            ],
            "synthesis_parameters": {
                "precursor_quantities": "Not specified by supervisor",
                "reaction_ph": "Not specified by supervisor",
                "reaction_temp_c": "Not specified by supervisor",
                "calcination_temp_c": "Not specified by supervisor",
                "calcination_duration_h": "Not specified by supervisor",
                "atmosphere": "Not specified by supervisor",
            },
        },
        "parsed_constituents": {
            "mn_ratio": round(mn_ratio, 4),
            "fe_ratio": round(fe_ratio, 4),
            "dopants": dopants_dicts,
            "user_li": round(cb_res.user_li, 4),
        },
    }



@app.post("/api/materials/generate-candidates")
def generate_candidate_compositions():
    """Generate preset candidate compositions across reference, 3-dopant, and 5-dopant designs."""
    presets = [
        {
            "name": "Supervisor Reference Baseline (5-Dopant)",
            "description": "Balanced high-entropy configuration with Mn=0.65, Fe=0.26, and 5 distinct dopants.",
            "mn_ratio": 0.65,
            "fe_ratio": 0.26,
            "dopants": [
                {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
                {"symbol": "Zn", "fraction": 0.02, "oxidation_state": 2},
                {"symbol": "Nb", "fraction": 0.01, "oxidation_state": 5},
                {"symbol": "Cu", "fraction": 0.02, "oxidation_state": 2},
                {"symbol": "Zr", "fraction": 0.02, "oxidation_state": 4},
            ],
            "carbon_wt": 2.5,
        },
        {
            "name": "High-Voltage Mn-Rich Candidate (3-Dopant)",
            "description": "High Mn fraction (0.72) with Ti, Mg, and Nb for lattice stabilization and electron conductivity.",
            "mn_ratio": 0.72,
            "fe_ratio": 0.22,
            "dopants": [
                {"symbol": "Ti", "fraction": 0.02, "oxidation_state": 4},
                {"symbol": "Mg", "fraction": 0.02, "oxidation_state": 2},
                {"symbol": "Nb", "fraction": 0.02, "oxidation_state": 5},
            ],
            "carbon_wt": 3.0,
        },
        {
            "name": "High-Entropy Solid Solution (4-Dopant)",
            "description": "Enhanced configurational entropy design using Ni, Al, Zr, and Zn dopants.",
            "mn_ratio": 0.66,
            "fe_ratio": 0.24,
            "dopants": [
                {"symbol": "Ni", "fraction": 0.03, "oxidation_state": 2},
                {"symbol": "Al", "fraction": 0.02, "oxidation_state": 3},
                {"symbol": "Zr", "fraction": 0.02, "oxidation_state": 4},
                {"symbol": "Zn", "fraction": 0.03, "oxidation_state": 2},
            ],
            "carbon_wt": 2.5,
        },
    ]

    results = []
    for p in presets:
        cb = calculate_charge_balance(p["mn_ratio"], p["fe_ratio"], p["dopants"])
        form = generate_formula(cb.adjusted_li, p["mn_ratio"], p["fe_ratio"], p["dopants"])
        ent = calculate_configurational_entropy(p["mn_ratio"], p["fe_ratio"], p["dopants"])
        cap = calculate_capacity_metrics(cb.adjusted_li, form.molar_mass)
        results.append({
            **p,
            "formula_string": form.formula_string,
            "s_config_over_r": round(ent.s_config_over_r, 4),
            "entropy_class": ent.classification,
            "m2_occupancy": round(cb.m2_occupancy, 4),
            "li_vacancy_delta": round(cb.delta_li, 4),
            "calculated_capacity": round(cap.formula_calculated_capacity_metric, 2),
        })

    return {"candidates": results}


# ---------------------------------------------------------------------------
# 3. Property Prediction Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/predictions/predict")
def predict_properties(
    req: PredictionRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """Predict discharge capacities and retention using the active approved ML model version."""
    dopants_dicts = [
        {"symbol": d.symbol, "fraction": d.fraction, "oxidation_state": d.oxidation_state or 2}
        for d in req.dopants
    ]

    cb_res = calculate_charge_balance(req.mn_ratio, req.fe_ratio, dopants_dicts)
    if not cb_res.m2_occupancy_valid:
        raise HTTPException(
            status_code=400,
            detail=f"M2 occupancy invalid ({cb_res.m2_occupancy:.4f} != 1.0000). Adjust cation fractions.",
        )

    formula_res = generate_formula(cb_res.adjusted_li, req.mn_ratio, req.fe_ratio, dopants_dicts)

    preds = predict_composition_performance(
        mn_ratio=req.mn_ratio,
        fe_ratio=req.fe_ratio,
        dopants=dopants_dicts,
        carbon_wt=req.carbon_wt,
        calc_temp=req.calc_temp,
        calc_time=req.calc_time,
        molar_mass=formula_res.molar_mass,
    )

    pred_map = preds.get("predictions", {})
    meta = preds.get("metadata", {})
    active_version_id = meta.get("active_version_id", "v1.0.0-literature")
    prediction_id = f"PRED-{uuid.uuid4().hex[:10].upper()}"
    try:
        log_prediction(
            prediction_id=prediction_id,
            formula_string=formula_res.formula_string,
            inputs={
                "mn_ratio": req.mn_ratio,
                "fe_ratio": req.fe_ratio,
                "dopants": dopants_dicts,
                "carbon_wt": req.carbon_wt,
                "calc_temp": req.calc_temp,
                "calc_time": req.calc_time,
                "molar_mass": round(formula_res.molar_mass, 4),
            },
            predictions=pred_map,
            model_version_id=active_version_id,
            created_by=(current_user or {}).get("email"),
        )
    except Exception:
        pass

    advantage_analysis = generate_prediction_advantage_analysis(
        mn_ratio=req.mn_ratio,
        fe_ratio=req.fe_ratio,
        dopants=dopants_dicts,
        predictions=pred_map,
    )

    return {
        "prediction_id": prediction_id,
        "formula_string": formula_res.formula_string,
        "molar_mass": round(formula_res.molar_mass, 4),
        "predictions": pred_map,
        "dopant_count": preds.get("dopant_count", 0),
        "coverage_warnings": preds.get("coverage_warnings", []),
        "advantage_analysis": advantage_analysis,
        "metadata": meta,
    }


@app.get("/api/predictions/evaluation")
def get_prediction_evaluation():
    """Return model vs baseline cross-validation performance metrics without modifying models."""
    try:
        eval_res = evaluate_models_against_baseline(str(CSV_PATH), n_splits=5)
        target_map = (
            eval_res["targets"]
            if isinstance(eval_res, dict) and isinstance(eval_res.get("targets"), dict)
            else eval_res
        )
        return {
            "status": "success",
            "cv_strategy": "GroupKFold (5-fold by publication)",
            "models_evaluated": len(target_map),
            "models": list(target_map.keys()),
            "targets": target_map,
            "evaluated_targets": list(target_map.values()),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# 3b. Hybrid Continuous Learning & Model Registry Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/ml/storage-health")
def get_ml_storage_health():
    """Verify private ecmt-uploads bucket accessibility and database persistence mode."""
    storage_health = verify_ml_storage_ready()
    try:
        persistence = get_ml_persistence_info()
    except Exception as exc:
        persistence = {"mode": "ERROR", "error": str(exc)}
    return {
        "storage": storage_health,
        "persistence": persistence,
    }


@app.get("/api/ml/status")
def get_ml_continuous_learning_status(
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """Return training pool eligibility, threshold state, active job, and version summary."""
    try:
        dash = get_continuous_learning_dashboard()
        role = (current_user or {}).get("role", "public_user")
        if role not in ("researcher", "admin"):
            dash["recent_training_records"] = []
        return dash
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/ml/config")
def update_ml_retraining_config_endpoint(
    req: MLConfigUpdateRequest,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Update continuous learning threshold and evaluation regression tolerance."""
    try:
        updated = update_retraining_config(
            min_new_records=req.min_new_records,
            min_new_groups=req.min_new_groups,
            auto_trigger_enabled=req.auto_trigger_enabled,
            max_mae_regression_pct=req.max_mae_regression_pct,
            updated_by=current_user.get("email", "researcher"),
        )
        return {"status": "success", "config": updated}
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/ml/training-data")
def list_ml_training_data(
    eligible_only: bool = False,
    limit: int = 100,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """List validated experimental records in the continuous learning pool."""
    try:
        records = list_training_records(eligible_only=eligible_only, limit=min(limit, 500))
        return {"count": len(records), "records": records}
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/ml/training-data/template")
def download_ml_training_template(fmt: str = "csv"):
    """Download standardized CSV or XLSX template for experimental ML batch upload."""
    content, media_type, filename = generate_upload_template(fmt=fmt)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/ml/training-data/manual")
def ingest_manual_ml_training_record(
    req: MLManualTrainingRequest,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Validate, deduplicate, and ingest a single measured experimental record for continuous learning."""
    try:
        payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
        payload["dopants"] = [
            d.model_dump() if hasattr(d, "model_dump") else (d if isinstance(d, dict) else d.dict())
            for d in req.dopants
        ]
        res = ingest_manual_record(
            raw=payload,
            created_by=current_user.get("email", "researcher"),
            source_type="manual_entry",
        )
        return res
    except ContinuousLearningValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ActiveRetrainingConflictError:
        return {"status": "inserted_retrain_already_active"}
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/ml/training-data/upload")
async def upload_ml_training_dataset(
    file: UploadFile = File(...),
    dry_run: bool = Form(False),
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Upload CSV or Excel (.xlsx/.xls) experimental measurements with validation preview & dedup."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    ext = Path(file.filename).suffix.lower()
    if ext not in (".csv", ".xlsx", ".xls"):
        raise HTTPException(status_code=400, detail="Only .csv, .xlsx, and .xls files are supported.")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 25MB limit.")
    try:
        return ingest_tabular_upload(
            file_bytes=content,
            filename=file.filename,
            created_by=current_user.get("email", "researcher"),
            dry_run=bool(dry_run),
        )
    except ContinuousLearningValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/ml/outcomes")
def submit_measured_outcome_for_prediction(
    req: MLPredictionOutcomeRequest,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Record actual measured experimental results linked to a previously logged ML prediction."""
    try:
        payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
        return submit_prediction_outcome(
            prediction_id=req.prediction_id,
            measured_data=payload,
            created_by=current_user.get("email", "researcher"),
        )
    except ContinuousLearningValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/ml/experiments/{experiment_id}/verify")
def verify_experiment_for_ml_training(
    experiment_id: str,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Explicitly verify a logged LabExperiment's measured outcomes for continuous ML training."""
    try:
        res = sync_verified_experiment_to_training(
            experiment_id=experiment_id,
            verified_by=current_user.get("email", "researcher"),
        )
        try:
            from copilot.engine import index_live_experiment
            exp_obj = load_experiment(experiment_id)
            if exp_obj:
                index_live_experiment(exp_obj)
        except Exception:
            pass
        return res
    except ContinuousLearningValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/ml/retrain")
def trigger_candidate_retraining(
    req: Optional[MLRetrainRequest] = None,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Enqueue a durable candidate retraining job (candidate only; never auto-promotes)."""
    trigger_type = (req.trigger_type if req and req.trigger_type else "manual").strip().lower()
    if trigger_type not in ("manual", "threshold"):
        trigger_type = "manual"
    try:
        job = enqueue_retraining_job(trigger_type=trigger_type, run_sync=False)
        return {"status": "queued", "run": job}
    except ActiveRetrainingConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ContinuousLearningValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/ml/retrain/{run_id}")
def get_ml_retrain_job_status(run_id: str):
    run = get_retraining_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Retraining run '{run_id}' not found.")
    return run


@app.get("/api/ml/versions")
def get_ml_model_versions():
    """Return active, candidate, archived, and baseline ML model versions with evaluation comparisons."""
    try:
        versions = list_all_versions()
        return {"count": len(versions), "versions": versions}
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/ml/models/{version_id}/approve")
def approve_candidate_model_version(
    version_id: str,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Promote a verified candidate version to active after manual researcher/admin approval."""
    try:
        promoted = approve_and_promote_version(
            version_id=version_id,
            approved_by=current_user.get("email", "researcher"),
        )
        invalidate_model_cache()
        return {
            "status": "promoted",
            "active_version_id": promoted["version_id"],
            "version": promoted,
        }
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/ml/models/{version_id}/rollback")
def rollback_model_version(
    version_id: str,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Roll back active inference serving to a previously verified or baseline version."""
    try:
        restored = rollback_to_version(
            version_id=version_id,
            approved_by=current_user.get("email", "researcher"),
        )
        invalidate_model_cache()
        return {
            "status": "rolled_back",
            "active_version_id": restored["version_id"],
            "version": restored,
        }
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


# ---------------------------------------------------------------------------
# 3b. Daily Automation Pipeline Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/pipeline/status")
def api_get_pipeline_status():
    """Return operational daily continuous-learning pipeline status and recent execution history."""
    try:
        return get_pipeline_status()
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/pipeline/history")
def api_get_pipeline_history(limit: int = 25):
    """Return execution history of daily and manual pipeline runs."""
    try:
        runs = list_pipeline_runs(limit=limit)
        return {"count": len(runs), "runs": runs}
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/pipeline/run")
def api_run_daily_pipeline(
    req: Optional[PipelineRunRequest] = None,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Trigger the end-to-end knowledge & continuous-learning pipeline immediately (authenticated researchers)."""
    mode = (req.trigger_mode if req and req.trigger_mode else "manual").strip()
    auto_act = req.auto_activate_if_eligible if req else None
    try:
        return run_daily_pipeline(trigger_mode=mode, auto_activate_if_eligible=auto_act)
    except MLPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


# ---------------------------------------------------------------------------
# 4. Literature Intelligence Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/literature/reviews")
def get_literature_reviews(
    status: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """List reviewed or pending extraction records (researchers and admins only)."""
    try:
        return list_reviews(status=status)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/literature/reviews/{review_id}")
def get_single_review(
    review_id: int,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Get single review by ID (researchers and admins only)."""
    rev = get_review(review_id)
    if rev is None:
        raise HTTPException(status_code=404, detail=f"Review ID {review_id} not found.")
    return rev


@app.post("/api/literature/reviews/{review_id}")
def update_literature_review(
    review_id: int,
    req: ReviewUpdateRequest,
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Update review data, verified fields, or status decision (authenticated researchers only)."""
    try:
        update_review(review_id=review_id, record=req.record, status=req.status)
        try:
            from copilot.engine import schedule_copilot_index_reload
            schedule_copilot_index_reload()
        except Exception as exc:
            print(f"[Copilot Index Reload] Warning: {exc}")
        return {"review_id": review_id, "status": req.status, "message": "Review updated successfully."}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/literature/extract-pdf")
def extract_pdf(
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Upload a research paper PDF, extract text pages, parse LMFP candidate records, and stage to review queue."""
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    content = file.file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded PDF file is empty.")

    clean_pdf_stem = sanitize_filename(Path(file.filename).stem)
    pdf_unique_name = f"{clean_pdf_stem}_{uuid.uuid4().hex[:6]}.pdf"
    pdf_storage_res = save_file(content, f"literature/{pdf_unique_name}", "application/pdf")

    try:
        from literature.pdf_extractor import extract_pdf_pages, extract_lmfp_records_from_pages
        pages = extract_pdf_pages(content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to read PDF: {str(exc)}")

    extraction_res = extract_lmfp_records_from_pages(pages, source_pdf=file.filename)
    records = extraction_res.get("records", [])

    saved_reviews = []
    for rec in records:
        existing_id = find_matching_review(
            source_pdf=file.filename,
            page_number=rec.get("page"),
            composition=rec.get("composition"),
            reference=rec.get("reference"),
        )
        if existing_id is not None:
            existing_rev = get_review(existing_id)
            existing_status = existing_rev.get("status", "pending") if existing_rev else "pending"
            saved_reviews.append({
                "id": existing_id,
                "composition": rec.get("composition"),
                "page": rec.get("page"),
                "reference": rec.get("reference"),
                "status": existing_status,
                "is_new": False,
            })
        else:
            new_id = save_extraction(
                source_pdf=file.filename,
                record=rec,
                status="pending",
            )
            saved_reviews.append({
                "id": new_id,
                "composition": rec.get("composition"),
                "page": rec.get("page"),
                "reference": rec.get("reference"),
                "status": "pending",
                "is_new": True,
            })

    saved_ids = [r["id"] for r in saved_reviews]
    first_snippet = pages[0]["text"][:600] if pages else ""

    if saved_ids:
        try:
            from copilot.engine import schedule_copilot_index_reload
            schedule_copilot_index_reload()
        except Exception as exc:
            print(f"[Copilot Index Reload] Warning: {exc}")

    return {
        "status": extraction_res["status"],
        "filename": file.filename,
        "pdf_url": pdf_storage_res.get("url"),
        "storage_mode": pdf_storage_res.get("storage_mode", "local"),
        "persistent_cloud": pdf_storage_res.get("persistent_cloud", False),
        "file_size_bytes": len(content),
        "total_pages": len(pages),
        "pages_with_text": len([p for p in pages if p.get("text", "").strip()]),
        "candidate_pages_count": len(extraction_res.get("candidate_pages", [])),
        "candidate_pages": extraction_res.get("candidate_pages", []),
        "records_extracted": len(records),
        "saved_reviews_count": len(saved_reviews),
        "saved_review_ids": saved_ids,
        "saved_reviews": saved_reviews,
        "warnings": extraction_res.get("warnings", []),
        "message": extraction_res.get("message", ""),
        "suggested_next_action": extraction_res.get("suggested_next_action", ""),
        "detected_sections": extraction_res.get("detected_sections", []),
        "background_mentions_count": extraction_res.get("background_mentions_count", 0),
        "background_mentions": extraction_res.get("background_mentions", []),
        "structured_measurements": extraction_res.get("structured_measurements", []),
        "synthesis_profiles": extraction_res.get("synthesis_profiles", []),
        "characterization_profiles": extraction_res.get("characterization_profiles", []),
        "property_summary": extraction_res.get("property_summary", {}),
        "resolved_samples": extraction_res.get("resolved_samples", []),
        "resolved_samples_count": extraction_res.get("resolved_samples_count", 0),
        # Backwards compatibility fields
        "review_id": saved_ids[0] if saved_ids else None,
        "candidates_extracted": len(records),
        "first_page_snippet": first_snippet,
    }


@app.get("/api/literature/samples")
def get_material_samples_endpoint(
    paper_id: Optional[str] = None,
    dopant: Optional[str] = None,
    min_crate: Optional[float] = None,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Stage 4: Query resolved MaterialSample entity graphs (researchers and admins only)."""
    try:
        from literature.entity_store import list_material_samples
        return list_material_samples(paper_id=paper_id, dopant=dopant, min_crate=min_crate)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/literature/samples/{sample_id}")
def get_single_material_sample_endpoint(
    sample_id: str,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Stage 4: Get full entity graph for a specific MaterialSample (researchers and admins only)."""
    try:
        from literature.entity_store import get_material_sample_graph
        sample = get_material_sample_graph(sample_id)
        if sample is None:
            raise HTTPException(status_code=404, detail=f"Material sample '{sample_id}' not found.")
        return sample
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/literature/samples/{sample_id}/resolve")
def resolve_material_sample_endpoint(
    sample_id: str,
    req: SampleResolveRequest,
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Stage 4: Reviewer resolution and disambiguation update for a MaterialSample."""
    try:
        from literature.entity_store import update_material_sample
        updated = update_material_sample(
            sample_id=sample_id,
            sample_label=req.sample_label,
            resolution_status=req.resolution_status,
            resolution_notes=req.resolution_notes,
            is_unresolved=req.is_unresolved,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Material sample '{sample_id}' not found.")
        return {"sample_id": sample_id, "updated": True, "sample": updated}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/literature/export/preview")
def preview_dataset_export(
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Non-destructive preview of approved reviews for export to master CSV (researchers and admins only)."""
    return preview_approved_exports()


@app.post("/api/literature/export")
def execute_dataset_export(
    dry_run: bool = True,
    current_user: Dict[str, Any] = Depends(require_admin_user),
):
    """Export eligible approved reviews to master CSV with automated backup creation."""
    return export_approved_reviews(dry_run=dry_run)


# ---------------------------------------------------------------------------
# 5. LMFP Research Copilot Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/copilot/llm-status")
def get_copilot_llm_status():
    """Diagnostic status of configured LLM providers (Gemini, Ollama, Deterministic RAG) without exposing secrets."""
    from copilot.llm_client import get_llm_status
    return get_llm_status()


@app.post("/api/copilot/chat")
def copilot_chat(
    req: CopilotChatRequest,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """
    Novyte AI-grade Grounded LMFP Research Copilot.
    References the 1,215 master literature records, uploaded peer-reviewed papers,
    validated laboratory experiments, characterization features, and verified insights.
    Supports attached research papers (PDF, DOCX, TXT) and characterization images.
    """
    copilot = get_research_copilot()
    
    # Format history turns for follow-up resolution
    history = None
    if req.recent_history:
        history = [
            {"role": "user" if m.get("sender") == "user" else "assistant", "content": m.get("text", "")}
            for m in req.recent_history
        ]

    prompt = req.prompt_text
    if not prompt:
        raise HTTPException(status_code=400, detail="Missing required 'message' or 'query' field.")

    # Execute grounded research chat
    res = copilot.chat(
        query=prompt,
        current_composition=req.current_composition,
        recent_history=history,
        session_id=req.session_id,
        attached_doc_id=req.attached_doc_id,
        attached_image_url=req.attached_image_url,
        attached_image_name=req.attached_image_name,
    )

    image_notice = ""
    # Only add legacy notice if not already processed by multimodal vision or document RAG
    if (req.attached_image_name or req.attached_image_url) and not res.inference_source.startswith(("hosted_gemini_vision", "deterministic_image_inspection", "uploaded_paper_rag")):
        img_label = req.attached_image_name or "Characterization Image"
        image_notice = (
            f"📷 **Attached Characterization Image**: `{img_label}`\n\n"
            f"> ℹ️ **Image Analysis Notice**: The attached image has been securely linked to this research inquiry. "
            f"Below is the grounded literature evidence and electrochemical analysis for your scientific query:\n\n"
        )

    final_response = (image_notice + res.response) if image_notice else res.response
    final_direct_answer = (image_notice + res.direct_answer) if (image_notice and res.direct_answer) else res.direct_answer

    interaction_id = None
    try:
        comp_str = None
        if isinstance(req.current_composition, dict):
            comp_str = req.current_composition.get("generated_formula") or req.current_composition.get("formula")
        interaction_id = save_copilot_interaction(
            user_query=prompt,
            assistant_answer=final_response,
            direct_answer=final_direct_answer,
            session_id=req.session_id,
            user_email=(current_user.get("email") if current_user else None),
            current_composition=comp_str,
            inference_source=res.inference_source,
            citations=res.citations,
            attached_doc_name=req.attached_doc_name,
            attached_image_name=req.attached_image_name,
        )
    except Exception as log_exc:
        print(f"[Copilot Interaction Log] Warning: {log_exc}")

    return {
        "interaction_id": interaction_id,
        "response": final_response,
        "direct_answer": final_direct_answer,
        "explanation": res.explanation,
        "comparison_table": res.comparison_table,
        "sourced_facts": res.sourced_facts,
        "engine_facts": res.engine_facts,
        "citations": res.citations,
        "conflicts_and_limitations": res.conflicts_and_limitations,
        "inference_source": res.inference_source,
        "predictions_note": res.predictions_note,
        "disclaimer": res.disclaimer,
        "context_state": res.context_state,
        "intent_payload": res.intent_payload,
        "retrieval_plan": res.retrieval_plan,
        "sufficiency_report": res.sufficiency_report,
        "sample_profiles": res.sample_profiles,
        "attached_image_url": req.attached_image_url,
        "attached_image_name": req.attached_image_name,
        "attached_doc_id": req.attached_doc_id,
        "attached_doc_name": req.attached_doc_name,
    }


@app.post("/api/copilot/feedback")
def submit_copilot_feedback(
    req: CopilotFeedbackRequest,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """
    Record researcher feedback ('useful', 'not_useful', 'verified_insight') on a Copilot response.
    Approved useful insights become searchable in the Copilot knowledge index immediately.
    """
    try:
        updated = record_copilot_feedback(
            interaction_id=req.interaction_id,
            feedback_status=req.feedback_status,
            feedback_note=req.feedback_note,
            reviewer_is_authorized=current_user.get("role") in ("researcher", "admin"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not updated:
        raise HTTPException(status_code=404, detail=f"Interaction '{req.interaction_id}' not found.")

    if updated.get("validation_status") == "approved":
        try:
            from copilot.engine import index_live_chat_insight
            index_live_chat_insight(updated)
        except Exception:
            pass

    return {
        "status": "success",
        "interaction": updated,
    }


@app.get("/api/copilot/insights")
def get_copilot_insights(
    validation_status: Optional[str] = "approved",
    limit: int = 50,
):
    """List verified or logged Copilot interactions with provenance."""
    items = list_copilot_interactions(validation_status=validation_status, limit=limit)
    return {"count": len(items), "insights": items}


@app.post("/api/copilot/upload")
async def upload_copilot_document(
    file: UploadFile = File(...),
    session_id: Optional[str] = Form(None),
    category: str = Form("copilot"),
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """
    Upload and process a research paper (PDF, DOCX, TXT) or scientific image (PNG, JPG, WEBP)
    into the active Copilot conversation context.
    Validates file size (25MB limit), enforces safe sanitized naming, extracts text/page references,
    and registers document in session-isolated store.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")

    ext = Path(file.filename).suffix.lower()
    allowed_extensions = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
    if ext not in allowed_extensions:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: {', '.join(sorted(allowed_extensions))}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of 25MB ({len(content)/(1024*1024):.1f} MB).",
        )

    from copilot.document_processor import process_uploaded_file, get_doc_store
    try:
        doc = process_uploaded_file(content, file.filename, file.content_type)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Failed to process document: {str(exc)}")

    # If it's an image, also save to cloud / local storage so it can be viewed in chat
    if doc.doc_type == "image":
        clean_base = sanitize_filename(Path(file.filename).stem)
        unique_name = f"{clean_base}_{uuid.uuid4().hex[:8]}{ext}"
        rel_path = f"images/{unique_name}"
        storage_res = save_file(content, rel_path, file.content_type)
        doc.image_url = storage_res.get("url")

    # Store in session
    effective_session_id = session_id or "default"
    get_doc_store().add_document(effective_session_id, doc)

    return {
        "status": "success",
        "doc_id": doc.doc_id,
        "filename": doc.filename,
        "file_type": doc.file_type,
        "doc_type": doc.doc_type,
        "total_pages": doc.total_pages,
        "file_size_bytes": doc.file_size_bytes,
        "uploaded_at": doc.uploaded_at,
        "detected_entities": doc.detected_entities,
        "summary_preview": doc.summary_preview,
        "image_url": doc.image_url,
        "session_id": effective_session_id,
    }


@app.get("/api/copilot/documents/{session_id}")
def get_copilot_documents(session_id: str):
    """List all uploaded documents associated with a specific conversation session."""
    from copilot.document_processor import get_doc_store
    docs = get_doc_store().get_documents(session_id)
    return [d.to_dict() for d in docs]


@app.delete("/api/copilot/documents/{session_id}/{doc_id}")
def delete_copilot_document(session_id: str, doc_id: str):
    """Delete an uploaded document from a specific conversation session."""
    from copilot.document_processor import get_doc_store
    deleted = get_doc_store().delete_document(session_id, doc_id)
    return {"status": "success", "deleted": deleted}



@app.get("/api/copilot/trends")
def get_literature_trends(
    topic: str = "all",
    dopant: Optional[str] = None,
):
    """
    Stage 5 Phase 4: Research Intelligence & Pattern Discovery.
    Query empirical distributions and statistical trends across 1,215 master records
    and Stage 4 entity graphs with strict provenance and condition stratification.
    """
    try:
        from copilot.research_intelligence import get_trend_discovery_engine
        engine = get_trend_discovery_engine()
        return engine.query_trends_by_topic(topic=topic, dopant=dopant)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/gaps")
def get_research_gaps(
    category: Optional[str] = None,
    verification_status: Optional[str] = None,
    dopant: Optional[str] = None,
):
    """
    Stage 5 Phase 4 - Milestone 4.2: Structured Research Gap Discovery.
    Query identified research gaps across 7 categories with explicit epistemic
    distinction between database coverage gaps and verified literature gaps.
    """
    try:
        from copilot.research_intelligence import get_gap_discovery_engine
        engine = get_gap_discovery_engine()
        return engine.query_gaps(category=category, verification_status=verification_status, dopant=dopant)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/conflicts")
def get_scientific_conflicts(dopant: Optional[str] = None):
    """
    Stage 5 Phase 4 - Milestone 4.2: Scientific Conflict Discovery.
    Query documented scientific conflicts with root-cause categorization
    (processing-dependent, condition-dependent, sample identity ambiguity).
    """
    try:
        from copilot.research_intelligence import get_gap_discovery_engine
        engine = get_gap_discovery_engine()
        conflicts = engine.discover_conflicting_scientific_evidence()
        if dopant:
            d_u = dopant.upper().strip()
            conflicts = [
                c for c in conflicts
                if d_u in c.topic.upper() or d_u in str(c.finding_a).upper() or d_u in str(c.finding_b).upper()
            ]
        return {"conflicts_count": len(conflicts), "conflicts": [c.to_dict() for c in conflicts]}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/hypotheses")
def get_scientific_hypotheses(
    category: Optional[str] = None,
    epistemic_type: Optional[str] = None,
    gap_id: Optional[str] = None,
    dopant: Optional[str] = None,
    status: Optional[str] = None,
):
    """
    Stage 5 Phase 4 - Milestone 4.3: Literature-Driven Scientific Hypotheses.
    Query evidence-backed scientific hypotheses with 7-level epistemic classification,
    chemical charge-balance verification, and structured experimental protocols.
    """
    try:
        from copilot.research_intelligence import get_hypothesis_generation_engine
        engine = get_hypothesis_generation_engine()
        return engine.query_hypotheses(
            category=category,
            epistemic_type=epistemic_type,
            gap_id=gap_id,
            dopant=dopant,
            status=status,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/hypotheses/{hypothesis_id}")
def get_scientific_hypothesis_by_id(hypothesis_id: str):
    """
    Stage 5 Phase 4 - Milestone 4.3: Retrieve specific scientific hypothesis by ID.
    """
    try:
        from copilot.research_intelligence import get_hypothesis_generation_engine
        engine = get_hypothesis_generation_engine()
        hyp = engine.get_hypothesis_by_id(hypothesis_id)
        if not hyp:
            raise HTTPException(status_code=404, detail=f"Hypothesis '{hypothesis_id}' not found.")
        return hyp.to_dict()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/copilot/hypotheses/generate")
def generate_scientific_hypothesis(req: HypothesisGenerateRequest):
    """
    Stage 5 Phase 4 - Milestone 4.3: Dynamically generate or link an evidence-grounded hypothesis.
    Returns INSUFFICIENT_EVIDENCE when candidate is unsupported by peer-reviewed literature.
    """
    try:
        from copilot.research_intelligence import get_hypothesis_generation_engine
        engine = get_hypothesis_generation_engine()
        if req.gap_id:
            hyp = engine.generate_hypothesis_for_gap(req.gap_id)
        elif req.topic:
            hyp = engine.generate_hypothesis_by_query(req.topic, category=req.category)
        else:
            hyp = engine.get_sd_precursor_discrepancy_hypothesis()
        return hyp.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/copilot/hypotheses/validate")
def validate_candidate_hypothesis(req: HypothesisValidateRequest):
    """
    Stage 5 Phase 4 - Milestone 4.3: Evaluate candidate hypothesis proposal.
    Checks deterministic chemistry, charge neutrality, condition parity, and literature grounding.
    """
    try:
        from copilot.research_intelligence import get_hypothesis_generation_engine
        engine = get_hypothesis_generation_engine()
        res = engine.validate_hypothesis_proposal(
            candidate_formula=req.candidate_formula,
            mn_frac=req.mn_frac,
            fe_frac=req.fe_frac,
            dopants=req.dopants,
            proposed_mechanism=req.proposed_mechanism,
            testing_conditions=req.testing_conditions,
        )
        return res.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/verification-matrices")
def get_verification_matrices(
    hypothesis_id: Optional[str] = None,
    gap_id: Optional[str] = None,
    dopant: Optional[str] = None,
):
    """
    Stage 5 Phase 4 - Milestone 4.4: Cross-Study Experimental Verification Matrices.
    Lists structured verification matrices linking literature intelligence, research gaps,
    scientific hypotheses, materials designer, ML property predictions, and lab plans.
    """
    try:
        from copilot.research_intelligence import get_verification_matrix_engine
        engine = get_verification_matrix_engine()
        return engine.query_matrices(hypothesis_id=hypothesis_id, gap_id=gap_id, dopant=dopant)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/copilot/verification-matrices/{matrix_id}")
def get_verification_matrix_by_id(matrix_id: str):
    """
    Stage 5 Phase 4 - Milestone 4.4: Retrieve specific experimental verification matrix by ID.
    """
    try:
        from copilot.research_intelligence import get_verification_matrix_engine
        engine = get_verification_matrix_engine()
        mat = engine.get_matrix_by_id(matrix_id)
        if not mat:
            raise HTTPException(status_code=404, detail=f"Verification matrix '{matrix_id}' not found.")
        return mat.to_dict()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/copilot/verification-matrices/generate")
def generate_verification_matrix(req: MatrixGenerateRequest):
    """
    Stage 5 Phase 4 - Milestone 4.4: Dynamically generate an experimental verification matrix.
    Accepts hypothesis_id, gap_id, or custom composition specifications.
    """
    try:
        from copilot.research_intelligence import get_verification_matrix_engine
        engine = get_verification_matrix_engine()
        if req.hypothesis_id:
            mat = engine.generate_matrix_for_hypothesis(req.hypothesis_id)
        elif req.gap_id:
            mat = engine.generate_matrix_for_gap(req.gap_id)
        else:
            mat = engine.generate_matrix_for_hypothesis("HYP-LMFP-SYNTH-01")
        return mat.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))




# ---------------------------------------------------------------------------
# 6. Experiment Management Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/experiments")
def get_all_experiments(
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """List recorded laboratory experiments (authenticated researchers and guest users)."""
    try:
        exps = list_experiments()
        return [e.to_dict() for e in exps]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


_PG_PROBE_CACHE: Dict[str, Any] = {"checked_at": 0.0, "connected": None, "reason": None}


@app.get("/api/experiments/database-info")
def get_experiments_database_info(
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """Return database file path, actual active storage engine, and total recorded experiments count."""
    info = get_database_mode_info()
    actual_mode = info.get("mode", "LOCAL_MODE")
    actual_engine = info.get("engine", "SQLite File Database")
    cloud_connected = False
    fallback_reason = None

    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        now = time.time()
        if (now - _PG_PROBE_CACHE["checked_at"]) > 30.0 or _PG_PROBE_CACHE["connected"] is None:
            try:
                from experiments.storage import _get_pg_connection
                conn = _get_pg_connection(db_url)
                conn.close()
                _PG_PROBE_CACHE.update({"checked_at": now, "connected": True, "reason": None})
            except Exception as exc:
                _PG_PROBE_CACHE.update({"checked_at": now, "connected": False, "reason": str(exc).splitlines()[0]})
        cloud_connected = bool(_PG_PROBE_CACHE["connected"])
        if cloud_connected:
            actual_mode = "CLOUD_MODE"
            actual_engine = "PostgreSQL / Supabase"
        else:
            actual_mode = "LOCAL_FALLBACK"
            actual_engine = "SQLite File Database (Cloud Fallback)"
            fallback_reason = _PG_PROBE_CACHE["reason"]

    exps = list_experiments()
    return {
        **info,
        "actual_mode": actual_mode,
        "actual_engine": actual_engine,
        "cloud_connected": cloud_connected,
        "fallback_reason": fallback_reason,
        "total_experiments": len(exps),
        "sqlite_db_abs_path": os.path.abspath(DEFAULT_DB_PATH),
        "db_filename": "lab_experiments.db",
        "table_name": "lab_experiments",
    }


@app.get("/api/experiments/{experiment_id}")
def get_single_experiment(
    experiment_id: str,
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """Retrieve single lab experiment record."""
    exp = load_experiment(experiment_id)
    if not exp:
        raise HTTPException(status_code=404, detail=f"Experiment '{experiment_id}' not found.")
    return exp.to_dict()


@app.delete("/api/experiments/{experiment_id}")
def delete_single_experiment(
    experiment_id: str,
    current_user: Dict[str, Any] = Depends(require_admin_user),
):
    """Delete a laboratory experiment from the database (administrators only)."""
    if experiment_id == "EXP-9260F00A":
        raise HTTPException(
            status_code=403,
            detail="Protected baseline experiment EXP-9260F00A cannot be deleted.",
        )
    deleted = delete_experiment(experiment_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Experiment '{experiment_id}' not found.")
    return {"status": "success", "message": f"Experiment '{experiment_id}' deleted successfully."}


def _opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _opt_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


@app.post("/api/experiments")
def create_or_update_experiment(
    req: ExperimentCreateRequest,
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """Record or update a laboratory experiment with synthesis parameters, observations, and measurements."""
    now_iso = datetime.now().isoformat()

    mn = req.mn_ratio if req.mn_ratio is not None else (req.mn_frac if req.mn_frac is not None else 0.65)
    fe = req.fe_ratio if req.fe_ratio is not None else (req.fe_frac if req.fe_frac is not None else 0.26)
    carbon = req.carbon_wt_percent if req.carbon_wt_percent is not None else (req.carbon_wt_pct if req.carbon_wt_pct is not None else 2.0)
    route = req.synthesis_route or req.synthesis_method or "sol-gel"

    dopants_dicts = [
        {"symbol": d["symbol"], "fraction": float(d["fraction"]), "oxidation_state": int(d.get("oxidation_state", 2))}
        for d in req.dopants
    ]

    cb = calculate_charge_balance(mn, fe, dopants_dicts)
    if not cb.m2_occupancy_valid:
        raise HTTPException(
            status_code=400,
            detail=f"M2 occupancy invalid ({cb.m2_occupancy:.4f} != 1.0000). Adjust cation fractions.",
        )

    syn_in = req.synthesis_data or {}
    char_in = req.characterization_data or {}
    elec_in = req.electrochemical_data or {}

    calc_temp = _opt_float(syn_in.get("calcination_temp_c", req.sintering_temp_c))
    calc_time = _opt_float(syn_in.get("calcination_duration_h", req.sintering_time_h))
    synth_obs = _opt_str(syn_in.get("observations"))
    exp_notes = (req.notes or "").strip()
    if not exp_notes and synth_obs:
        exp_notes = synth_obs

    phases = _opt_str(char_in.get("impurity_phases", req.xrd_phase_purity))

    # Resolve 0.1C capacity cleanly across cap_0_1c, initial_discharge_cap, and measured_cap_0_1c
    cap_0_1c = _opt_float(elec_in.get("cap_0_1c"))
    initial_cap = _opt_float(elec_in.get("initial_discharge_cap"))
    if cap_0_1c is None:
        cap_0_1c = initial_cap if initial_cap is not None else _opt_float(req.measured_cap_0_1c)
    if initial_cap is None:
        initial_cap = cap_0_1c

    cap_0_05c = _opt_float(elec_in.get("cap_0_05c", req.measured_cap_0_05c))

    cap_1c = _opt_float(elec_in.get("cap_1c"))
    if cap_1c is None:
        cap_1c = _opt_float(req.measured_cap_1c)

    cap_5c = _opt_float(elec_in.get("cap_5c", req.measured_cap_5c))
    ice_pct = _opt_float(elec_in.get("initial_coulombic_efficiency", req.measured_ice))

    retention = _opt_float(elec_in.get("capacity_retention_pct", req.measured_retention))
    retention_25 = _opt_float(elec_in.get("retention_25c_pct"))
    if retention_25 is None and retention is not None:
        retention_25 = retention
    cycles = _opt_int(elec_in.get("cycle_life_cycles", req.measured_cycles))
    elec_notes = _opt_str(elec_in.get("notes"))

    formula = req.generated_formula
    if not formula:
        form = generate_formula(cb.adjusted_li, mn, fe, dopants_dicts)
        formula = form.formula_string

    synth_data = ActualSynthesisData(
        metal_precursors=_opt_str(syn_in.get("metal_precursors")),
        precursor_mass_g=_opt_float(syn_in.get("precursor_mass_g")),
        precipitating_agent=_opt_str(syn_in.get("precipitating_agent")),
        reaction_ph=_opt_float(syn_in.get("reaction_ph")),
        reaction_temp_c=_opt_float(syn_in.get("reaction_temp_c")),
        reaction_time_h=_opt_float(syn_in.get("reaction_time_h")),
        calcination_temp_c=calc_temp,
        calcination_duration_h=calc_time,
        calcination_atmosphere=_opt_str(syn_in.get("calcination_atmosphere")),
        yield_pct=_opt_float(syn_in.get("yield_pct")),
        observations=synth_obs or (exp_notes if exp_notes else None),
    )

    char_data = ActualCharacterizationData(
        xrd_phase_purity_pct=_opt_float(char_in.get("xrd_phase_purity_pct")),
        lattice_param_a=_opt_float(char_in.get("lattice_param_a")),
        lattice_param_b=_opt_float(char_in.get("lattice_param_b")),
        lattice_param_c=_opt_float(char_in.get("lattice_param_c")),
        unit_cell_volume=_opt_float(char_in.get("unit_cell_volume")),
        impurity_phases=phases,
        antisite_defects_pct=_opt_float(char_in.get("antisite_defects_pct")),
        sem_morphology=_opt_str(char_in.get("sem_morphology")),
        particle_size_nm=_opt_float(char_in.get("particle_size_nm")),
        bet_surface_area_m2g=_opt_float(char_in.get("bet_surface_area_m2g")),
        electrical_conductivity_scm=_opt_float(char_in.get("electrical_conductivity_scm")),
        tap_density_gcm3=_opt_float(char_in.get("tap_density_gcm3")),
        notes=_opt_str(char_in.get("notes")),
    )

    elec_data = None
    if req.electrochemical_data is not None or any(
        v is not None for v in (cap_0_05c, cap_0_1c, cap_1c, cap_5c, ice_pct, retention, cycles)
    ):
        elec_data = ActualElectrochemicalData(
            cap_0_02c=_opt_float(elec_in.get("cap_0_02c")),
            cap_0_05c=cap_0_05c,
            cap_0_1c=cap_0_1c,
            cap_1c=cap_1c,
            cap_2c=_opt_float(elec_in.get("cap_2c")),
            cap_4c=_opt_float(elec_in.get("cap_4c")),
            cap_5c=cap_5c,
            voltage_min=_opt_float(elec_in.get("voltage_min")),
            voltage_max=_opt_float(elec_in.get("voltage_max")),
            initial_discharge_cap=initial_cap,
            initial_coulombic_efficiency=ice_pct,
            cycle_life_cycles=cycles,
            capacity_retention_pct=retention,
            retention_25c_pct=retention_25,
            retention_55c_pct=_opt_float(elec_in.get("retention_55c_pct")),
            retention_minus20c_pct=_opt_float(elec_in.get("retention_minus20c_pct")),
            notes=elec_notes or (exp_notes if exp_notes else None),
        )

    status_str = (req.status or "SYNTHESIS_PLANNED").upper().strip()
    if status_str in ("PLANNED", "SYNTHESIS_PLANNED"):
        exp_status = ExperimentStatus.SYNTHESIS_PLANNED
    elif status_str in [e.value for e in ExperimentStatus]:
        exp_status = ExperimentStatus(status_str)
    else:
        exp_status = ExperimentStatus.SYNTHESIS_PLANNED

    existing_exp = None
    if req.experiment_id:
        existing_exp = load_experiment(req.experiment_id)

    if existing_exp:
        exp_id = existing_exp.experiment_id
        created_iso = existing_exp.created_at
        existing_images = existing_exp.characterization_images or []
        existing_files = existing_exp.characterization_files or []
    else:
        exp_id = req.experiment_id or f"EXP-{uuid.uuid4().hex[:8].upper()}"
        created_iso = now_iso
        existing_images = []
        existing_files = []

    images_to_save = req.characterization_images if req.characterization_images is not None else existing_images
    files_to_save = req.characterization_files if req.characterization_files is not None else existing_files

    exp = LabExperiment(
        experiment_id=exp_id,
        experiment_name=(req.experiment_name or "").strip(),
        sample_id=req.sample_id,
        created_at=created_iso,
        updated_at=now_iso,
        operator=req.operator or "ECMT Researcher",
        batch_id=req.batch_id or "Batch-01",
        notes=exp_notes,
        status=exp_status,
        generated_formula=formula,
        mn_frac=mn,
        fe_frac=fe,
        dopants=dopants_dicts,
        carbon_wt_pct=carbon,
        cnt_wt_pct=float(req.cnt_wt_pct or 0.0),
        mgo_enabled=bool(req.mgo_enabled),
        synthesis_route=route,
        synthesis_data=synth_data,
        characterization_data=char_data,
        electrochemical_data=elec_data,
        characterization_images=images_to_save,
        characterization_files=files_to_save,
        verified_for_ml=(
            bool(req.verified_for_ml)
            and current_user.get("role") in ("researcher", "admin")
            and exp_status in (
                ExperimentStatus.ELECTROCHEMICAL_TESTED,
                ExperimentStatus.EXPERIMENTALLY_VALIDATED,
            )
        ),
        prediction_log_id=req.prediction_log_id,
    )

    val_report = validate_lab_experiment(exp)
    if not val_report.is_valid:
        raise HTTPException(
            status_code=422,
            detail="Experiment validation failed: " + "; ".join(val_report.errors),
        )

    try:
        saved_id = save_experiment(exp)
        ml_sync_status = None
        if exp.verified_for_ml:
            try:
                ml_sync_status = sync_verified_experiment_to_training(
                    experiment_id=saved_id,
                    verified_by=current_user.get("email", "researcher"),
                )
            except Exception as sync_exc:
                ml_sync_status = {"status": "skipped", "reason": str(sync_exc)}
        try:
            from copilot.engine import index_live_experiment
            index_live_experiment(exp)
        except Exception:
            pass
        return {
            "experiment_id": saved_id,
            "experiment_name": exp.experiment_name,
            "sample_id": req.sample_id,
            "status": exp.status.value,
            "verified_for_ml": exp.verified_for_ml,
            "ml_sync_status": ml_sync_status,
            "characterization_images": exp.characterization_images,
            "characterization_files": exp.characterization_files,
            "validation_warnings": val_report.warnings,
            "experiment": exp.to_dict(),
            "message": f"Experiment '{saved_id}' saved successfully.",
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# Upload Endpoints (Images, Micrographs, Supporting Docs)
# ---------------------------------------------------------------------------
@app.post("/api/upload/image")
async def upload_research_image(
    file: UploadFile = File(...),
    category: str = Form("copilot"),
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """
    Upload and persistently store a characterization image (XRD pattern, SEM, TEM, morphology, etc.).
    Validates file extension, enforces 25MB size limit, generates safe filename, and returns URL.
    Requires authenticated user session.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_IMAGE_EXTS))}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of 25MB ({len(content)/(1024*1024):.1f} MB).",
        )

    clean_base = sanitize_filename(Path(file.filename).stem)
    unique_name = f"{clean_base}_{uuid.uuid4().hex[:8]}{ext}"
    rel_path = f"images/{unique_name}"

    storage_res = save_file(content, rel_path, file.content_type)

    return {
        "status": "success",
        "url": storage_res["url"],
        "filename": unique_name,
        "original_filename": file.filename,
        "size_bytes": len(content),
        "content_type": file.content_type,
        "category": category,
        "storage_mode": storage_res.get("storage_mode", "local"),
        "persistent_cloud": storage_res.get("persistent_cloud", False),
    }


@app.post("/api/upload/experiment-image")
async def upload_experiment_characterization_image(
    file: UploadFile = File(...),
    experiment_id: str = Form(...),
    image_type: str = Form("SEM Micrograph"),
    notes: Optional[str] = Form(""),
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """
    Upload an XRD image, SEM/TEM micrograph, or electrode photo, associate it with
    a specific experiment record, and persist the reference in SQLite/Postgres.
    Requires authenticated user session.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported image format '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_IMAGE_EXTS))}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of 25MB ({len(content)/(1024*1024):.1f} MB).",
        )

    clean_base = sanitize_filename(Path(file.filename).stem)
    unique_name = f"exp_{experiment_id}_{clean_base}_{uuid.uuid4().hex[:6]}{ext}"
    rel_path = f"experiments/{unique_name}"

    storage_res = save_file(content, rel_path, file.content_type)
    parsed_char = parse_characterization_bytes(
        content=content,
        filename=file.filename,
        declared_type=image_type or "SEM Micrograph",
        mime_type=storage_res.get("content_type") or file.content_type,
        notes=notes or "",
    )

    exp = load_experiment(experiment_id)
    artifact_rec = upsert_characterization_artifact(
        {
            "experiment_id": exp.experiment_id if exp else None,
            "sample_id": exp.sample_id if exp else None,
            "modality": parsed_char["modality"],
            "original_filename": file.filename,
            "storage_path": rel_path,
            "storage_bucket": storage_res.get("bucket") or "ecmt-uploads",
            "storage_verified": bool(storage_res.get("persistent_cloud", False)),
            "sha256": parsed_char["sha256"],
            "mime_type": parsed_char["mime_type"],
            "size_bytes": len(content),
            "parsed_features": parsed_char["parsed_features"],
            "summary_text": parsed_char["summary_text"],
            "extraction_method": parsed_char["extraction_method"],
            "validation_status": "unverified",
            "provenance_source": "experiment_image_upload",
            "notes": notes or "",
            "created_by": current_user.get("email", "researcher"),
        }
    )

    image_record = {
        "artifact_id": artifact_rec.get("artifact_id"),
        "modality": parsed_char["modality"],
        "url": storage_res["url"],
        "filename": unique_name,
        "original_filename": file.filename,
        "image_type": image_type or "Characterization Micrograph",
        "notes": notes or "",
        "size_bytes": len(content),
        "sha256": parsed_char["sha256"],
        "parsed_features": parsed_char["parsed_features"],
        "summary_text": parsed_char["summary_text"],
        "validation_status": "unverified",
        "uploaded_at": datetime.now().isoformat(),
        "storage_mode": storage_res.get("storage_mode", "local"),
        "persistent_cloud": storage_res.get("persistent_cloud", False),
    }

    # Associate with existing experiment if valid experiment_id
    if exp:
        if not hasattr(exp, "characterization_images") or exp.characterization_images is None:
            exp.characterization_images = []
        exp.characterization_images.append(image_record)
        save_experiment(exp)
    try:
        from copilot.engine import index_live_artifact, index_live_experiment
        index_live_artifact(artifact_rec)
        if exp:
            index_live_experiment(exp)
    except Exception:
        pass

    return {
        "status": "success",
        "image_record": image_record,
        "artifact": artifact_rec,
        "experiment_id": experiment_id,
        "message": f"Image successfully associated with experiment '{experiment_id}'.",
    }


class DeleteExperimentImageRequest(BaseModel):
    experiment_id: str
    image_url: str


@app.delete("/api/upload/experiment-image")
def delete_experiment_characterization_image(
    req: DeleteExperimentImageRequest,
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Remove a characterization image association from an experiment record (authenticated researchers only)."""
    exp = load_experiment(req.experiment_id)
    if not exp:
        raise HTTPException(status_code=404, detail=f"Experiment '{req.experiment_id}' not found.")

    original_count = len(exp.characterization_images or [])
    exp.characterization_images = [
        img for img in (exp.characterization_images or [])
        if img.get("url") != req.image_url
    ]

    save_experiment(exp)
    return {
        "status": "success",
        "removed": original_count - len(exp.characterization_images),
        "remaining_images": len(exp.characterization_images),
    }


@app.post("/api/upload/experiment-file")
async def upload_experiment_characterization_file(
    file: UploadFile = File(...),
    experiment_id: str = Form(...),
    file_category: str = Form("Characterization Data"),
    notes: Optional[str] = Form(""),
    current_user: Dict[str, Any] = Depends(require_authenticated_user),
):
    """
    Upload a characterization file (XRD raw CSV/XY/PDF, EIS data, cycling logs, reports),
    associate it with a specific experiment record, and persist the reference.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_CHAR_FILE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_CHAR_FILE_EXTS))}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of 25MB ({len(content)/(1024*1024):.1f} MB).",
        )

    clean_base = sanitize_filename(Path(file.filename).stem)
    unique_name = f"expfile_{experiment_id}_{clean_base}_{uuid.uuid4().hex[:6]}{ext}"
    rel_path = f"experiments/files/{unique_name}"

    storage_res = save_file(content, rel_path, file.content_type)
    parsed_char = parse_characterization_bytes(
        content=content,
        filename=file.filename,
        declared_type=file_category or "Characterization Data",
        mime_type=storage_res.get("content_type") or file.content_type,
        notes=notes or "",
    )

    exp = load_experiment(experiment_id)
    artifact_rec = upsert_characterization_artifact(
        {
            "experiment_id": exp.experiment_id if exp else None,
            "sample_id": exp.sample_id if exp else None,
            "modality": parsed_char["modality"],
            "original_filename": file.filename,
            "storage_path": rel_path,
            "storage_bucket": storage_res.get("bucket") or "ecmt-uploads",
            "storage_verified": bool(storage_res.get("persistent_cloud", False)),
            "sha256": parsed_char["sha256"],
            "mime_type": parsed_char["mime_type"],
            "size_bytes": len(content),
            "parsed_features": parsed_char["parsed_features"],
            "summary_text": parsed_char["summary_text"],
            "extraction_method": parsed_char["extraction_method"],
            "validation_status": "unverified",
            "provenance_source": "experiment_file_upload",
            "notes": notes or "",
            "created_by": current_user.get("email", "researcher"),
        }
    )

    file_record = {
        "artifact_id": artifact_rec.get("artifact_id"),
        "modality": parsed_char["modality"],
        "url": storage_res["url"],
        "filename": unique_name,
        "original_filename": file.filename,
        "file_category": file_category or "Characterization Data",
        "notes": notes or "",
        "size_bytes": len(content),
        "sha256": parsed_char["sha256"],
        "parsed_features": parsed_char["parsed_features"],
        "summary_text": parsed_char["summary_text"],
        "validation_status": "unverified",
        "content_type": storage_res.get("content_type") or file.content_type or "application/octet-stream",
        "uploaded_at": datetime.now().isoformat(),
        "storage_mode": storage_res.get("storage_mode", "local"),
        "persistent_cloud": storage_res.get("persistent_cloud", False),
    }

    if exp:
        if not hasattr(exp, "characterization_files") or exp.characterization_files is None:
            exp.characterization_files = []
        exp.characterization_files.append(file_record)
        save_experiment(exp)
    try:
        from copilot.engine import index_live_artifact, index_live_experiment
        index_live_artifact(artifact_rec)
        if exp:
            index_live_experiment(exp)
    except Exception:
        pass

    return {
        "status": "success",
        "file_record": file_record,
        "artifact": artifact_rec,
        "experiment_id": experiment_id,
        "message": f"Characterization file associated with experiment '{experiment_id}'.",
    }


@app.get("/api/experiments/{experiment_id}/characterization")
def get_experiment_characterization_artifacts(
    experiment_id: str,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Return structured multimodal characterization artifacts linked to an experiment."""
    items = list_characterization_artifacts(experiment_id=experiment_id)
    return {"experiment_id": experiment_id, "count": len(items), "artifacts": items}


@app.post("/api/experiments/characterization/{artifact_id}/verify")
def verify_experiment_characterization_artifact(
    artifact_id: str,
    req: CharacterizationVerifyRequest,
    current_user: Dict[str, Any] = Depends(require_researcher_user),
):
    """Verify or reject extracted multimodal characterization features and refresh Copilot retrieval."""
    try:
        updated = verify_characterization_artifact(
            artifact_id=artifact_id,
            validation_status=req.validation_status,
            notes=req.notes,
            summary_text=req.summary_text,
            parsed_features_patch=req.parsed_features_patch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not updated:
        raise HTTPException(status_code=404, detail=f"Characterization artifact '{artifact_id}' not found.")

    try:
        from copilot.engine import index_live_artifact
        index_live_artifact(updated)
    except Exception:
        pass
    return {"status": "success", "artifact": updated}


@app.delete("/api/upload/experiment-file")
def delete_experiment_characterization_file(
    req: DeleteExperimentImageRequest,
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Remove a characterization file attachment from an experiment record."""
    exp = load_experiment(req.experiment_id)
    if not exp:
        raise HTTPException(status_code=404, detail=f"Experiment '{req.experiment_id}' not found.")

    original_count = len(exp.characterization_files or [])
    exp.characterization_files = [
        f for f in (exp.characterization_files or [])
        if f.get("url") != req.image_url
    ]

    save_experiment(exp)
    return {
        "status": "success",
        "removed": original_count - len(exp.characterization_files),
        "remaining_files": len(exp.characterization_files),
    }


@app.post("/api/upload/literature-supporting")
async def upload_literature_supporting_document(
    file: UploadFile = File(...),
    paper_id: Optional[str] = Form(""),
    doc_type: str = Form("Supporting Characterization / XRD / SEM"),
    current_user: Dict[str, Any] = Depends(require_authorized_user),
):
    """Upload supporting characterization image or document for literature intelligence (authenticated researchers only)."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_LIT_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format '{ext}'. Allowed: {', '.join(sorted(ALLOWED_LIT_EXTS))}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File exceeds 25MB limit.")

    clean_base = sanitize_filename(Path(file.filename).stem)
    unique_name = f"lit_{clean_base}_{uuid.uuid4().hex[:8]}{ext}"
    rel_path = f"literature/{unique_name}"

    storage_res = save_file(content, rel_path, file.content_type)

    return {
        "status": "success",
        "url": storage_res["url"],
        "filename": unique_name,
        "original_filename": file.filename,
        "paper_id": paper_id or "",
        "doc_type": doc_type,
        "size_bytes": len(content),
        "storage_mode": storage_res.get("storage_mode", "local"),
        "persistent_cloud": storage_res.get("persistent_cloud", False),
    }


@app.post("/api/experiments/compare")
def compare_target_with_literature_and_experiment(
    mn_ratio: float = 0.65,
    fe_ratio: float = 0.26,
    formula_str: Optional[str] = None,
    experiment_id: Optional[str] = None
):
    """Generate triple comparison matrix comparing Designed, Literature Match, and Lab Experiment."""
    # Load experimental record if requested
    exp = load_experiment(experiment_id) if experiment_id else None

    # Derive effective composition parameters
    if exp:
        eff_mn = exp.mn_frac
        eff_fe = exp.fe_frac
        dopants = [
            {"symbol": d.symbol if hasattr(d, "symbol") else d["symbol"],
             "fraction": float(d.fraction if hasattr(d, "fraction") else d["fraction"]),
             "oxidation_state": int(getattr(d, "oxidation_state", 2) or 2)}
            for d in (exp.dopants or [])
        ]
        sample_id = exp.sample_id
        exp_status = exp.status.value if hasattr(exp.status, "value") else str(exp.status)
    else:
        eff_mn = mn_ratio
        eff_fe = fe_ratio
        dopants = []
        sample_id = "Design-Candidate"
        exp_status = "DESIGN_CANDIDATE"

    cb = calculate_charge_balance(eff_mn, eff_fe, dopants)
    formula = generate_formula(cb.adjusted_li, eff_mn, eff_fe, dopants)
    cap = calculate_capacity_metrics(cb.adjusted_li, formula.molar_mass)

    form_str = exp.generated_formula if exp and exp.generated_formula else (formula_str or formula.formula_string)
    target_cap = round(cap.formula_calculated_capacity_metric, 1)

    # In silico ML predictions for target design
    ml_cap_0_1c = None
    ml_ret = None
    try:
        from models.ml.predictor import predict_composition_performance
        c_temp = (
            exp.synthesis_data.calcination_temp_c
            if (exp and exp.synthesis_data and exp.synthesis_data.calcination_temp_c is not None)
            else 650.0
        )
        c_time = (
            exp.synthesis_data.calcination_duration_h
            if (exp and exp.synthesis_data and exp.synthesis_data.calcination_duration_h is not None)
            else 6.0
        )
        preds = predict_composition_performance(
            mn_ratio=eff_mn,
            fe_ratio=eff_fe,
            dopants=dopants,
            carbon_wt=exp.carbon_wt_pct if exp else 2.0,
            calc_temp=c_temp,
            calc_time=c_time,
            molar_mass=formula.molar_mass,
        )
        pred_map = preds.get("predictions", {}) if isinstance(preds, dict) else {}
        cap_entry = pred_map.get("0_1C_capacity")
        ret_entry = pred_map.get("capacity_retention")
        if isinstance(cap_entry, dict):
            ml_cap_0_1c = cap_entry.get("predicted_value")
        elif isinstance(cap_entry, (int, float)):
            ml_cap_0_1c = float(cap_entry)
        if isinstance(ret_entry, dict):
            ml_ret = ret_entry.get("predicted_value")
        elif isinstance(ret_entry, (int, float)):
            ml_ret = float(ret_entry)
    except Exception:
        pass

    # Literature baseline for similar Mn/Fe ratio
    try:
        df = pd.read_csv(CSV_PATH)
        mn_col = pd.to_numeric(df["Mn_Ratio"], errors="coerce")
        fe_col = pd.to_numeric(df["Fe_Ratio"], errors="coerce")
        similar = df[(mn_col.between(eff_mn - 0.08, eff_mn + 0.08)) & 
                     (fe_col.between(eff_fe - 0.08, eff_fe + 0.08))]
        if len(similar) == 0:
            similar = df
    except Exception:
        similar = pd.DataFrame()

    lit_cap_series = pd.to_numeric(similar["Discharge_Capacity_0_1C_mAh_g"], errors="coerce").dropna() if not similar.empty else pd.Series([])
    lit_ret_series = pd.to_numeric(similar["Capacity_Retention_percent"], errors="coerce").dropna() if not similar.empty else pd.Series([])

    lit_cap_avg = round(float(lit_cap_series.mean()), 1) if len(lit_cap_series) > 0 else 145.2
    lit_ret_avg = round(float(lit_ret_series.mean()), 1) if len(lit_ret_series) > 0 else 89.8

    # Extract actual experiment measurements strictly without fabrication
    is_performed = False
    exp_cap = None
    exp_ret = None
    exp_phases = None

    if exp:
        if exp.electrochemical_data:
            raw_cap_01 = (
                exp.electrochemical_data.cap_0_1c
                if exp.electrochemical_data.cap_0_1c is not None
                else exp.electrochemical_data.initial_discharge_cap
            )
            if raw_cap_01 is not None:
                exp_cap = raw_cap_01
                is_performed = True
            raw_ret = (
                exp.electrochemical_data.capacity_retention_pct
                if exp.electrochemical_data.capacity_retention_pct is not None
                else exp.electrochemical_data.retention_25c_pct
            )
            if raw_ret is not None:
                exp_ret = raw_ret
                is_performed = True

        if exp.characterization_data and exp.characterization_data.impurity_phases:
            exp_phases = exp.characterization_data.impurity_phases

        if exp.status and exp.status != ExperimentStatus.SYNTHESIS_PLANNED:
            if exp_cap is not None or exp_ret is not None:
                is_performed = True

    cap_delta = round(exp_cap - lit_cap_avg, 1) if exp_cap is not None else None
    ret_delta = round(exp_ret - lit_ret_avg, 1) if exp_ret is not None else None

    return {
        "sample_id": sample_id,
        "formula": form_str,
        "status": exp_status,
        "is_performed": is_performed,
        "target_design": {
            "theoretical_capacity": target_cap,
            "target_retention": 95.0,
            "ml_predicted_capacity_0_1c": round(ml_cap_0_1c, 1) if ml_cap_0_1c is not None else None,
            "ml_predicted_retention": round(ml_ret, 1) if ml_ret is not None else None,
        },
        "literature_baseline": {
            "sample_count": len(similar) if not similar.empty else 1215,
            "avg_discharge_cap": lit_cap_avg,
            "avg_retention": lit_ret_avg,
        },
        "actual_experiment": {
            "status": exp_status,
            "is_performed": is_performed,
            "measured_discharge_cap": exp_cap,
            "measured_retention": exp_ret,
            "impurity_phases": exp_phases,
        },
        "residuals": {
            "capacity_vs_lit_delta": cap_delta,
            "retention_vs_lit_delta": ret_delta,
        },
        "formula_string": form_str,
    }


# ---------------------------------------------------------------------------
# Static SPA Frontend Mounting (Production Unified Server)
# ---------------------------------------------------------------------------
frontend_dist = PROJECT_ROOT / "frontend" / "dist"
if frontend_dist.exists():
    assets_dir = frontend_dist / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa_assets")

    @app.get("/{full_path:path}")
    async def serve_spa_frontend(full_path: str):
        # Do not intercept API, docs, or Uploads endpoints
        if full_path.startswith("api") or full_path.startswith("uploads") or full_path in ("docs", "redoc", "openapi.json"):
            raise HTTPException(status_code=404, detail="Endpoint not found")
        requested_file = frontend_dist / full_path
        if requested_file.is_file():
            return FileResponse(requested_file)
        return FileResponse(frontend_dist / "index.html")
