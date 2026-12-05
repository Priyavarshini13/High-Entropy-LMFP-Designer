"""
Cloud Storage Helper for ECMT AI.

Provides unified private file storage:
1. Supabase Free Object Storage (Private 1GB cloud bucket with signed URLs & authenticated proxy).
2. Local Disk Fallback (Persistent local folder `data/uploads/` for local desktop / development runs).
"""

import os
import hashlib
import mimetypes
from pathlib import Path
from typing import Dict, Any, Optional, Tuple
from urllib.parse import quote
import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOCAL_UPLOAD_DIR = PROJECT_ROOT / "data" / "uploads"

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_KEY", "")
SUPABASE_BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "ecmt-uploads")


def _get_supabase_url(override: Optional[str] = None) -> str:
    if override is not None:
        return override.rstrip("/")
    return (os.environ.get("SUPABASE_URL") or SUPABASE_URL or "").rstrip("/")


def _get_supabase_key(override: Optional[str] = None) -> str:
    if override is not None:
        return override
    return (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_KEY")
        or SUPABASE_KEY
        or ""
    )


def _get_supabase_bucket(override: Optional[str] = None) -> str:
    if override is not None:
        return override
    return os.environ.get("SUPABASE_STORAGE_BUCKET") or SUPABASE_BUCKET or "ecmt-uploads"


