"""Intake PDF rendering: deterministic, honest about absence, intake-labelled."""

import io
from datetime import date, datetime

from pypdf import PdfReader

from app.services import intake_pdf
from app.services.courses import Course, Intake, IntakeData, IntakeScholarship

_NOW = datetime(2026, 12, 5)
_COURSE = Course(
    id=1,
    master_university_id="uni-x",
    course_name="MSc Accounting & Finance",
    degree_level="MSc",
    campus="London",
    study_mode="Full-time",
    duration="1 year",
    ai_created=False,
    needs_review=False,
    created_at=_NOW,
    updated_at=_NOW,
)


def _intake(data: IntakeData, month: int = 10, year: int = 2027) -> Intake:
    return Intake(
        id=5,
        course_id=1,
        intake_month=month,
        intake_year=year,
        status="active",
        inactive_reason=None,
        inactive_at=None,
        data=data,
        field_provenance={},
        pushed_pdf_source_id=None,
        pushed_at=None,
        last_refreshed_at=None,
        last_refresh_state=None,
        last_refresh_error=None,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _pdf_text(intake: Intake) -> str:
    pdf = intake_pdf.render_intake_pdf(_COURSE, intake, "Bloomsbury Institute London")
    assert pdf.startswith(b"%PDF-")
    return " ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages)


def test_filename_carries_course_and_intake() -> None:
    name = intake_pdf.build_intake_pdf_filename(_COURSE, _intake(IntakeData()))
    assert name == "MSc Accounting & Finance October 2027.pdf"


def test_filename_strips_forbidden_characters_and_caps_length() -> None:
    course = _COURSE.model_copy(update={"course_name": 'A/B: "C"? ' + "x" * 400})
    name = intake_pdf.build_intake_pdf_filename(course, _intake(IntakeData()))
    assert len(name) <= 200 and name.endswith(".pdf")
    forbidden = ["<", ">", ":", '"', "/", chr(92), "|", "?", "*"]
    assert not any(c in name for c in forbidden)


def test_every_section_names_the_intake() -> None:
    text = " ".join(_pdf_text(_intake(IntakeData())).split())
    assert text.count("October 2027 intake") >= 8  # title + 7 section headings


def test_empty_intake_states_absence_and_invents_nothing() -> None:
    text = " ".join(_pdf_text(_intake(IntakeData())).split())
    for phrase in (
        "No academic entry requirement is listed",
        "No English language requirement is listed",
        "No fee information is listed",
        "No scholarships are currently listed",
        "No application deadline has been set",
    ):
        assert phrase in text
    assert "IELTS" not in text and "GBP" not in text


def test_filled_intake_renders_the_narrative_and_pound_as_gbp() -> None:
    data = IntakeData(
        english_requirement="IELTS 6.0 with at least 5.5 in each skill.",
        fees="The fee is £12,000 for the whole one-year course.",
        tuition_annual_gbp=12000,
        deposit_amount_gbp=0,
        scholarships=[IntakeScholarship(name="Postgraduate Scholarship", amount="£5,000")],
        application_deadline=date(2027, 9, 1),
        required_documents=["Passport", "Transcript"],
    )
    text = " ".join(_pdf_text(_intake(data)).split())
    assert "IELTS 6.0 with at least 5.5 in each skill." in text
    assert "GBP 12,000 for the whole one-year course" in text
    assert "£" not in text  # non-ASCII would render as mismatched glyphs
    assert "Headline annual tuition fee: GBP 12,000" in text
    assert "No deposit is required" in text
    assert "Postgraduate Scholarship" in text and "GBP 5,000" in text
    assert "1 September 2027" in text
    assert "Passport and Transcript" in text


def test_explicit_no_scholarship_reads_differently_from_not_entered() -> None:
    reviewed = " ".join(_pdf_text(_intake(IntakeData(no_scholarship=True))).split())
    assert "No scholarship is available for this intake" in reviewed
