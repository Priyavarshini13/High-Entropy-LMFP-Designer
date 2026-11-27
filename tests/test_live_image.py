import io
import json
import time
import urllib.request
import urllib.error
import uuid
from PIL import Image

BACKEND_URL = "https://ecmt-ai-backend.onrender.com"

def create_image_bytes():
    buf = io.BytesIO()
    img = Image.new("RGB", (300, 200), color="darkblue")
    img.save(buf, format="PNG")
    return buf.getvalue()

def request_with_retry(req, timeout=30, retries=3):
    for i in range(retries):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except (urllib.error.URLError, ConnectionResetError) as e:
            if i == retries - 1:
                raise
            print(f"Transient network retry ({i+1}/{retries})...")
            time.sleep(2)

def test_image_upload_and_qa():
    session_id = f"test-img-sess-{uuid.uuid4().hex[:8]}"
    boundary = "----TestBoundary" + uuid.uuid4().hex
    img_bytes = create_image_bytes()
    
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="session_id"\r\n\r\n'
        f"{session_id}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="xrd_phase_profile.png"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + img_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    
    req = urllib.request.Request(f"{BACKEND_URL}/api/copilot/upload", data=body)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    
    print("Testing image upload to deployed backend...")
    with request_with_retry(req, timeout=35) as resp:
        print("Upload Status:", resp.status)
        doc_json = json.loads(resp.read().decode())
        print("Uploaded Image:", doc_json.get("filename"), "Doc Type:", doc_json.get("doc_type"))
        print("Summary Preview:", doc_json.get("summary_preview"))
        assert doc_json.get("doc_type") == "image"
        assert doc_json.get("image_url") is not None
        
    doc_id = doc_json["doc_id"]
    image_url = doc_json["image_url"]
    
    time.sleep(1)
    
    # Ask questions about the image
    chat_payload = json.dumps({
        "message": "Explain this XRD pattern and what phases are indicated.",
        "session_id": session_id,
        "attached_doc_id": doc_id,
        "attached_doc_name": "xrd_phase_profile.png",
        "attached_image_url": image_url,
        "attached_image_name": "xrd_phase_profile.png"
    }).encode("utf-8")
    req_chat = urllib.request.Request(
        f"{BACKEND_URL}/api/copilot/chat",
        data=chat_payload,
        headers={"Content-Type": "application/json"}
    )
    with request_with_retry(req_chat, timeout=35) as resp:
        chat_res = json.loads(resp.read().decode())
        print("Chat Direct Answer:", chat_res.get("direct_answer"))
        print("Inference Source:", chat_res.get("inference_source"))
        assert chat_res.get("direct_answer") is not None or chat_res.get("response") is not None
        print("\n✓ LIVE IMAGE UPLOAD AND ANALYSIS VERIFIED!")

if __name__ == "__main__":
    test_image_upload_and_qa()