def build_supabase_headers(key: Optional[str] = None, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """
    Build compatible Supabase REST headers for both legacy JWT keys and new opaque `sb_secret_` keys.
    New `sb_secret_` keys must be passed via `apikey` without an invalid `Authorization: Bearer` JWT header.
    """
    resolved_key = _get_supabase_key(key)
    headers: Dict[str, str] = {"apikey": resolved_key}
    if resolved_key and not resolved_key.startswith(("sb_secret_", "sb_publishable_")):
        headers["Authorization"] = f"Bearer {resolved_key}"
    if extra:
        headers.update(extra)
    return headers


def verify_ml_storage_ready(
    bucket: Optional[str] = None,
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Explicitly verify that the private Supabase Storage bucket exists and is accessible.
    Never creates or silently falls back to local disk.
    """
    url = _get_supabase_url(supabase_url)
    key = _get_supabase_key(supabase_key)
    bucket_name = _get_supabase_bucket(bucket)

    if not url or not key:
        return {
            "ready": False,
            "bucket": bucket_name,
            "reason": "SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY/SUPABASE_KEY is not configured.",
            "has_service_role_key": bool(os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
        }

    check_url = f"{url}/storage/v1/bucket/{bucket_name}"
    try:
        res = requests.get(check_url, headers=build_supabase_headers(key), timeout=8)
        if res.status_code != 200:
            return {
                "ready": False,
                "bucket": bucket_name,
                "status_code": res.status_code,
                "reason": f"Bucket check failed (HTTP {res.status_code}): {res.text[:200]}",
                "has_service_role_key": bool(os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
            }
        meta = res.json() if res.content else {}
        if meta.get("public") is True:
            return {
                "ready": False,
                "bucket": bucket_name,
                "status_code": 200,
                "is_public": True,
                "reason": f"Bucket '{bucket_name}' is public=True; private bucket (public=false) required.",
            }
        return {
            "ready": True,
            "bucket": bucket_name,
            "status_code": 200,
            "is_private": True,
            "has_service_role_key": bool(os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
        }
    except Exception as exc:
        return {
            "ready": False,
            "bucket": bucket_name,
            "reason": f"Storage verification request error: {exc}",
            "has_service_role_key": bool(os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
        }


def upload_verified_bytes(
    relative_path: str,
    content: bytes,
    content_type: str = "application/octet-stream",
    bucket: Optional[str] = None,
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Upload bytes to private Supabase Storage and immediately verify by downloading
    and comparing byte length and SHA-256 checksum. Raises RuntimeError on failure.
    """
    url = _get_supabase_url(supabase_url)
    key = _get_supabase_key(supabase_key)
    bucket_name = _get_supabase_bucket(bucket)
    clean_path = relative_path.replace("\\", "/").lstrip("/")
    if not url or not key:
        raise RuntimeError("Supabase Storage credentials missing for verified artifact upload.")

    expected_sha256 = hashlib.sha256(content).hexdigest()
    encoded_path = quote(clean_path, safe="/")
    object_url = f"{url}/storage/v1/object/{bucket_name}/{encoded_path}"

    upload_headers = build_supabase_headers(
        key,
        {"Content-Type": content_type, "x-upsert": "true"},
    )
    res = requests.post(object_url, headers=upload_headers, data=content, timeout=30)
    if res.status_code not in (200, 201):
        raise RuntimeError(f"Artifact upload failed for '{clean_path}' (HTTP {res.status_code}): {res.text[:200]}")

    verify_res = requests.get(object_url, headers=build_supabase_headers(key), timeout=30)
    if verify_res.status_code != 200:
        raise RuntimeError(
            f"Post-upload readback failed for '{clean_path}' (HTTP {verify_res.status_code})."
        )
    actual_sha256 = hashlib.sha256(verify_res.content).hexdigest()
    if actual_sha256 != expected_sha256 or len(verify_res.content) != len(content):
        raise RuntimeError(
            f"SHA-256 verification mismatch for '{clean_path}' (expected {expected_sha256[:12]}, got {actual_sha256[:12]})."
        )

    return {
        "storage_path": clean_path,
        "bucket": bucket_name,
        "size_bytes": len(content),
        "sha256": expected_sha256,
        "verified": True,
    }


def download_verified_bytes(
    relative_path: str,
    expected_sha256: Optional[str] = None,
    bucket: Optional[str] = None,
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
) -> bytes:
    """Download an object from private Supabase Storage and verify optional SHA-256 checksum."""
    url = _get_supabase_url(supabase_url)
    key = _get_supabase_key(supabase_key)
    bucket_name = _get_supabase_bucket(bucket)
    clean_path = relative_path.replace("\\", "/").lstrip("/")
    if not url or not key:
        raise RuntimeError("Supabase Storage credentials missing for artifact download.")

    encoded_path = quote(clean_path, safe="/")
    object_url = f"{url}/storage/v1/object/{bucket_name}/{encoded_path}"
    res = requests.get(object_url, headers=build_supabase_headers(key), timeout=30)
    if res.status_code != 200:
        raise RuntimeError(f"Failed downloading '{clean_path}' (HTTP {res.status_code}): {res.text[:200]}")
    if expected_sha256:
        actual_sha256 = hashlib.sha256(res.content).hexdigest()
        if actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"Downloaded checksum mismatch for '{clean_path}' (expected {expected_sha256[:12]}, got {actual_sha256[:12]})."
            )
    return res.content


def is_supabase_storage_configured() -> bool:
    """Return True if Supabase storage credentials are configured in environment."""
    return bool(_get_supabase_url() and _get_supabase_key())


def get_storage_status() -> Dict[str, Any]:
    """Return current storage backend status and metadata."""
    url = _get_supabase_url()
    bucket_name = _get_supabase_bucket()
    if is_supabase_storage_configured():
        return {
            "mode": "supabase_object_storage",
            "provider": "Supabase Storage (Private Bucket)",
            "bucket": bucket_name,
            "is_private": True,
            "access_control": "signed_url_and_backend_authorization",
            "persistent_cloud": True,
            "supabase_url": url,
        }
    return {
        "mode": "local_disk",
        "provider": "Local Disk Storage (data/uploads)",
        "bucket": "local",
        "is_private": True,
        "access_control": "backend_session_authorization",
        "persistent_cloud": False,
        "local_path": str(LOCAL_UPLOAD_DIR),
    }


def ensure_supabase_bucket_exists() -> bool:
    """Check if the Supabase storage bucket exists; if not, create it as a PRIVATE bucket."""
    if not is_supabase_storage_configured():
        return False

    url = _get_supabase_url()
    bucket_name = _get_supabase_bucket()
    headers = build_supabase_headers(extra={"Content-Type": "application/json"})
    check_url = f"{url}/storage/v1/bucket/{bucket_name}"

    try:
        res = requests.get(check_url, headers=headers, timeout=5)
        if res.status_code == 200:
            return True

        # Bucket does not exist: create strictly PRIVATE bucket (public: False)
        create_url = f"{url}/storage/v1/bucket"
        payload = {
            "id": bucket_name,
            "name": bucket_name,
            "public": False,  # Strict private access
            "file_size_limit": 26214400,  # 25MB
            "allowed_mime_types": [
                "image/png", "image/jpeg", "image/webp", "image/tiff",
                "application/pdf", "text/csv", "text/plain", "application/json",
                "application/octet-stream",
            ],
        }
        res_create = requests.post(create_url, headers=headers, json=payload, timeout=5)
        return res_create.status_code in (200, 201)
    except Exception:
        return False


def generate_signed_url(clean_path: str, expires_in_seconds: int = 86400) -> Optional[str]:
    """
    Generate an authenticated signed URL for a private file in the Supabase bucket.
    Default validity: 24 hours (86,400 seconds).
    """
    if not is_supabase_storage_configured():
        return None

    url = _get_supabase_url()
    bucket_name = _get_supabase_bucket()
    clean_path = clean_path.replace("\\", "/").lstrip("/")
    sign_url = f"{url}/storage/v1/object/sign/{bucket_name}/{clean_path}"
    headers = build_supabase_headers(extra={"Content-Type": "application/json"})
    payload = {"expiresIn": expires_in_seconds}

    try:
        res = requests.post(sign_url, headers=headers, json=payload, timeout=5)
        if res.status_code == 200:
            data = res.json()
            raw_signed = data.get("signedURL")
            if raw_signed:
                if raw_signed.startswith("http"):
                    return raw_signed
                return f"{url}/storage/v1{raw_signed}" if raw_signed.startswith("/object/") else f"{url}{raw_signed}"
    except Exception:
        pass

    return None


def fetch_file_bytes(clean_path: str) -> Tuple[Optional[bytes], Optional[str]]:
    """
    Retrieve file binary content and content-type, checking local storage first,
    then downloading from private Supabase bucket via authenticated API.
    Strictly prevents path traversal outside the designated storage root.
    """
    if not clean_path:
        return None, None

    clean_path = clean_path.replace("\\", "/").lstrip("/")

    # Disallow explicit traversal segments
    parts = clean_path.split("/")
    if ".." in parts or any(p.startswith("..") for p in parts):
        return None, None

    # Check local disk with strict canonical root verification
    base_dir = LOCAL_UPLOAD_DIR.resolve()
    local_target = (LOCAL_UPLOAD_DIR / clean_path).resolve()

    try:
        local_target.relative_to(base_dir)
    except ValueError:
        # Traversal detected outside LOCAL_UPLOAD_DIR
        return None, None

    if local_target.exists() and local_target.is_file():
        try:
            content = local_target.read_bytes()
            guessed_type, _ = mimetypes.guess_type(str(local_target))
            return content, (guessed_type or "application/octet-stream")
        except Exception:
            pass

    # Retrieve from Supabase Private Bucket using service credentials
    if is_supabase_storage_configured():
        try:
            url = _get_supabase_url()
            bucket_name = _get_supabase_bucket()
            download_url = f"{url}/storage/v1/object/{bucket_name}/{clean_path}"
            headers = build_supabase_headers()
            res = requests.get(download_url, headers=headers, timeout=10)
            if res.status_code == 200:
                c_type = res.headers.get("content-type") or mimetypes.guess_type(clean_path)[0] or "application/octet-stream"
                return res.content, c_type
        except Exception:
            pass

    return None, None


def save_file(
    content: bytes,
    relative_path: str,
    content_type: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Save file content to private cloud storage (Supabase) if configured,
    or fallback to local disk storage (`data/uploads`).

    Enforces private storage: returns backend-authenticated authorization URL
    and signed Supabase URL.
    """
    sha256_hex = hashlib.sha256(content).hexdigest()
    local_target = LOCAL_UPLOAD_DIR / relative_path
    local_target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(local_target, "wb") as f:
            f.write(content)
    except Exception:
        pass

    clean_path = relative_path.replace("\\", "/").lstrip("/")

    if not content_type:
        guessed_type, _ = mimetypes.guess_type(clean_path)
        content_type = guessed_type or "application/octet-stream"

    # Attempt Supabase Private Cloud Upload if configured
    signed_url = None
    if is_supabase_storage_configured():
        try:
            ensure_supabase_bucket_exists()
            url = _get_supabase_url()
            bucket_name = _get_supabase_bucket()

            upload_url = f"{url}/storage/v1/object/{bucket_name}/{clean_path}"
            headers = build_supabase_headers(
                extra={"Content-Type": content_type, "x-upsert": "true"}
            )
            res = requests.post(upload_url, headers=headers, data=content, timeout=10)

            if res.status_code in (200, 201):
                # Generate 24-hour authenticated signed URL for private access
                signed_url = generate_signed_url(clean_path, expires_in_seconds=86400)
                return {
                    "url": signed_url or f"/api/storage/file/{clean_path}",
                    "signed_url": signed_url,
                    "auth_proxy_url": f"/api/storage/file/{clean_path}",
                    "storage_mode": "supabase_private",
                    "bucket": bucket_name,
                    "filename": Path(clean_path).name,
                    "relative_path": clean_path,
                    "size_bytes": len(content),
                    "sha256": sha256_hex,
                    "content_type": content_type,
                    "persistent_cloud": True,
                    "is_private": True,
                }
        except Exception:
            pass

    # Local fallback URL with authenticated proxy
    return {
        "url": f"/api/storage/file/{clean_path}",
        "auth_proxy_url": f"/api/storage/file/{clean_path}",
        "storage_mode": "local_private",
        "bucket": "local",
        "filename": Path(clean_path).name,
        "relative_path": clean_path,
        "size_bytes": len(content),
        "sha256": sha256_hex,
        "content_type": content_type,
        "persistent_cloud": False,
        "is_private": True,
    }
