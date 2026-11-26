"""Unit tests for Research Copilot Document Processor & Multimodal Engine."""

import io
import pytest
from PIL import Image
import fitz  # PyMuPDF

from copilot.document_processor import (
    process_uploaded_file,
    DocumentSessionStore,
    search_uploaded_document_pages,
    synthesize_uploaded_paper_answer,
    extract_chemical_entities_from_text,
)


def create_test_pdf_bytes(title: str, pages_content: list[str]) -> bytes:
    """Helper to create an in-memory PDF with specified pages."""
    doc = fitz.open()
    for text in pages_content:
        page = doc.new_page()
        page.insert_text((50, 50), text)
    pdf_bytes = doc.write()
    doc.close()
    return pdf_bytes


def create_test_png_bytes(width=100, height=100, color="blue") -> bytes:
    """Helper to create in-memory PNG bytes."""
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_parse_txt_document():
    raw_text = (
        "High-Rate Performance of Mg-doped LiMn0.7Fe0.25Mg0.05PO4.\n"
        "We achieved an initial discharge capacity of 162.4 mAh/g at 0.1C.\n"
        "At 5C high rate, capacity was 128.5 mAh/g with 94.2% retention after 100 cycles.\n"
        "Voltage window tested was 2.5 - 4.5 V."
    )
    doc = process_uploaded_file(
        raw_text.encode("utf-8"),
        filename="test_paper.txt",
        content_type="text/plain",
    )
    doc_info = doc.to_dict()

    assert doc_info["doc_type"] == "paper"
    assert doc_info["file_type"] == "txt"
    assert doc_info["total_pages"] == 1
    assert "Mg" in doc_info["detected_entities"]["dopants"]
    assert any("162.4" in c for c in doc_info["detected_entities"]["capacities"])
    assert any("94.2%" in r for r in doc_info["detected_entities"]["retentions"])


def test_parse_pdf_document():
    page1 = (
        "Phase Stabilization of High-Entropy LMFP Cathode Materials.\n"
        "Authors: Zhang et al.\n"
        "Abstract: LiMn0.7Fe0.24Mg0.02Ti0.02Co0.02PO4 was synthesized via sol-gel.\n"
        "Reported 0.1C capacity was 165.2 mAh/g."
    )
    page2 = (
        "Electrochemical Characterization Results:\n"
        "High-rate discharge capacity at 2C reached 141.0 mAh/g.\n"
        "Capacity retention after 100 cycles exceeded 96.8% at room temperature."
    )
    pdf_bytes = create_test_pdf_bytes("High-Entropy LMFP", [page1, page2])

    doc = process_uploaded_file(
        pdf_bytes,
        filename="Zhang_2024_HE_LMFP.pdf",
        content_type="application/pdf",
    )
    doc_info = doc.to_dict()

    assert doc_info["doc_type"] == "paper"
    assert doc_info["file_type"] == "pdf"
    assert doc_info["total_pages"] == 2
    assert len(doc_info["pages"]) == 2
    assert doc_info["pages"][0]["page_number"] == 1
    assert doc_info["pages"][1]["page_number"] == 2
    assert "Mg" in doc_info["detected_entities"]["dopants"]
    assert "Ti" in doc_info["detected_entities"]["dopants"]
    assert "Co" in doc_info["detected_entities"]["dopants"]


def test_parse_image():
    png_bytes = create_test_png_bytes(200, 150, "green")
    img_doc = process_uploaded_file(
        png_bytes,
        filename="xrd_pattern.png",
        content_type="image/png",
    )
    img_info = img_doc.to_dict()

    assert img_info["doc_type"] == "image"
    assert img_info["file_type"] == "png"
    assert img_info["total_pages"] == 1
    assert "image_url" in img_info
    assert img_info["image_url"].startswith("data:image/png;base64,")


def test_file_size_limit_rejection():
    huge_bytes = b"x" * (26 * 1024 * 1024)
    with pytest.raises(ValueError, match="exceeds 25MB"):
        process_uploaded_file(huge_bytes, filename="large.pdf", content_type="application/pdf")


def test_unsupported_format_rejection():
    with pytest.raises(ValueError, match="Unsupported file format"):
        process_uploaded_file(b"bad data", filename="malware.exe", content_type="application/octet-stream")


def test_session_store_isolation():
    store = DocumentSessionStore()
    session_a = "test-session-alpha"
    session_b = "test-session-beta"

    pdf1 = create_test_pdf_bytes("Alpha Study", ["Alpha study text on LMFP."])
    pdf2 = create_test_pdf_bytes("Beta Study", ["Beta study text on HE-LMFP."])

    doc1 = process_uploaded_file(pdf1, filename="alpha_paper.pdf", content_type="application/pdf")
    doc2 = process_uploaded_file(pdf2, filename="beta_paper.pdf", content_type="application/pdf")

    store.add_document(session_a, doc1)
    store.add_document(session_b, doc2)

    docs_a = store.get_documents(session_a)
    docs_b = store.get_documents(session_b)

    assert len(docs_a) == 1
    assert docs_a[0].filename == "alpha_paper.pdf"

    assert len(docs_b) == 1
    assert docs_b[0].filename == "beta_paper.pdf"

    # Test delete
    store.delete_document(session_a, doc1.doc_id)
    assert len(store.get_documents(session_a)) == 0
    # Session B should remain untouched
    assert len(store.get_documents(session_b)) == 1


def test_search_and_synthesize_uploaded_paper():
    page1 = (
        "LiMn0.7Fe0.25Mg0.05PO4 cathode material delivers 160 mAh/g at 0.1C.\n"
        "Mg ions reside on the M2 octahedral site, widening Li-ion diffusion channels.\n"
        "At 5C, capacity retention was 92.5% over 100 cycles."
    )
    pdf = create_test_pdf_bytes("Mg Doped LMFP", [page1])
    doc = process_uploaded_file(pdf, filename="Mg_Doped_LMFP_Study.pdf", content_type="application/pdf")

    results = search_uploaded_document_pages([doc], "What is the 5C capacity retention and dopant site?")
    assert len(results) > 0
    assert results[0]["filename"] == "Mg_Doped_LMFP_Study.pdf"
    assert results[0]["page_number"] == 1

    answer = synthesize_uploaded_paper_answer("What is the 5C capacity retention?", [doc], results)
    assert answer["direct_answer"] is not None
    assert "92.5%" in answer["direct_answer"] or "92.5%" in answer["response"]
    assert len(answer["citations"]) > 0
    assert answer["citations"][0]["paper_id"] == "Mg_Doped_LMFP_Study.pdf"
    assert answer["citations"][0]["page_number"] == 1
