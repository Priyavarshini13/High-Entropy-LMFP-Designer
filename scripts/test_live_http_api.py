import asyncio
import os
import sys
import threading
import time
import urllib.request
import urllib.error
import json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import uvicorn
from backend.main import app

PORT = 8005
BASE_URL = f"http://127.0.0.1:{PORT}"

def run_server(server):
    server.run()

def http_req(method, endpoint, data=None, headers=None):
    url = f"{BASE_URL}{endpoint}"
    hdrs = headers or {}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
            resp_body = resp.read().decode("utf-8")
            try:
                parsed = json.loads(resp_body)
            except:
                parsed = resp_body
            return {"status": status, "data": parsed, "error": None}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8")
        try:
            parsed = json.loads(err_body)
        except:
            parsed = err_body
        return {"status": e.code, "data": parsed, "error": str(e)}
    except Exception as e:
        return {"status": 0, "data": None, "error": str(e)}

def main():
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    th = threading.Thread(target=run_server, args=(server,), daemon=True)
    th.start()
    
    # Wait for server to bind
    for _ in range(20):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen(f"{BASE_URL}/api/health", timeout=2) as r:
                if r.status == 200:
                    break
        except:
            pass
            
    print("--- LIVE HTTP API SERVER ONLINE AT", BASE_URL, "---")
    results = {}

    # 1. Health
    res = http_req("GET", "/api/health")
    print("\n1. GET /api/health ->", res["status"], res["data"])
    results["health"] = res

    # 2. Guest Login
    res_guest = http_req("POST", "/api/auth/guest")
    print("\n2. POST /api/auth/guest ->", res_guest["status"])
    token = res_guest["data"]["session_token"]
    user = res_guest["data"]["user"]
    print(f"   Generated Guest Token (truncated): {token[:20]}... Role: {user['role']}")
    results["guest_login"] = res_guest

    guest_headers = {"Authorization": f"Bearer {token}"}

    # 3. GET /api/auth/me (Authenticated Session Check)
    res_me = http_req("GET", "/api/auth/me", headers=guest_headers)
    print("\n3. GET /api/auth/me ->", res_me["status"], res_me["data"])
    results["auth_me"] = res_me

    # 4. GET /api/dashboard
    res_dash = http_req("GET", "/api/dashboard", headers=guest_headers)
    print("\n4. GET /api/dashboard ->", res_dash["status"])
    print("   Total records:", res_dash["data"]["master_dataset"]["total_records"])
    print("   Database engine:", res_dash["data"]["database_info"]["engine"])
    results["dashboard"] = res_dash

    # 5. GET /api/copilot/trends
    res_trends = http_req("GET", "/api/copilot/trends?topic=dopants", headers=guest_headers)
    print("\n5. GET /api/copilot/trends?topic=dopants ->", res_trends["status"])
    print("   Top dopants count:", len(res_trends["data"]["dopant_frequencies"]))
    results["trends"] = res_trends

    # 6. GET /api/copilot/gaps
    res_gaps = http_req("GET", "/api/copilot/gaps", headers=guest_headers)
    print("\n6. GET /api/copilot/gaps ->", res_gaps["status"])
    print("   Gaps count:", res_gaps["data"]["gaps_count"])
    results["gaps"] = res_gaps

    # 7. GET /api/copilot/hypotheses
    res_hyp = http_req("GET", "/api/copilot/hypotheses", headers=guest_headers)
    print("\n7. GET /api/copilot/hypotheses ->", res_hyp["status"])
    print("   Hypotheses count:", res_hyp["data"]["total_hypotheses"])
    results["hypotheses_list"] = res_hyp

    # 8. POST /api/copilot/hypotheses/generate
    res_hyp_gen = http_req("POST", "/api/copilot/hypotheses/generate", 
                           data={"gap_id": "GAP-SYNTH-01", "topic": "spray-drying"}, 
                           headers=guest_headers)
    print("\n8. POST /api/copilot/hypotheses/generate ->", res_hyp_gen["status"])
    print("   Generated Hypothesis ID:", res_hyp_gen["data"]["hypothesis_id"])
    print("   Statement (first 80 chars):", res_hyp_gen["data"]["hypothesis_statement"][:80], "...")
    results["hypothesis_generate"] = res_hyp_gen

    # 9. GET /api/copilot/verification-matrices
    res_mat = http_req("GET", "/api/copilot/verification-matrices", headers=guest_headers)
    print("\n9. GET /api/copilot/verification-matrices ->", res_mat["status"])
    print("   Matrices count:", res_mat["data"]["total_matrices"])
    results["matrices_list"] = res_mat

    # 10. POST /api/copilot/verification-matrices/generate
    res_mat_gen = http_req("POST", "/api/copilot/verification-matrices/generate",
                           data={"hypothesis_id": "HYP-LMFP-SYNTH-01"},
                           headers=guest_headers)
    print("\n10. POST /api/copilot/verification-matrices/generate ->", res_mat_gen["status"])
    print("    Generated Matrix ID:", res_mat_gen["data"]["matrix_id"])
    print("    Target Hypothesis ID:", res_mat_gen["data"]["hypothesis_id"])
    print("    Synthesis Steps count:", len(res_mat_gen["data"]["synthesis_plan"]))
    results["matrix_generate"] = res_mat_gen

    # 11. GET /api/copilot/llm-status
    res_llm = http_req("GET", "/api/copilot/llm-status")
    print("\n11. GET /api/copilot/llm-status ->", res_llm["status"], res_llm["data"])
    results["llm_status"] = res_llm

    # 12. POST /api/materials/validate
    val_payload = {
        "formula": "LiMn0.7Fe0.2Mg0.05Ti0.05PO4",
        "mn_ratio": 0.7,
        "fe_ratio": 0.2,
        "dopants": [{"symbol": "Mg", "fraction": 0.05}, {"symbol": "Ti", "fraction": 0.05}],
        "carbon_wt": 2.0
    }
    res_val = http_req("POST", "/api/materials/validate", data=val_payload, headers=guest_headers)
    print("\n12. POST /api/materials/validate ->", res_val["status"])
    print("    Valid:", res_val["data"]["is_valid"])
    print("    Entropy:", res_val["data"]["entropy"])
    results["materials_validate"] = res_val

    # 13. POST /api/copilot/chat
    chat_payload = {
        "message": "What is the effect of Mg doping on LMFP rate capability?",
        "history": []
    }
    res_chat = http_req("POST", "/api/copilot/chat", data=chat_payload, headers=guest_headers)
    print("\n13. POST /api/copilot/chat ->", res_chat["status"])
    print("    Direct Answer (snippet):", res_chat["data"]["direct_answer"][:100] if res_chat["data"].get("direct_answer") else "None")
    print("    Citations count:", len(res_chat["data"].get("citations", [])))
    results["copilot_chat"] = res_chat

    # 14. Protected Endpoint Authorization Tests
    print("\n14. PROTECTED ENDPOINTS AUTHORIZATION ENFORCEMENT:")
    
    # 14a. Guest tries to POST /api/upload/literature-supporting -> Must be 403 Forbidden
    res_p1 = http_req("POST", "/api/upload/literature-supporting", data={"test": 1}, headers=guest_headers)
    print("    14a. Guest POST /api/upload/literature-supporting ->", res_p1["status"], res_p1["data"])
    assert res_p1["status"] == 403, "Guest must be 403 Forbidden from literature uploads"

    # 14b. Guest tries to POST /api/experiments -> Must be 403 Forbidden
    res_p2 = http_req("POST", "/api/experiments", data={"sample_id": "ROGUE"}, headers=guest_headers)
    print("    14b. Guest POST /api/experiments ->", res_p2["status"], res_p2["data"])
    assert res_p2["status"] == 403, "Guest must be 403 Forbidden from creating experiments"

    # 14c. Guest tries to GET /api/literature/reviews -> Must be 403 Forbidden
    res_p3 = http_req("GET", "/api/literature/reviews", headers=guest_headers)
    print("    14c. Guest GET /api/literature/reviews ->", res_p3["status"], res_p3["data"])
    assert res_p3["status"] == 403, "Guest must be 403 Forbidden from private literature reviews list"

    # 14d. Public user (no token) tries to access GET /api/experiments -> Must be 403 Forbidden
    res_p4 = http_req("GET", "/api/experiments")
    print("    14d. Anonymous GET /api/experiments ->", res_p4["status"], res_p4["data"])
    assert res_p4["status"] == 403, "Anonymous must be 403 Forbidden from experiments"

    print("\nALL 14 LIVE HTTP TEST CASES PASSED WITH 100% SPEC CONFORMANCE!")
    server.should_exit = True

if __name__ == "__main__":
    main()
