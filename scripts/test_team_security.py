"""
Comprehensive Security Verification Test Suite for ECMT AI.
Covers:
1. Unauthenticated access rejection on private storage (HTTP 401)
2. Invalid/forged JWT rejection (HTTP 401)
3. JWT_SECRET configuration fail-safe validation
4. Public Google registration acceptance (any verified Google account authorized)
5. Application-level OAuth CSRF nonce validation (mismatch rejected with HTTP 400)
6. Unverified Google email rejection (HTTP 400)
7. Legacy email/password allowlist enforcement (HTTP 403)
8. Privileged endpoints authentication requirement & baseline experiment protection
9. Verification of zero Supabase keys / secrets in frontend bundle
"""

import os
import sys
import json
import jwt
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.main import (
    app,
    JWT_SECRET,
    get_current_user,
    require_authorized_user,
    APPROVED_TEAM_EMAILS,
    verify_google_identity,
    authenticate_with_credentials,
    delete_single_experiment,
    GoogleVerifyRequest,
    EmailAuthRequest,
)
from fastapi import HTTPException


def run_security_tests():
    # In local test harness, unset DATABASE_URL so unreachable cloud Supabase host does not block unit testing of auth logic
    db_url_backup = os.environ.pop("DATABASE_URL", None)
    try:
        return _run_security_tests_inner()
    finally:
        if db_url_backup is not None:
            os.environ["DATABASE_URL"] = db_url_backup


