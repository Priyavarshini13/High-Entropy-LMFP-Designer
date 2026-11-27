import io
import json
import urllib.request
import urllib.error
import uuid

BACKEND_URL = "https://ecmt-ai-backend.onrender.com"

def test_upload_and_chat():
    session_id = f"test-sess-{uuid.uuid4().hex[:8]}"
    boundary = "----TestBoundary" + uuid.uuid4().hex
    
    file_content = (
        "High-Rate Performance of Mg-doped LiMn0.7Fe0.25Mg0.05PO4.\n"
        "We achieved an initial discharge capacity of 162.4 mAh/g at 0.1C.\n"
        "At 5C, capacity retention was 94.2% over 100 cycles.\n"
    ).encode("utf-8")
    
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="session_id"\r\n\r\n'
        f"{session_id}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="Chen_2023_LMFP_Rate.txt"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
    ).encode("utf-8") + file_content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    
    req = urllib.request.Request(f"{BACKEND_URL}/api/copilot/upload", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    
    print("1. Testing POST /api/copilot/upload...")
    with urllib.request.urlopen(req, timeout=30) as resp:
        print("Upload Status Code:", resp.status)
        doc_json = json.loads(resp.read().decode())
        print("Uploaded Doc:", doc_json.get("filename"), "Doc ID:", doc_json.get("doc_id"))
        print("Detected Entities:", doc_json.get("detected_entities"))
        assert doc_json.get("doc_id") is not None
        assert doc_json.get("filename") == "Chen_2023_LMFP_Rate.txt"
        
    doc_id = doc_json["doc_id"]
    
    # 2. Test GET documents for session
    print("\n2. Testing GET /api/copilot/documents/{session_id}...")
    req_docs = urllib.request.Request(f"{BACKEND_URL}/api/copilot/documents/{session_id}")
    with urllib.request.urlopen(req_docs, timeout=20) as resp:
        docs = json.loads(resp.read().decode())
        print("Session Docs Count:", len(docs))
        assert len(docs) == 1
        assert docs[0]["doc_id"] == doc_id
        
    # 3. Test Copilot Chat asking about uploaded paper
    print("\n3. Testing POST /api/copilot/chat about uploaded paper...")
    chat_payload = json.dumps({
        "message": "Summarize Chen_2023_LMFP_Rate.txt and reported capacity.",
        "session_id": session_id,
        "attached_doc_id": doc_id,
        "attached_doc_name": "Chen_2023_LMFP_Rate.txt"
    }).encode("utf-8")
    req_chat = urllib.request.Request(
        f"{BACKEND_URL}/api/copilot/chat",
        data=chat_payload,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_chat, timeout=30) as resp:
        chat_res = json.loads(resp.read().decode())
        print("Chat Direct Answer:", chat_res.get("direct_answer"))
        print("Citations Count:", len(chat_res.get("citations", [])))
        if chat_res.get("citations"):
            print("Top Citation:", chat_res["citations"][0])
        assert chat_res.get("direct_answer") is not None or chat_res.get("response") is not None
        
    print("\n✓ ALL LIVE API CHECKS PASSED SUCCESSFULLY!")

if __name__ == "__main__":
    test_upload_and_chat()
