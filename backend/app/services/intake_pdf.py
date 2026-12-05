"""Course-intake PDF data sheet, rendered fresh in memory (never stored).

One PDF per INTAKE (docs/adr-intake-based-courses.md): it becomes that
intake's own university_pdf_sources row, so a scrape of just that source and
the existing per-source cutover replace exactly this intake's chunks.

Same deterministic, no-LLM template philosophy as course_pdf.py, and it
reuses that module's helpers. Every section states the fact or states its
absence, so a field the source did not give is never silently omitted AND
never invented. The intake's month/year is in the title and in every section
heading, so a chunk always says which intake it describes (retrieval and the
AI reasoning can tell October 2027 from February 2027).
"""

import io
from datetime import date
from html import escape

from xhtml2pdf import pisa

from app.services.course_pdf import (
    _BODY_SIZE,
    _FONT_STACK,
    _HEADING_SIZE,
    _cap_filename_length,
    _fmt_date,
    _normalize_casing,
    _oxford_join,
    sanitize_filename_component,
)
from app.services.courses import Course, Intake, IntakeData


def _ascii_money(value: str) -> str:
    """xhtml2pdf renders non-ASCII glyphs wrongly (see course_pdf.py), so a
    pound sign is written as 'GBP ' -- matching the existing course PDFs."""
    return value.replace("£", "GBP ").replace("  ", " ")


def _text(value: str | None) -> str | None:
    cleaned = _normalize_casing(value) if value else None
    return _ascii_money(cleaned) if cleaned else None


def build_intake_pdf_filename(course: Course, intake: Intake) -> str:
    stem = sanitize_filename_component(f"{course.course_name} {intake.label}")
    return f"{_cap_filename_length(stem, '.pdf')}.pdf"


def _details(course: Course, intake: Intake) -> list[str]:
    where = f" offered at {course.campus}" if course.campus else ""
    sentences = [f"{course.course_name} is a {course.degree_level} programme{where}."]
    bits = []
    if course.duration:
        bits.append(f"runs for {course.duration}")
    if course.study_mode:
        bits.append(f"is available as {course.study_mode}")
    if bits:
        sentences.append(f"The course {' and '.join(bits)}.")
    sentences.append(f"This information is for the {intake.label} intake.")
    return sentences


def _requirements(d: IntakeData) -> list[str]:
    def line(label: str, value: str | None, absent: str) -> str:
        cleaned = _text(value)
        return f"{label}: {cleaned}" if cleaned else absent

    sentences = [
        line(
            "Academic entry requirement",
            d.academic_requirement,
            "No academic entry requirement is listed for this intake.",
        ),
        line(
            "English language requirement",
            d.english_requirement,
            "No English language requirement is listed for this intake.",
        ),
        line(
            "Country-specific requirement",
            d.country_specific_requirement,
            "No country-specific requirements are listed for this intake.",
        ),
    ]
    if d.required_documents:
        sentences.append(f"Required documents: {_oxford_join(d.required_documents)}.")
    else:
        sentences.append("No specific document list is recorded for this intake.")
    sentences.append(
        line(
            "Additional requirement",
            d.additional_requirements,
            "No additional requirements are listed.",
        )
    )
    return sentences


def _fees(d: IntakeData) -> list[str]:
    sentences: list[str] = []
    if fees := _text(d.fees):
        sentences.append(fees)
    if d.tuition_annual_gbp is not None:
        sentences.append(f"Headline annual tuition fee: GBP {d.tuition_annual_gbp:,}.")
    if d.deposit_amount_gbp is not None:
        sentences.append(
            "No deposit is required to secure a place."
            if d.deposit_amount_gbp == 0
            else f"A deposit of GBP {d.deposit_amount_gbp:,} is required."
        )
    return sentences or ["No fee information is listed for this intake."]


