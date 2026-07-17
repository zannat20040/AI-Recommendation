"""extract_document_text()'s OCR fallback branch — scoped to the proven
empty-text signature, never a filename-based guess."""

import pytest

from app.services.alumni_extraction import (
    OcrNotConfiguredError,
    UnsupportedDocumentError,
    extract_document_text,
)

RESUME_TXT = b"Computer Science graduate, CGPA 3.60/4.00.\n"


class _FakePdfOcr:
    def __init__(self, text: str = "OCR'd content") -> None:
        self.text = text
        self.calls: list[bytes] = []

    def extract_text(self, data: bytes) -> str:
        self.calls.append(data)
        return self.text


def _blank_pdf_bytes() -> bytes:
    import fitz

    doc = fitz.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def test_txt_and_docx_never_touch_pdf_ocr_at_all() -> None:
    fake = _FakePdfOcr()

    assert extract_document_text("resume.txt", RESUME_TXT, fake) == RESUME_TXT.decode()
    assert fake.calls == []


def test_unsupported_extension_is_rejected_regardless_of_pdf_ocr() -> None:
    with pytest.raises(UnsupportedDocumentError):
        extract_document_text("photo.jpg", b"binary", _FakePdfOcr())


def test_pdf_with_real_text_never_triggers_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.alumni_extraction.extract_pdf_text",
        lambda data: "Bachelor of Science in Computer Science, First Class Honours.",
    )
    fake = _FakePdfOcr()

    result = extract_document_text("transcript.pdf", b"%PDF-fake", fake)

    assert "Bachelor of Science" in result
    assert fake.calls == []


def test_empty_text_pdf_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.alumni_extraction.extract_pdf_text", lambda data: "")
    fake = _FakePdfOcr(text="MSc Data Science, awarded 2023, CGPA 3.8/4.0")

    result = extract_document_text("certificate.pdf", b"%PDF-scanned", fake)

    assert result == "MSc Data Science, awarded 2023, CGPA 3.8/4.0"
    assert fake.calls == [b"%PDF-scanned"]  # OCR ran on the SAME original bytes


def test_near_empty_text_pdf_also_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stray page-number artifact ('Page 3') isn't real content either --
    the empty-text signature is deliberately a threshold, not an exact
    match, per the proven real-world diagnosis."""
    monkeypatch.setattr("app.services.alumni_extraction.extract_pdf_text", lambda data: "Page 3")
    fake = _FakePdfOcr(text="Postgraduate Diploma in Project Management")

    result = extract_document_text("certificate.pdf", b"%PDF-scanned", fake)

    assert result == "Postgraduate Diploma in Project Management"


def test_empty_text_pdf_with_no_ocr_configured_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.alumni_extraction.extract_pdf_text", lambda data: "")

    with pytest.raises(OcrNotConfiguredError, match="certificate.pdf"):
        extract_document_text("certificate.pdf", b"%PDF-scanned", None)


def test_real_pypdf_and_real_ocr_fallback_wired_together() -> None:
    """No mocking of extract_pdf_text this time -- a real blank PDF page
    (genuinely zero text objects, the same signature a scanned image has)
    run through the real pypdf call, confirming the wiring end-to-end up to
    the OCR handoff."""
    fake = _FakePdfOcr(text="real OCR text")

    result = extract_document_text("blank.pdf", _blank_pdf_bytes(), fake)

    assert result == "real OCR text"
    assert len(fake.calls) == 1
