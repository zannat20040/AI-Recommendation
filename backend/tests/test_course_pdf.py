"""Unit tests for course_pdf.py: sentence templates, filename
sanitization, and real PDF/ZIP rendering (no DB, no LLM)."""

from datetime import date, datetime

import pytest

from app.services import course_pdf
from app.services.course_entries import (
    Accommodation,
    CourseDetails,
    CourseEntry,
    CourseEntryFields,
    Enrolment,
    EntryRequirements,
    Fees,
    ImportantDates,
    Scholarship,
)


def _entry(**overrides) -> CourseEntry:
    fields = CourseEntryFields(
        course_details=CourseDetails(
            course_name=overrides.get("course_name", "MBA"),
            degree_level=overrides.get("degree_level", "MBA"),
            duration="1 year full-time",
            intakes=overrides.get("intakes", ["September 2026"]),
            study_mode="Full-time",
            campus="Uxbridge Campus, London",
            programme_period=overrides.get("programme_period", ""),
        ),
        entry_requirements=overrides.get(
            "entry_requirements",
            EntryRequirements(academic="2:2", required_documents=[]),
        ),
        fees=Fees(tuition_annual_gbp=24500),
        scholarships=overrides.get("scholarships", []),
        accommodation=Accommodation(),
        important_dates=ImportantDates(),
        enrolment=Enrolment(),
    )
    return CourseEntry(
        id=1,
        master_university_id="uni-x",
        course_name=fields.course_details.course_name,
        degree_level=fields.course_details.degree_level,
        fields=fields,
        created_at=datetime(2026, 8, 20),
        updated_at=datetime(2026, 8, 20),
    )


# ── sentence templates: fact-or-explicit-absence, never silently omitted ──


def test_entry_requirements_states_absence_when_no_english_test() -> None:
    entry = _entry(entry_requirements=EntryRequirements(academic="2:2", required_documents=[]))
    sentences = course_pdf._entry_requirements_sentences(entry)
    assert "No standalone English test score is required for this course." in sentences


def test_entry_requirements_states_absence_when_no_country_requirement() -> None:
    entry = _entry(entry_requirements=EntryRequirements(academic="2:2", required_documents=[]))
    sentences = course_pdf._entry_requirements_sentences(entry)
    assert "No additional country-specific requirements apply to this course." in sentences


def test_country_specific_requirement_does_not_double_state_via_template() -> None:
    """Regression guard for the redundancy finding from investigation: the
    template's own lead-in must stay generic, since the admin's free text
    often already names the countries itself."""
    entry = _entry(
        entry_requirements=EntryRequirements(
            academic="2:2",
            country_specific_requirements=(
                "Applicants from India and Bangladesh must additionally hold a "
                "minimum of 60% in their HSC or equivalent qualification."
            ),
            required_documents=[],
        )
    )
    sentences = course_pdf._entry_requirements_sentences(entry)
    joined = " ".join(sentences)
    assert joined.count("India and Bangladesh") == 1  # not restated by the lead-in too


def test_academic_requirement_all_caps_is_normalized() -> None:
    entry = _entry(
        entry_requirements=EntryRequirements(
            academic="MUST HAVE MINIMUM 65% IN HSC/A-LEVEL EXAMS", required_documents=[]
        )
    )
    sentences = course_pdf._entry_requirements_sentences(entry)
    assert "MUST HAVE MINIMUM" not in sentences[0]
    assert "Must Have Minimum" in sentences[0]


def test_academic_requirement_strips_crm_pasted_html() -> None:
    """Real, confirmed 2026-10: ~4500 real course entries' academic text
    contains literal <p>/<strong style="...">/<li> markup (a CRM import
    artifact), which rendered as garbled literal tags in the PDF and fed
    noise into the downstream delta-check extraction."""
    entry = _entry(
        entry_requirements=EntryRequirements(
            academic=(
                '<p><strong style="background-color: rgb(247, 247, 247); '
                'color: rgb(52, 53, 54);">Showing requirements for Bangladesh</strong></p>'
                "<p>Bachelors degree (4 years) at 63%-68% in any subject.</p>"
            ),
            required_documents=[],
        )
    )
    sentences = course_pdf._entry_requirements_sentences(entry)
    assert "<" not in sentences[0] and ">" not in sentences[0]
    assert "Showing requirements for Bangladesh" in sentences[0]
    assert "Bachelors degree (4 years) at 63%-68% in any subject." in sentences[0]


def test_scholarships_absence_sentence_when_empty() -> None:
    entry = _entry(scholarships=[])
    assert course_pdf._scholarship_sentences(entry) == [
        "No scholarships are currently listed for this course."
    ]


def test_scholarship_sentence_includes_deadline_when_set() -> None:
    entry = _entry(
        scholarships=[
            Scholarship(
                name="Dean's Scholarship",
                eligibility="First-class applicants.",
                amount="50% tuition waiver",
                deadline=date(2026, 6, 30),
            )
        ]
    )
    sentence = course_pdf._scholarship_sentences(entry)[0]
    assert "Dean's Scholarship" in sentence
    assert "50% tuition waiver" in sentence
    assert "30 June 2026" in sentence


