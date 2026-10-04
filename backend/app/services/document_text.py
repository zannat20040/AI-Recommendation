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


class DocxPasswordRequiredError(Exception):
    def __init__(self, filename: str, wrong_password_given: bool) -> None:
        detail = (
            "the password given does not open this DOCX"
            if wrong_password_given
            else "this DOCX is password-protected -- a password is required to extract it"
        )
        super().__init__(f"{filename!r}: {detail}")


class OcrNotConfiguredError(Exception):
    def __init__(self, filename: str) -> None:
        super().__init__(
            f"{filename!r} has no extractable text (likely a scanned image) and OCR is "
            "disabled — install Tesseract-OCR and set OCR_ENABLED=true to enable OCR for "
            "scanned documents"
        )


def extract_docx_text(
    data: bytes, filename: str = "document.docx", password: str | None = None
) -> str:
    import msoffcrypto  # deferred: only needed on this path
    from docx import Document  # deferred: python-docx import is measurably slow

    # A password-protected DOCX is an encrypted OLE/CFB package at the byte
    # level -- python-docx (a plain zip/XML reader) can't open it at all,
    # it isn't a docx-shaped zip until decrypted first.
    office_file = msoffcrypto.OfficeFile(io.BytesIO(data))
    if office_file.is_encrypted():
        if password is None:
            raise DocxPasswordRequiredError(filename, wrong_password_given=False)
        decrypted = io.BytesIO()
        try:
            office_file.load_key(password=password)
            office_file.decrypt(decrypted)
        except Exception as exc:
            raise DocxPasswordRequiredError(filename, wrong_password_given=True) from exc
        decrypted.seek(0)
        data = decrypted.getvalue()

    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise DocxExtractionError(str(exc)) from exc
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(part for part in parts if part.strip())


def extract_document_text(
    filename: str, data: bytes, pdf_ocr: PdfOcr | None, password: str | None = None
) -> str:
    """Raw bytes -> text. Supports .pdf, .txt, and .docx; anything else is
    rejected. A PDF that extracts to empty/near-empty text — the proven
    signature of a scanned image with no embedded text layer, not a
    filename-based guess — falls back to OCR on the same bytes via pdf_ocr.
    pdf_ocr is None when OCR is disabled; that PDF then fails loudly
    (OcrNotConfiguredError) rather than silently staying empty with no
    explanation.

    password (2026-10, real admin workflow: PDFs/DOCX password-protected
    before upload for transfer safety) is tried against ANY encrypted PDF
    or DOCX in this call's files -- one shared password per upload, not
    per-file. A .txt file is never "password-protected" in any standard,
    library-recognized sense (unlike PDF/DOCX, it's not a container format
    with its own encryption feature), so password has no effect there;
    an admin-side tool that produces an encrypted .txt-named file would
    just decode as garbage here, same as before this feature existed."""
    lowered = filename.lower()
    if lowered.endswith(".pdf"):
        text = extract_pdf_text(data, filename, password)
        if is_near_empty(text):
            if pdf_ocr is None:
                raise OcrNotConfiguredError(filename)
            return pdf_ocr.extract_text(data)
        return text
    if lowered.endswith(".txt"):
        return data.decode("utf-8", errors="replace")
    if lowered.endswith(".docx"):
        return extract_docx_text(data, filename, password)
    raise UnsupportedDocumentError(filename)
