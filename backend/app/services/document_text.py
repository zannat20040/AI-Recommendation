"""Generic file->text extraction: raw bytes to plain text for .pdf/.txt/.docx,
with an OCR fallback for a scanned PDF (no embedded text layer). Zero
knowledge of alumni profiles, LLMs, or any extraction schema -- shared
document-ingestion infrastructure, used by both the alumni pipeline
(app/services/alumni_intake.py) and the student document-upload pipeline
(app/services/student_submissions.py)."""

import io

from app.services.ocr import PdfOcr, is_near_empty
from app.services.pdf_section_splitting import extract_pdf_text


class UnsupportedDocumentError(Exception):
    def __init__(self, filename: str) -> None:
        super().__init__(
            f"{filename!r}: only .pdf, .txt, and .docx documents are supported "
            "(export CRM documents to one of these first)"
        )


class DocxExtractionError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"could not extract text from DOCX: {detail}")


class OcrNotConfiguredError(Exception):
    def __init__(self, filename: str) -> None:
        super().__init__(
            f"{filename!r} has no extractable text (likely a scanned image) and OCR is "
            "disabled — install Tesseract-OCR and set OCR_ENABLED=true to enable OCR for "
            "scanned documents"
        )


def extract_docx_text(data: bytes) -> str:
    from docx import Document  # deferred: python-docx import is measurably slow

    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise DocxExtractionError(str(exc)) from exc
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(part for part in parts if part.strip())


def extract_document_text(filename: str, data: bytes, pdf_ocr: PdfOcr | None) -> str:
    """Raw bytes -> text. Supports .pdf, .txt, and .docx; anything else is
    rejected. A PDF that extracts to empty/near-empty text — the proven
    signature of a scanned image with no embedded text layer, not a
    filename-based guess — falls back to OCR on the same bytes via pdf_ocr.
    pdf_ocr is None when OCR is disabled; that PDF then fails loudly
    (OcrNotConfiguredError) rather than silently staying empty with no
    explanation."""
    lowered = filename.lower()
    if lowered.endswith(".pdf"):
        text = extract_pdf_text(data)
        if is_near_empty(text):
            if pdf_ocr is None:
                raise OcrNotConfiguredError(filename)
            return pdf_ocr.extract_text(data)
        return text
    if lowered.endswith(".txt"):
        return data.decode("utf-8", errors="replace")
    if lowered.endswith(".docx"):
        return extract_docx_text(data)
    raise UnsupportedDocumentError(filename)
