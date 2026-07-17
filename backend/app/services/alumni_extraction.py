"""Pass 2 of the alumni pipeline: LLM structured extraction from REDACTED text.

The input to every function here is the pass-1 output (PII already stripped,
deterministically). The LLM never sees a raw document. Extraction returns a
flat profile matching alumni_profiles columns; None = not stated.
"""

import io

from pydantic import BaseModel, Field

from app.services.llm import StructuredLLM
from app.services.ocr import PdfOcr, is_near_empty
from app.services.pdf_sections import extract_pdf_text

MAX_EXTRACTION_CHARS = 60_000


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


class ExtractedAlumniProfile(BaseModel):
    """Profile values found in the redacted documents. None = not stated."""

    alumni_previous_major: str | None = Field(
        default=None,
        description="Field of the applicant's previous degree, e.g. 'Computer Science'",
    )
    alumni_previous_degree_level: str | None = Field(
        default=None,
        description=(
            "Level of the previous degree that alumni_previous_major and alumni_cgpa "
            "describe TOGETHER — never the program the applicant is enrolling into. "
            "Report it AS STATED in the document (e.g. 'Bachelors', 'Postgraduate "
            "Certificate', 'Diploma', 'Associate Degree', 'PhD') — do not force it into "
            "a fixed set of levels. If the document mentions more than one previous "
            "degree (e.g. both a BSc and an MSc), report major/degree_level/cgpa for "
            "the same one degree, not mixed."
        ),
    )
    alumni_cgpa: float | None = Field(
        default=None, description="CGPA/GPA on the scale stated in the documents"
    )
    alumni_ielts_score: float | None = Field(
        default=None, description="Overall IELTS band, if an IELTS result is stated"
    )
    alumni_moi_accepted: bool | None = Field(
        default=None, description="Whether a Medium of Instruction letter was used/accepted"
    )
    alumni_work_experience_years: int | None = Field(
        default=None, description="Total full-time work experience in whole years"
    )
    alumni_publications_count: int | None = Field(
        default=None, description="Number of academic publications mentioned"
    )
    alumni_study_gap_years: int | None = Field(
        default=None, description="Gap between the last education and the enrolment, in years"
    )
    alumni_tuition_budget_paid: int | None = Field(
        default=None, description="Annual tuition actually paid, in GBP"
    )
    alumni_got_scholarship: bool | None = Field(
        default=None, description="Whether any scholarship was awarded"
    )
    alumni_scholarship_amount: int | None = Field(
        default=None, description="Scholarship amount in GBP, if stated"
    )
    alumni_original_pref_countries: list[str] = Field(
        default_factory=list, description="Countries the applicant originally preferred"
    )
    alumni_visa_rejection_history: list[str] = Field(
        default_factory=list, description="Countries that previously rejected a visa application"
    )


EXTRACTION_SYSTEM_PROMPT = """\
You extract a structured study-abroad profile from anonymized application
documents (resume, SOP, transcripts). Personal identifiers were removed and
replaced with placeholders like [NAME] and [EMAIL] — ignore the placeholders.

Rules:
- Report a value ONLY when the documents state it explicitly. Never guess or
  infer; leave a field null when it is not stated.
- Amounts are annual figures in GBP; convert only when the documents state
  the currency explicitly.
- Lists (preferred countries, visa rejections) are empty when not mentioned."""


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


async def extract_profile(llm: StructuredLLM, redacted_text: str) -> ExtractedAlumniProfile:
    return await llm.generate_structured(
        system=EXTRACTION_SYSTEM_PROMPT,
        user=f"Anonymized application documents:\n{redacted_text[:MAX_EXTRACTION_CHARS]}",
        schema=ExtractedAlumniProfile,
    )