def test_fees_use_plain_gbp_text_not_currency_symbol() -> None:
    """Matches the real reference PDFs exactly (plain "GBP 26,460"-style
    text, never a £ symbol) -- also sidesteps a real, confirmed
    xhtml2pdf 0.2.17 bug where any non-ASCII character (£ included)
    renders as two mismatched glyphs regardless of font, even a
    correctly embedded Unicode TTF font."""
    entry = _entry()
    sentences = course_pdf._fees_sentences(entry)
    assert "Annual tuition fee: GBP 24,500." in sentences
    assert not any("£" in s for s in sentences)


def test_fees_absence_sentence_when_no_deposit() -> None:
    entry = _entry()
    sentences = course_pdf._fees_sentences(entry)
    assert "No deposit is required to secure a place." in sentences


def test_oxford_join() -> None:
    assert course_pdf._oxford_join([]) == ""
    assert course_pdf._oxford_join(["A"]) == "A"
    assert course_pdf._oxford_join(["A", "B"]) == "A and B"
    assert course_pdf._oxford_join(["A", "B", "C"]) == "A, B, and C"


# ── filename sanitization ──


def test_sanitize_filename_strips_forbidden_characters() -> None:
    dirty = 'Course: "Advanced" <Topics> / Study\\Guide | Level? *Max*'
    clean = course_pdf.sanitize_filename_component(dirty)
    for ch in '<>:"/\\|?*':
        assert ch not in clean


def test_sanitize_filename_preserves_readability() -> None:
    clean = course_pdf.sanitize_filename_component("BSc (Hons) Business Information Technology")
    assert clean == "BSc (Hons) Business Information Technology"


def test_filename_caps_total_length_never_truncating_extension() -> None:
    # 255 chars is CourseDetails.course_name's own max_length
    entry = _entry(course_name="X" * 255, intakes=["September 2026"])
    filename = course_pdf.build_course_pdf_filename(entry)
    assert len(filename) <= 200
    assert filename.endswith(".pdf")


def test_single_course_filename_pattern() -> None:
    entry = _entry(
        course_name="BSc (Hons) Business Information Technology", intakes=["September 2026"]
    )
    assert (
        course_pdf.build_course_pdf_filename(entry)
        == "BSc (Hons) Business Information Technology September 2026.pdf"
    )


def test_multi_intake_course_uses_first_intake_in_filename() -> None:
    entry = _entry(course_name="MBA", intakes=["September 2026", "January 2027"])
    assert course_pdf.build_course_pdf_filename(entry) == "MBA September 2026.pdf"


def test_zip_filename_pattern() -> None:
    assert course_pdf.build_course_zip_filename("Brunel University London") == (
        "Brunel University London.zip"
    )


def test_zip_filename_sanitized() -> None:
    assert course_pdf.build_course_zip_filename('Uni: "Best"?') == "Uni- -Best--.zip"


# ── heading structure ──


def test_top_heading_joins_university_name_and_programme_period() -> None:
    entry = _entry(programme_period="Postgraduate Programmes 2026-27")
    html = course_pdf.build_course_html(entry, "Brunel University London")
    assert "Brunel University London -- Postgraduate Programmes 2026-27" in html


def test_top_heading_omits_dangling_separator_when_programme_period_unset() -> None:
    """Real, pre-existing course entries created before this field existed
    have no programme_period value -- the heading must show the bare
    university name, never a trailing "-- "."""
    entry = _entry(programme_period="")
    html = course_pdf.build_course_html(entry, "Aarhus University")
    assert "Aarhus University" in html
    assert "--" not in html


def test_every_section_repeats_course_and_degree_in_its_own_heading() -> None:
    entry = _entry(course_name="Architecture", degree_level="BA (Hons)")
    html = course_pdf.build_course_html(entry, "Aarhus University")
    for title in (
        "Course Details",
        "Entry Requirements",
        "Fees",
        "Scholarships",
        "Accommodation",
        "Important Dates",
        "Enrolment",
    ):
        assert f"Architecture BA (Hons) {title}" in html


# ── real PDF/ZIP generation (xhtml2pdf, in-memory, no disk writes) ──


def test_render_course_pdf_produces_real_pdf_bytes() -> None:
    entry = _entry()
    pdf_bytes = course_pdf.render_course_pdf(entry, "Brunel University London")
    assert pdf_bytes.startswith(b"%PDF")


def test_render_courses_zip_is_flat_no_subfolders() -> None:
    entries = [_entry(course_name="MBA"), _entry(course_name="MSc Data Science")]
    zip_bytes = course_pdf.render_courses_zip(entries, "Brunel University London")

    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        names = archive.namelist()
        assert len(names) == 2
        assert all("/" not in name for name in names)  # flat, no sub-folders


def test_render_courses_zip_deduplicates_identical_filenames() -> None:
    entries = [_entry(course_name="MBA"), _entry(course_name="MBA")]  # same name+intake
    zip_bytes = course_pdf.render_courses_zip(entries, "Brunel University London")

    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        names = archive.namelist()
        assert len(names) == 2
        assert len(set(names)) == 2  # never silently overwritten inside the zip


def test_zip_rejects_over_max_courses() -> None:
    entries = [_entry() for _ in range(course_pdf.MAX_COURSES_PER_ZIP + 1)]
    with pytest.raises(course_pdf.TooManyCoursesForZipError):
        course_pdf.render_courses_zip(entries, "Brunel University London")