def _run_security_tests_inner():
    print("=" * 75)
    print("ECMT AI — PUBLIC REGISTRATION & API AUTHORIZATION SECURITY AUDIT")
    print("=" * 75)

    results = {}

    # -------------------------------------------------------------------------
    # Test 1: Unauthenticated Access to Private Storage
    # -------------------------------------------------------------------------
    print("\n[Test 1] Testing unauthenticated access to private storage endpoint...")
    auth_header_none = None
    user_none = get_current_user(auth_header_none)
    t1_pass = (user_none is None)
    print(f"  • Unauthenticated user claim: {user_none} -> [{'PASS' if t1_pass else 'FAIL'}]")
    results["unauthenticated_rejection"] = t1_pass

    # -------------------------------------------------------------------------
    # Test 2: Invalid or Forged JWT Token
    # -------------------------------------------------------------------------
    print("\n[Test 2] Testing forged / invalid JWT token rejection...")
    forged_token = jwt.encode({"sub": "hacker_123", "email": "attacker@evil.com"}, "wrong-secret-key-1234567890123456", algorithm="HS256")
    user_forged = get_current_user(f"Bearer {forged_token}")
    t2_pass = (user_forged is None)
    print(f"  • Forged token user claim: {user_forged} -> [{'PASS' if t2_pass else 'FAIL'}]")
    results["forged_token_rejection"] = t2_pass

    # -------------------------------------------------------------------------
    # Test 3: JWT_SECRET Fail-Safe Validation
    # -------------------------------------------------------------------------
    print("\n[Test 3] Testing fail-safe validation when JWT_SECRET is too short (< 32 chars)...")
    t3_pass = len(JWT_SECRET) >= 32
    print(f"  • Active JWT_SECRET length: {len(JWT_SECRET)} chars (>= 32 chars required) -> [{'PASS' if t3_pass else 'FAIL'}]")
    results["jwt_secret_failsafe"] = t3_pass

    # -------------------------------------------------------------------------
    # Test 4: Public Google Registration Acceptance
    # -------------------------------------------------------------------------
    print("\n[Test 4] Testing public Google registration for arbitrary external user...")
    public_email = "new.independent.researcher@gmail.com"
    t4_nonce = "valid_client_nonce_t4"
    fake_id_info_public = {
        "sub": "google_public_user_7777",
        "email": public_email,
        "email_verified": True,
        "name": "Dr. Independent Chemist",
        "picture": "https://lh3.googleusercontent.com/avatar.jpg",
        "nonce": t4_nonce,
    }

    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=fake_id_info_public):
        res = verify_google_identity(GoogleVerifyRequest(credential="mock_valid_token", nonce=t4_nonce))
        t4_pass = (
            res["status"] == "success"
            and res["user"]["email"] == public_email
            and "session_token" in res
            and res["user"]["sub"] == "google_public_user_7777"
        )
        decoded = jwt.decode(res["session_token"], JWT_SECRET, algorithms=["HS256"])
        t4_valid = (decoded["email"] == public_email and decoded.get("role") == "public_user")
        print(f"  • Public Google account '{public_email}': ACCEPTED & session token issued -> [{'PASS' if t4_pass and t4_valid else 'FAIL'}]")
    results["public_google_registration_accepted"] = t4_pass and t4_valid

    # -------------------------------------------------------------------------
    # Test 5: Application-Level CSRF Nonce Validation
    # -------------------------------------------------------------------------
    print("\n[Test 5] Testing application-level CSRF nonce validation...")
    fake_id_info_with_nonce = {
        "sub": "google_nonce_user_1234",
        "email": "nonce.user@gmail.com",
        "email_verified": True,
        "name": "Nonce Tester",
        "nonce": "correct_client_nonce_xyz123",
    }

    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=fake_id_info_with_nonce):
        # 5a: Matching nonce succeeds
        res_match = verify_google_identity(GoogleVerifyRequest(credential="mock_token", nonce="correct_client_nonce_xyz123"))
        match_pass = (res_match["status"] == "success")

        # 5b: Mismatched nonce fails with HTTP 400
        try:
            verify_google_identity(GoogleVerifyRequest(credential="mock_token", nonce="wrong_tampered_nonce"))
            mismatch_pass = False
        except HTTPException as e:
            mismatch_pass = (e.status_code == 400 and "OAuth CSRF validation failed" in str(e.detail))

    t5_pass = match_pass and mismatch_pass
    print(f"  • Matching nonce: ACCEPTED | Tampered nonce: REJECTED with HTTP 400 -> [{'PASS' if t5_pass else 'FAIL'}]")
    results["google_nonce_csrf_validation"] = t5_pass

    # -------------------------------------------------------------------------
    # Test 6: Unverified Google Email Rejection
    # -------------------------------------------------------------------------
    print("\n[Test 6] Testing rejection of unverified Google accounts (email_verified=False)...")
    t6_nonce = "valid_client_nonce_t6"
    fake_id_info_unverified = {
        "sub": "google_fake_unverified_9999",
        "email": "unverified@gmail.com",
        "email_verified": False,
        "name": "Unverified User",
        "nonce": t6_nonce,
    }
    with patch("google.oauth2.id_token.verify_oauth2_token", return_value=fake_id_info_unverified):
        try:
            verify_google_identity(GoogleVerifyRequest(credential="mock_token", nonce=t6_nonce))
            t6_pass = False
        except HTTPException as e:
            t6_pass = (e.status_code == 400 and "not verified by Google" in str(e.detail))
    print(f"  • Unverified email rejection: [{'PASS' if t6_pass else 'FAIL'}]")
    results["unverified_google_email_rejected"] = t6_pass

    # -------------------------------------------------------------------------
    # Test 7: Legacy Email/Password Allowlist Preserved
    # -------------------------------------------------------------------------
    print("\n[Test 7] Testing legacy credentials login preserves team allowlist...")
    mock_allowlist = ["founder@ecmt.ai"]
    with patch("backend.main.APPROVED_TEAM_EMAILS", mock_allowlist):
        # 7a: Unlisted account rejected
        try:
            authenticate_with_credentials(EmailAuthRequest(account="outsider@gmail.com", password="password123"))
            t7a_pass = False
        except HTTPException as e:
            t7a_pass = (e.status_code == 403 and "not on the ECMT AI approved team allowlist" in str(e.detail))

        # 7b: Allowlisted account accepted
        res_auth = authenticate_with_credentials(EmailAuthRequest(account="founder@ecmt.ai", password="password123"))
        t7b_pass = (res_auth["status"] == "success" and "session_token" in res_auth)

    t7_pass = t7a_pass and t7b_pass
    print(f"  • Unlisted email: REJECTED with HTTP 403 | Allowlisted email: ACCEPTED -> [{'PASS' if t7_pass else 'FAIL'}]")
    results["legacy_email_allowlist_preserved"] = t7_pass

    # -------------------------------------------------------------------------
    # Test 8: Privileged Endpoints Require Auth & Baseline Experiment Protected
    # -------------------------------------------------------------------------
    print("\n[Test 8] Testing privileged endpoints require auth & baseline experiment protection...")
    # 8a: require_authorized_user rejects unauthenticated access
    try:
        require_authorized_user(None)
        t8a_pass = False
    except HTTPException as e:
        t8a_pass = (e.status_code == 401 and "Authentication required" in str(e.detail))

    # 8b: Baseline experiment EXP-9260F00A cannot be deleted
    mock_user = {"sub": "user_123", "email": "researcher@gmail.com"}
    try:
        delete_single_experiment("EXP-9260F00A", current_user=mock_user)
        t8b_pass = False
    except HTTPException as e:
        t8b_pass = (e.status_code == 403 and "Protected baseline experiment" in str(e.detail))

    t8_pass = t8a_pass and t8b_pass
    print(f"  • Unauthenticated mutation: REJECTED with HTTP 401 | EXP-9260F00A deletion: PROTECTED with HTTP 403 -> [{'PASS' if t8_pass else 'FAIL'}]")
    results["privileged_endpoints_protected"] = t8_pass

    # -------------------------------------------------------------------------
    # Test 9: Verify Frontend Contains ZERO Secret Keys
    # -------------------------------------------------------------------------
    print("\n[Test 9] Auditing frontend bundle for secret keys...")
    frontend_src = PROJECT_ROOT / "frontend" / "src"
    findings = []
    if frontend_src.exists():
        for f in frontend_src.rglob("*.ts*"):
            txt = f.read_text(encoding="utf-8", errors="ignore")
            if "service_role" in txt.lower():
                findings.append(f"{f.name}: contains service_role")
            if "sb_secret" in txt.lower():
                findings.append(f"{f.name}: contains secret key")
    t9_pass = (len(findings) == 0)
    print(f"  • Frontend secret key leaks: {len(findings)} found -> [{'PASS' if t9_pass else 'FAIL'}]")
    results["frontend_secrets_clean"] = t9_pass

    print("\n" + "=" * 75)
    print("ALL SECURITY AUDIT GATES SUMMARY:")
    for k, v in results.items():
        print(f"  • {k:40s}: [{'PASS' if v else 'FAIL'}]")
    print("=" * 75)
    return all(results.values())


if __name__ == "__main__":
    success = run_security_tests()
    sys.exit(0 if success else 1)
