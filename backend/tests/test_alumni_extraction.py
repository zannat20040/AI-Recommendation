"""extract_document_text()'s OCR fallback branch — scoped to the proven
empty-text signature, never a filename-based guess. Also covers
ExtractedAlumniProfile's English-test pairing rule (alumni_english_test_type/
alumni_english_test_score, migration b7d4f19a6c53) and the new preferred-
subjects/preferred-intakes list fields."""

import pytest
from pydantic import ValidationError

from app.services.alumni_extraction import ExtractedAlumniProfile
from app.services.document_text import (
    OcrNotConfiguredError,
    UnsupportedDocumentError,
    extract_document_text,
)

RESUME_TXT = b"Computer Science graduate, CGPA 3.60/4.00.\n"


class _FakePdfOcr:
    def __init__(self, text: str = "OCR'd content") -> None:
        self.text = text
        self.calls: list[bytes] = []
        self.image_calls: list[bytes] = []

    def extract_text(self, data: bytes) -> str:
        self.calls.append(data)
        return self.text

    def extract_text_from_image(self, data: bytes) -> str:
        self.image_calls.append(data)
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
        extract_document_text("video.mp4", b"binary", _FakePdfOcr())


def test_jpg_always_goes_straight_to_ocr_no_text_layer_check_first() -> None:
    """Unlike a PDF, a raw image has no 'extractable text layer' to check
    first -- it's just a photo, straight to OCR every time (2026-10, real
    CRM-export gap: a passport/certificate photo uploaded directly, not
    wrapped in a PDF)."""
    fake = _FakePdfOcr(text="Bachelor of Science in Computer Science, CGPA 3.8/4.0.")

    result = extract_document_text("Passport.jpg", b"fake jpeg bytes", fake)

    assert result == "Bachelor of Science in Computer Science, CGPA 3.8/4.0."
    assert fake.image_calls == [b"fake jpeg bytes"]
    assert fake.calls == []  # never the PDF-page OCR path


def test_png_also_goes_straight_to_ocr() -> None:
    fake = _FakePdfOcr(text="MSc Data Science")
    result = extract_document_text("certificate.png", b"fake png bytes", fake)
    assert result == "MSc Data Science"
    assert fake.image_calls == [b"fake png bytes"]


def test_jpg_with_ocr_disabled_fails_loudly() -> None:
    with pytest.raises(OcrNotConfiguredError, match="Passport.jpg"):
        extract_document_text("Passport.jpg", b"fake jpeg bytes", None)


def test_pdf_with_real_text_never_triggers_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.document_text.extract_pdf_text",
        lambda data, filename=None, password=None: (
            "Bachelor of Science in Computer Science, First Class Honours."
        ),
    )
    fake = _FakePdfOcr()

    result = extract_document_text("transcript.pdf", b"%PDF-fake", fake)

    assert "Bachelor of Science" in result
    assert fake.calls == []


def test_empty_text_pdf_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.document_text.extract_pdf_text", lambda data, filename=None, password=None: ""
    )
    fake = _FakePdfOcr(text="MSc Data Science, awarded 2023, CGPA 3.8/4.0")

    result = extract_document_text("certificate.pdf", b"%PDF-scanned", fake)

    assert result == "MSc Data Science, awarded 2023, CGPA 3.8/4.0"
    assert fake.calls == [b"%PDF-scanned"]  # OCR ran on the SAME original bytes


def test_near_empty_text_pdf_also_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stray page-number artifact ('Page 3') isn't real content either --
    the empty-text signature is deliberately a threshold, not an exact
    match, per the proven real-world diagnosis."""
    monkeypatch.setattr(
        "app.services.document_text.extract_pdf_text",
        lambda data, filename=None, password=None: "Page 3",
    )
    fake = _FakePdfOcr(text="Postgraduate Diploma in Project Management")

    result = extract_document_text("certificate.pdf", b"%PDF-scanned", fake)

    assert result == "Postgraduate Diploma in Project Management"


def test_empty_text_pdf_with_no_ocr_configured_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.document_text.extract_pdf_text", lambda data, filename=None, password=None: ""
    )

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


# ── ExtractedAlumniProfile's English-test pairing rule ──


def test_english_test_type_and_score_default_to_both_null() -> None:
    profile = ExtractedAlumniProfile()
    assert profile.alumni_english_test_type is None
    assert profile.alumni_english_test_score is None


@pytest.mark.parametrize(
    "test_type,score",
    [("ielts", 7.0), ("ielts", 6.5), ("pte", 65), ("toefl", 100), ("other", 42)],
)
def test_valid_english_test_pairs_are_accepted(test_type: str, score: float) -> None:
    profile = ExtractedAlumniProfile(
        alumni_english_test_type=test_type, alumni_english_test_score=score
    )
    assert profile.alumni_english_test_type == test_type
    assert profile.alumni_english_test_score == score


@pytest.mark.parametrize(
    "kwargs",
    [
        {"alumni_english_test_type": "ielts"},  # type without score
        {"alumni_english_test_score": 7.0},  # score without type
    ],
)
def test_english_test_type_and_score_must_be_reported_together(kwargs: dict) -> None:
    with pytest.raises(ValidationError, match="must be reported together"):
        ExtractedAlumniProfile(**kwargs)


@pytest.mark.parametrize(
    "test_type,bad_score",
    [
        ("ielts", 9.25),  # not a 0.5 increment
        ("ielts", 9.5),  # above the 0-9 IELTS band
        ("pte", 65.5),  # PTE is whole points only
        ("pte", 5),  # below PTE's 10-90 range
        ("toefl", 130),  # above TOEFL's 0-120 range
    ],
)
def test_english_test_score_out_of_range_for_its_type_is_rejected(
    test_type: str, bad_score: float
) -> None:
    """Reuses EnglishTestSchema's own range validation rather than
    duplicating it -- each test's real scale is enforced even though
    ExtractedAlumniProfile stores the pair as two flat fields, not a nested
    EnglishTestSchema object."""
    with pytest.raises(ValidationError):
        ExtractedAlumniProfile(
            alumni_english_test_type=test_type, alumni_english_test_score=bad_score
        )


def test_preferred_subjects_and_intakes_default_to_empty_list() -> None:
    profile = ExtractedAlumniProfile()
    assert profile.alumni_preferred_subjects == []
    assert profile.alumni_preferred_intakes == []