def _scholarships(d: IntakeData) -> list[str]:
    if not d.scholarships:
        return (
            ["No scholarship is available for this intake."]
            if d.no_scholarship
            else ["No scholarships are currently listed for this intake."]
        )
    out = []
    for s in d.scholarships:
        parts = [f"{s.name}:"]
        if s.eligibility:
            parts.append(_text(s.eligibility) or "")
        if s.amount:
            parts.append(f"Award: {_ascii_money(s.amount)}.")
        if s.deadline:
            parts.append(f"Deadline: {_fmt_date(s.deadline)}.")
        out.append(" ".join(p for p in parts if p))
    return out


def _accommodation(d: IntakeData) -> list[str]:
    uni = _text(d.university_accommodation)
    private = _text(d.private_accommodation)
    return [
        (
            f"University accommodation: {uni}"
            if uni
            else "No university accommodation information is listed."
        ),
        (
            f"Private accommodation: {private}"
            if private
            else "No private accommodation information is listed."
        ),
    ]


def _dated(label: str, value: date | None, absent: str) -> str:
    return f"{label}: {_fmt_date(value)}." if value else absent


def _dates(d: IntakeData) -> list[str]:
    return [
        _dated(
            "Application deadline", d.application_deadline, "No application deadline has been set."
        ),
        _dated(
            "Scholarship deadline", d.scholarship_deadline, "No scholarship deadline has been set."
        ),
        _dated("Deposit deadline", d.deposit_deadline, "No deposit deadline has been set."),
        _dated("CAS deadline", d.cas_deadline, "No CAS deadline has been set."),
    ]


def _enrolment(d: IntakeData) -> list[str]:
    return [
        _dated("Induction date", d.induction_date, "No induction date has been set."),
        _dated("Course start date", d.course_start_date, "No course start date has been set."),
        _dated(
            "Latest arrival date", d.latest_arrival_date, "No latest arrival date has been set."
        ),
    ]


def _sections(course: Course, intake: Intake) -> list[tuple[str, list[str]]]:
    d = intake.data
    return [
        ("Course Details", _details(course, intake)),
        ("Entry Requirements", _requirements(d)),
        ("Fees", _fees(d)),
        ("Scholarships", _scholarships(d)),
        ("Accommodation", _accommodation(d)),
        ("Important Dates", _dates(d)),
        ("Enrolment", _enrolment(d)),
    ]


def build_intake_html(course: Course, intake: Intake, university_name: str) -> str:
    label = f"{course.course_name} {course.degree_level} {intake.label} intake"
    top_heading = f"{university_name} -- {course.course_name} ({intake.label} intake)"
    sections = "".join(f"""
        <div class="section">
          <div class="heading">{escape(f"{label} {title}")}</div>
          {"".join(f"<p>{escape(s)}</p>" for s in sentences)}
        </div>""" for title, sentences in _sections(course, intake))
    return f"""\
<!doctype html>
<html>
  <head>
    <style>
      @page {{ size: A4; margin: 1in; }}
      body {{
        font-family: {_FONT_STACK}; font-size: {_BODY_SIZE};
        color: #000; background-color: #fff;
      }}
      .heading {{ font-size: {_HEADING_SIZE}; font-weight: normal; margin: 0 0 6px 0; }}
      .section {{ margin: 0 0 16px 0; }}
      p {{ margin: 0 0 6px 0; line-height: 1.4; text-align: left; }}
    </style>
  </head>
  <body>
    <div class="heading">{escape(top_heading)}</div>
    {sections}
    <p>Generated from the current stored data for this course intake.</p>
  </body>
</html>
"""


def render_intake_pdf(course: Course, intake: Intake, university_name: str) -> bytes:
    """Always computed fresh from the rows passed in; UTF-8 bytes in (same
    xhtml2pdf text-layer reasoning as course_pdf.render_course_pdf)."""
    html = build_intake_html(course, intake, university_name)
    buffer = io.BytesIO()
    result = pisa.CreatePDF(html.encode("utf-8"), dest=buffer, encoding="utf-8")
    if result.err:
        raise RuntimeError(f"PDF generation failed for intake {intake.id}")
    return buffer.getvalue()
