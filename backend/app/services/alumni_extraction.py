"""Pass 2 of the alumni pipeline: LLM structured extraction from REDACTED text.

The input to every function here is the pass-1 output (PII already stripped,
deterministically). The LLM never sees a raw document. Extraction returns
DocumentExtraction: the flat profile fields matching alumni_profiles columns
(None = not stated), plus a document_type classification pass 3
(app/services/alumni_merge.py) uses to weigh sources by authority when
resolving disagreements across a batch's documents.
"""

import io
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.services.llm import StructuredLLM
from app.services.ocr import PdfOcr, is_near_empty
from app.services.pdf_sections import extract_pdf_text

DocumentType = Literal["certificate", "transcript", "sop", "cv", "recommendation_letter", "other"]

MAX_EXTRACTION_CHARS = 60_000


class EnglishTestSchema(BaseModel):
    """Each test_type has its own real scale, never interchangeable: IELTS
    bands run 0-9 in 0.5 increments, PTE Academic runs 10-90 in whole
    points, TOEFL (iBT -- the version essentially universal for
    study-abroad admissions today) runs 0-120. "other" has no defined
    scale at all, so it stays permissive -- just capped well below any
    real test's range to catch obvious garbage (a typo, a pasted phone
    number), not to pretend it validates an actual scoring system.

    Canonical home for this type: both the manual-entry widget
    (app/services/widget.py, StudentProfilePayload.english_test) and the
    document-extraction pipeline (ExtractedAlumniProfile below) need the
    identical test_type/score pairing and range rules, so it lives here --
    the more foundational of the two modules (student_submissions.py
    already reuses extraction/merge pieces from this module; widget.py
    imports this one class from here rather than each defining its own
    copy, so the two can never quietly drift apart."""

    test_type: Literal["ielts", "pte", "toefl", "other"]
    score: float

    @model_validator(mode="after")
    def _validate_score_range(self) -> "EnglishTestSchema":
        if self.test_type == "ielts":
            if not (0 <= self.score <= 9) or abs(self.score * 2 - round(self.score * 2)) > 1e-9:
                raise ValueError("IELTS score must be between 0 and 9, in 0.5 increments")
        elif self.test_type == "pte":
            if not (10 <= self.score <= 90) or abs(self.score - round(self.score)) > 1e-9:
                raise ValueError("PTE score must be a whole number between 10 and 90")
        elif self.test_type == "toefl":
            if not (0 <= self.score <= 120):
                raise ValueError("TOEFL score must be between 0 and 120")
        else:  # "other"
            if not (0 < self.score < 1000):
                raise ValueError("score must be a plausible positive number")
        return self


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
    alumni_grade_descriptor: str | None = Field(
        default=None,
        description=(
            "A QUALITATIVE grade/class/division for the SAME previous degree "
            "alumni_cgpa describes, e.g. 'First Class Honours', 'Second Class Upper "
            "Division', 'Distinction', 'Merit', 'Pass'. Report it AS STATED -- do not "
            "force it into a fixed set of levels. Extract this independently of "
            "alumni_cgpa: report BOTH when a document states both a numeric grade and "
            "a qualitative one (e.g. 'CGPA: 3.75 (First Class)'), and report this alone "
            "when only a qualitative grade is stated, with no numeric CGPA/GPA. Do NOT "
            "confuse this with alumni_previous_degree_level: a degree's TITLE can "
            "itself contain the word 'Honours' (e.g. 'Bachelor of Science (Honours)' "
            "is the qualification NAME, going into alumni_previous_degree_level) "
            "without stating a grade at all -- only report alumni_grade_descriptor "
            "when the document states the classification/outcome ACHIEVED (e.g. "
            "'...awarded with First Class Honours', 'graduated with Distinction')."
        ),
    )
    alumni_english_test_type: Literal["ielts", "pte", "toefl", "other"] | None = Field(
        default=None,
        description=(
            "Which English test was taken, identified from the SPECIFIC test name "
            "actually stated in the document -- 'ielts' for IELTS, 'pte' for PTE "
            "Academic, 'toefl' for TOEFL (iBT). Use 'other' when a score is stated but "
            "no specific test name is identifiable. Never default to 'ielts' just "
            "because it is the most common test -- read the actual name stated. This "
            "and alumni_english_test_score are a PAIR: report both together, or leave "
            "both null, never one without the other."
        ),
    )
    alumni_english_test_score: float | None = Field(
        default=None,
        description=(
            "The score for the test named in alumni_english_test_type, on that test's "
            "own real scale (IELTS 0-9/0.5-step, PTE 10-90 whole points, TOEFL 0-120) — "
            "never convert or estimate an equivalent on a different scale."
        ),
    )
    alumni_moi_accepted: bool | None = Field(
        default=None, description="Whether a Medium of Instruction letter was used/accepted"
    )
    alumni_english_requirement_waived: bool | None = Field(
        default=None,
        description=(
            "Whether the English-proficiency requirement itself was waived — a broader "
            "exemption based on the applicant's country/institution of prior education, "
            "NOT the same thing as alumni_moi_accepted. alumni_moi_accepted means a "
            "specific Medium-of-Instruction LETTER was submitted and accepted as evidence; "
            "this field means the requirement was waived without necessarily involving "
            "that letter (e.g. a document states the requirement was waived, or that no "
            "English test was required, because the applicant's prior education was "
            "itself in English medium). Report true/false only when a document explicitly "
            "states one of these; do not infer it just because IELTS/MOI are unmentioned."
        ),
    )
    alumni_work_experience_years: int | None = Field(
        default=None, description="Total full-time work experience in whole years"
    )
    alumni_publications_count: int | None = Field(
        default=None, description="Number of academic publications mentioned"
    )
    alumni_previous_degree_completion_year: int | None = Field(
        default=None,
        description=(
            "The YEAR the previous degree (the SAME one alumni_previous_major/"
            "alumni_previous_degree_level/alumni_cgpa describe) was completed or "
            "awarded, if stated. Report ONLY the year, even if the document states "
            "a full date — never infer a specific month or day that wasn't stated."
        ),
    )
    alumni_got_scholarship: bool | None = Field(
        default=None, description="Whether any scholarship was awarded"
    )
    alumni_scholarship_amount: int | None = Field(
        default=None, description="Scholarship amount in GBP, if stated"
    )
    alumni_nationality: str | None = Field(
        default=None,
        description=(
            "The applicant's nationality/country of origin, typically stated on a "
            "passport. This is DIFFERENT from alumni_current_residence_country (where "
            "they currently live, which may be a different country) and from "
            "alumni_original_pref_countries (where they wanted to STUDY, not where "
            "they're from). Report only when a document explicitly states nationality "
            "or citizenship — never infer it from a visa, address, or study preference."
        ),
    )
    alumni_current_residence_country: str | None = Field(
        default=None,
        description=(
            "The country the applicant CURRENTLY physically resides in, typically "
            "found on visa documents, a CV's address, or an employment/experience "
            "letter. This is DIFFERENT from alumni_nationality (their country of "
            "origin, which may be a different country) and from "
            "alumni_original_pref_countries (where they wanted to study). Report only "
            "when a document explicitly states current residence or a current address "
            "— never infer it from nationality or study preference."
        ),
    )
    alumni_original_pref_countries: list[str] = Field(
        default_factory=list, description="Countries the applicant originally preferred"
    )
    alumni_visa_rejection_history: list[str] = Field(
        default_factory=list, description="Countries that previously rejected a visa application"
    )
    alumni_preferred_subjects: list[str] = Field(
        default_factory=list,
        description="Subjects/fields of study the applicant originally wanted to pursue",
    )
    alumni_preferred_intakes: list[str] = Field(
        default_factory=list,
        description="Intakes (e.g. 'September 2025') the applicant originally preferred",
    )

    @model_validator(mode="after")
    def _validate_english_test_pair(self) -> "ExtractedAlumniProfile":
        """alumni_english_test_type/alumni_english_test_score are a pair --
        both null (no test mentioned) or both set (a specific test and its
        score), never one without the other. When both are set, reuses
        EnglishTestSchema's own per-type range validation rather than
        duplicating those numeric rules here."""
        has_type = self.alumni_english_test_type is not None
        has_score = self.alumni_english_test_score is not None
        if has_type != has_score:
            raise ValueError(
                "alumni_english_test_type and alumni_english_test_score must be reported "
                "together, or both left null"
            )
        if has_type:
            EnglishTestSchema(
                test_type=self.alumni_english_test_type, score=self.alumni_english_test_score
            )
        return self


