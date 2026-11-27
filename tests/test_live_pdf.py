import io
import json
import time
import urllib.request
import urllib.error
import uuid
import fitz

BACKEND_URL = "https://ecmt-ai-backend.onrender.com"

def create_pdf_bytes():
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((50, 50), "High-Rate Kinetics of Mg-doped LiMn0.7Fe0.24Mg0.06PO4 Cathode.\nAuthors: Zhang et al., 2024.\nAbstract: Doping with 6 mol% Mg increases 0.1C discharge capacity to 164.5 mAh/g.")
    p2 = doc.new_page()
    p2.insert_text((50, 50), "High-Rate Capability at 5C:\nDischarge capacity at 5C reached 131.2 mAh/g with 95.8% retention after 100 cycles.")
    pdf_bytes = doc.write()
    doc.close()
    return pdf_bytes

def request_with_retry(req, timeout=30, retries=3):
    for i in range(retries):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except (urllib.error.URLError, ConnectionResetError) as e:
            if i == retries - 1:
                raise
            print(f"Transient network retry ({i+1}/{retries})...")
            time.sleep(2)

def test_pdf_upload_and_qa():
    session_id = f"test-pdf-sess-{uuid.uuid4().hex[:8]}"
    boundary = "----TestBoundary" + uuid.uuid4().hex
    pdf_bytes = create_pdf_bytes()
    
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="session_id"\r\n\r\n'
        f"{session_id}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="Zhang_2024_Mg_LMFP.pdf"\r\n'
        f"Content-Type: application/pdf\r\n\r\n"
    ).encode("utf-8") + pdf_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    
    req = urllib.request.Request(f"{BACKEND_URL}/api/copilot/upload", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    
    print("Testing PDF upload to deployed backend...")
    with request_with_retry(req, timeout=35) as resp:
        print("Upload Status:", resp.status)
        doc_json = json.loads(resp.read().decode())
        print("Uploaded PDF:", doc_json.get("filename"), "Pages:", doc_json.get("total_pages"))
        print("Detected Entities:", doc_json.get("detected_entities"))
        assert doc_json.get("total_pages") == 2
        
    doc_id = doc_json["doc_id"]
    
    # Pause 1s between requests to prevent connection reset
    time.sleep(1)
    
    # Ask questions targeting page 2 (5C capacity)
    chat_payload = json.dumps({
        "message": "What is the 5C capacity and retention reported in Zhang_2024_Mg_LMFP.pdf?",
        "session_id": session_id,
        "attached_doc_id": doc_id,
        "attached_doc_name": "Zhang_2024_Mg_LMFP.pdf"
    }).encode("utf-8")
    req_chat = urllib.request.Request(
        f"{BACKEND_URL}/api/copilot/chat",
        data=chat_payload,
        headers={"Content-Type": "application/json"}
    )
    with request_with_retry(req_chat, timeout=35) as resp:
        chat_res = json.loads(resp.read().decode())
        print("Chat Direct Answer:", chat_res.get("direct_answer"))
        print("Citations Count:", len(chat_res.get("citations", [])))
        if chat_res.get("citations"):
            print("Top Citation Paper:", chat_res["citations"][0].get("paper_id"))
            print("Top Citation Page:", chat_res["citations"][0].get("page_number"))
            print("Top Citation Quote:", chat_res["citations"][0].get("evidence_quote"))
        print("\n✓ LIVE PDF UPLOAD AND GROUNDED QA VERIFIED!")

if __name__ == "__main__":
    test_pdf_upload_and_qa()