class DocumentExtraction(ExtractedAlumniProfile):
    """Pass-2 output for ONE document — the same flat value fields as
    ExtractedAlumniProfile, plus a document_type classification the merge
    step (pass 3) needs to weigh sources by authority. document_type is
    deliberately NOT on ExtractedAlumniProfile itself: that class is also
    reused for the MERGED/confirmed profile shape (ConfirmedProfile, the
    alumni_profiles storage row), where "which document is this" is
    meaningless — a merged profile describes one student's chosen facts,
    not a single source document."""

    document_type: DocumentType = Field(
        description=(
            "What kind of document this is, based on its actual content — never "
            "guess from the filename. 'certificate' = a degree/award/completion "
            "certificate. 'transcript' = an academic transcript or mark sheet "
            "listing courses/grades. 'sop' = a statement of purpose / personal "
            "statement essay. 'cv' = a resume/CV listing experience and education. "
            "'recommendation_letter' = a reference/recommendation letter written by "
            "a third party (professor, employer) on the applicant's behalf. "
            "'other' = anything else (passport, permit, financial document, etc.)."
        )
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
- Lists (preferred countries, preferred subjects, preferred intakes, visa
  rejections) are empty when not mentioned.
- alumni_english_test_type and alumni_english_test_score are a PAIR — report
  both together, or leave both null; never one without the other. Identify
  the SPECIFIC test actually named in the document: 'ielts' for IELTS, 'pte'
  for PTE Academic, 'toefl' for TOEFL (iBT). If a score is stated but no
  specific test name is identifiable, use 'other'. Never default to 'ielts'
  just because it is the most common test — read the actual name stated.
- alumni_preferred_subjects and alumni_preferred_intakes describe what the
  applicant ORIGINALLY WANTED before being accepted — e.g. an SOP stating
  "I hoped to study Data Science" or "I was aiming for a September 2025
  start." This is a PREFERENCE stated in the document, never the subject/
  intake they were actually accepted into — that outcome is recorded
  separately, at a later stage, and is never present in these documents
  anyway.
- alumni_previous_degree_completion_year is the YEAR only — never infer a
  month or day even if a full date is stated.
- alumni_moi_accepted and alumni_english_requirement_waived are DIFFERENT
  facts, not two ways to say the same thing: alumni_moi_accepted means a
  specific Medium-of-Instruction letter was submitted and accepted;
  alumni_english_requirement_waived means the English-proficiency
  requirement was waived some other way (e.g. because of the applicant's
  country/institution of prior education), independent of whether an MOI
  letter exists. Only set either to true when a document explicitly says
  so — never infer either just because an English test score is absent.
- There are THREE distinct country-related facts — never conflate them or
  infer one from another: alumni_nationality (country of origin/passport
  nationality), alumni_current_residence_country (the country the
  applicant physically lives in RIGHT NOW, from a visa/CV/employment
  letter), and alumni_original_pref_countries (countries the applicant
  wanted to STUDY in — a preference, not a fact about where they are or
  are from). A person's nationality, current residence, and study
  preference are commonly three DIFFERENT countries — report each only
  when a document explicitly states that specific fact.
- alumni_previous_degree_level and alumni_grade_descriptor are DIFFERENT
  facts, even though both can contain overlapping vocabulary like
  "Honours" — never confuse a degree's TITLE with the GRADE/CLASSIFICATION
  achieved within it:
    - "Bachelor of Science (Honours) in Computer Science" states the
      qualification's NAME/TITLE only → alumni_previous_degree_level =
      "Bachelor of Science (Honours)" (or similar, as stated).
      alumni_grade_descriptor stays null UNLESS the document separately
      states what classification was actually achieved.
    - "...awarded a Bachelor of Science (Honours), graduating with First
      Class Honours" states BOTH: alumni_previous_degree_level =
      "Bachelor of Science (Honours)" AND alumni_grade_descriptor =
      "First Class Honours" (the achieved classification).
    - "MSc Data Science — Distinction" → alumni_previous_degree_level =
      "MSc", alumni_grade_descriptor = "Distinction". Masters degrees
      commonly use Distinction/Merit/Pass, not numeric-derived classes.
    - "CGPA: 3.75 (First Class)" → alumni_cgpa = 3.75 AND
      alumni_grade_descriptor = "First Class" — report BOTH; a numeric
      grade being present does not mean the qualitative one should be
      dropped.
    - A CV or SOP that lists a degree with no grade information of any
      kind (numeric or qualitative) leaves BOTH alumni_cgpa and
      alumni_grade_descriptor null — do not infer a grade merely because
      a degree is mentioned.
- document_type is classified from the document's actual content and
  structure, never guessed from the filename."""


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


async def extract_profile(llm: StructuredLLM, redacted_text: str) -> DocumentExtraction:
    return await llm.generate_structured(
        system=EXTRACTION_SYSTEM_PROMPT,
        user=f"Anonymized application documents:\n{redacted_text[:MAX_EXTRACTION_CHARS]}",
        schema=DocumentExtraction,
    )
