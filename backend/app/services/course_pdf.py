"""Course PDF data sheets, rendered fresh at download time.

Deterministic sentence templates only -- no LLM call anywhere in this
file. Verified (2026-08-20) against realistic messy admin inputs
(redundant country restatement, ALL-CAPS typing, run-on eligibility
prose) that a template handles every field here without a rephrase
step: the data team types directly into a structured FORM (never
messy extracted document text), so free-text fields already arrive as
clean first-party prose -- the same reasoning alumni_story.py's own
docstring documents for replacing its old per-story LLM call.

Every sentence follows the same "state the fact, or state its absence"
rule as build_alumni_story_text() -- a field is never silently omitted.

PDF rendering uses xhtml2pdf (pure Python, no native libs) -- WeasyPrint
was tried first and confirmed unusable on this Windows dev machine
(missing libgobject-2.0-0/Pango/Cairo system libraries it needs at
import time); xhtml2pdf rendered a real PDF immediately with the same
pip install. A course info sheet is a fixed, table/section layout, not
something that needs xhtml2pdf's weaker (CSS2.1-era) engine to strain
against.

Nothing here is ever cached or stored: build_course_html/render_
course_pdf both take a CourseEntry read fresh from the DB moments
before, so an edit is reflected on the very next download.
"""

import io
import re
import zipfile
from datetime import date
from html import escape

from xhtml2pdf import pisa

from app.services.course_entries import CourseEntry

MAX_COURSES_PER_ZIP = 600
_MAX_FILENAME_LENGTH = 200
_FORBIDDEN_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')

_INDIGO = "#696cff"
_INK = "#1c2321"
_INK_MUTED = "#6b7280"
_FONT_STACK = "Helvetica, Arial, sans-serif"


class TooManyCoursesForZipError(Exception):
    def __init__(self, count: int) -> None:
        super().__init__(f"{count} courses requested; the ZIP limit is {MAX_COURSES_PER_ZIP}")
        self.count = count


def _normalize_casing(value: str | None) -> str | None:
    """Same ALL-CAPS-artifact fix as alumni_story.py._normalize_casing --
    duplicated rather than imported since this is a separate feature
    domain with no other shared dependency on that module."""
    if value is None:
        return None
    value = value.strip()
    letters = [c for c in value if c.isalpha()]
    if not letters:
        return value
    upper_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
    return value.title() if upper_ratio > 0.8 else value


def _oxford_join(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return f"{', '.join(items[:-1])}, and {items[-1]}"


def _fmt_date(value: date | None) -> str | None:
    # %-d (no leading zero) isn't portable -- it's glibc-only and raises
    # ValueError on Windows's strftime -- so the day is formatted separately.
    return f"{value.day} {value.strftime('%B %Y')}" if value else None


def sanitize_filename_component(name: str) -> str:
    """Strips filesystem-forbidden characters (< > : " / \\ | ? *),
    replacing each with a hyphen; human-readable otherwise (spaces,
    parentheses, capitals all preserved), per the confirmed design."""
    cleaned = _FORBIDDEN_FILENAME_CHARS.sub("-", name).strip()
    return re.sub(r"\s+", " ", cleaned)


def _cap_filename_length(stem: str, extension: str) -> str:
    """Caps the TOTAL filename (stem + extension) at 200 chars, always
    truncating the stem, never the extension."""
    budget = _MAX_FILENAME_LENGTH - len(extension)
    return stem if len(stem) <= budget else stem[:budget].rstrip()


def build_course_pdf_filename(entry: CourseEntry) -> str:
    """'{Course Name} {Intake Month} {Year}.pdf' -- intakes are free text
    (e.g. "September 2026"), so the first/nearest listed intake is used
    verbatim for a multi-intake course, matching the confirmed pattern."""
    intakes = entry.fields.course_details.intakes
    intake_label = intakes[0] if intakes else ""
    stem = sanitize_filename_component(f"{entry.course_name} {intake_label}".strip())
    stem = _cap_filename_length(stem, ".pdf")
    return f"{stem}.pdf"


def build_course_zip_filename(university_name: str) -> str:
    stem = sanitize_filename_component(university_name)
    stem = _cap_filename_length(stem, ".zip")
    return f"{stem}.zip"


def _course_details_sentences(entry: CourseEntry) -> list[str]:
    d = entry.fields.course_details
    sentences = [
        f"{d.course_name} is a {d.degree_level} programme offered at {d.campus}.",
        f"The course runs for {d.duration} and is available as {d.study_mode}.",
    ]
    if d.intakes:
        sentences.append(f"This course has intakes in {_oxford_join(d.intakes)}.")
    else:
        sentences.append("No intake dates are currently listed for this course.")
    return sentences


def _entry_requirements_sentences(entry: CourseEntry) -> list[str]:
    r = entry.fields.entry_requirements
    sentences = [f"Academic entry requirement: {_normalize_casing(r.academic)}"]
    if r.english_test_type and r.english_min_score is not None:
        notes = f", {r.english_notes}" if r.english_notes else ""
        sentences.append(
            f"English language requirement: {r.english_test_type} {r.english_min_score}{notes}."
        )
    else:
        sentences.append("No standalone English test score is required for this course.")
    if r.country_specific_requirements:
        sentences.append(
            f"Country-specific requirement: {_normalize_casing(r.country_specific_requirements)}"
        )
    else:
        sentences.append("No additional country-specific requirements apply to this course.")
    if r.required_documents:
        sentences.append(f"Required documents: {_oxford_join(r.required_documents)}.")
    else:
        sentences.append("No specific document list has been recorded for this course.")
    if r.additional_requirements:
        sentences.append(f"Additional requirement: {_normalize_casing(r.additional_requirements)}")
    else:
        sentences.append("No additional requirements beyond the above apply.")
    return sentences


def _fees_sentences(entry: CourseEntry) -> list[str]:
    f = entry.fields.fees
    sentences = [f"Annual tuition fee: £{f.tuition_annual_gbp:,}."]
    if f.deposit_amount_gbp is not None:
        notes = f", {f.deposit_notes}" if f.deposit_notes else ""
        sentences.append(f"A deposit of £{f.deposit_amount_gbp:,} is required{notes}.")
    else:
        sentences.append("No deposit is required to secure a place.")
    return sentences


def _scholarship_sentences(entry: CourseEntry) -> list[str]:
    scholarships = entry.fields.scholarships
    if not scholarships:
        return ["No scholarships are currently listed for this course."]
    sentences = []
    for s in scholarships:
        deadline = f", deadline {_fmt_date(s.deadline)}" if s.deadline else ""
        sentences.append(f"{s.name}: {s.eligibility} Award: {s.amount}{deadline}.")
    return sentences


def _accommodation_sentences(entry: CourseEntry) -> list[str]:
    a = entry.fields.accommodation
    return [
        (
            f"University accommodation: {a.university_accommodation}"
            if a.university_accommodation
            else "No university-managed accommodation information is listed for this course."
        ),
        (
            f"Private accommodation: {a.private_accommodation}"
            if a.private_accommodation
            else "No private accommodation information is listed for this course."
        ),
    ]


def _important_dates_sentences(entry: CourseEntry) -> list[str]:
    dates = entry.fields.important_dates
    fields = [
        ("Application deadline", dates.application_deadline),
        ("Scholarship deadline", dates.scholarship_deadline),
        ("Deposit deadline", dates.deposit_deadline),
        ("CAS deadline", dates.cas_deadline),
    ]
    return [
        f"{label}: {_fmt_date(value)}." if value else f"No {label.lower()} has been set."
        for label, value in fields
    ]


def _enrolment_sentences(entry: CourseEntry) -> list[str]:
    e = entry.fields.enrolment
    sentences = []
    sentences.append(
        f"Induction begins on {_fmt_date(e.induction_date)}."
        if e.induction_date
        else "No induction date has been set."
    )
    sentences.append(
        f"Course start date: {_fmt_date(e.course_start_date)}."
        if e.course_start_date
        else "No course start date has been set."
    )
    sentences.append(
        f"Students should arrive no later than {_fmt_date(e.latest_arrival_date)}."
        if e.latest_arrival_date
        else "No latest arrival date has been set."
    )
    return sentences


def _sections(entry: CourseEntry) -> list[tuple[str, list[str]]]:
    return [
        ("Course Details", _course_details_sentences(entry)),
        ("Entry Requirements", _entry_requirements_sentences(entry)),
        ("Fees", _fees_sentences(entry)),
        ("Scholarships", _scholarship_sentences(entry)),
        ("Accommodation", _accommodation_sentences(entry)),
        ("Important Dates", _important_dates_sentences(entry)),
        ("Enrolment", _enrolment_sentences(entry)),
    ]


def build_course_html(entry: CourseEntry, university_name: str) -> str:
    """Builds the HTML/CSS xhtml2pdf renders -- hand-written f-strings,
    no templating engine (same convention as email_render.py, the only
    other place this codebase builds HTML server-side)."""
    section_html = ""
    for title, sentences in _sections(entry):
        items = "".join(f"<li>{escape(s)}</li>" for s in sentences)
        section_html += f"""
            <div class="section">
              <div class="section-title">{escape(title)}</div>
              <ul>{items}</ul>
            </div>"""

    return f"""\
<!doctype html>
<html>
  <head>
    <style>
      @page {{ size: A4; margin: 2cm; }}
      body {{ font-family: {_FONT_STACK}; color: {_INK}; font-size: 11pt; }}
      .header {{ background-color: {_INDIGO}; color: #ffffff; padding: 14px 18px; margin-bottom: 16px; }}
      .header .university {{ font-size: 12pt; font-weight: bold; }}
      .header .course {{ font-size: 16pt; font-weight: bold; margin-top: 4px; }}
      .header .degree {{ font-size: 10pt; margin-top: 2px; }}
      .section {{ margin-bottom: 14px; }}
      .section-title {{
        font-size: 12pt; font-weight: bold; color: {_INDIGO};
        border-bottom: 1px solid {_INDIGO}; padding-bottom: 3px; margin-bottom: 6px;
      }}
      ul {{ margin: 0; padding-left: 18px; }}
      li {{ margin-bottom: 4px; line-height: 1.4; }}
      .footer {{ margin-top: 18px; font-size: 8pt; color: {_INK_MUTED}; }}
    </style>
  </head>
  <body>
    <div class="header">
      <div class="university">{escape(university_name)}</div>
      <div class="course">{escape(entry.course_name)}</div>
      <div class="degree">{escape(entry.degree_level)}</div>
    </div>
    {section_html}
    <div class="footer">Generated from the current stored data for this course.</div>
  </body>
</html>
"""


def render_course_pdf(entry: CourseEntry, university_name: str) -> bytes:
    """Always computed fresh from the CourseEntry passed in -- callers
    read the row immediately before calling this, nothing is cached.

    The HTML MUST be passed as UTF-8 bytes, not a str -- real, verified
    bug (2026-08-20): xhtml2pdf.CreatePDF(str) silently mangles any
    non-ASCII character (confirmed with '£' -> '�' in the actual
    PDF content stream, not just a terminal-display artifact) regardless
    of an `encoding=` kwarg or a <meta charset> tag; encoding the source
    to bytes before the call is the only combination that renders '£'
    correctly, tested directly against pypdf-extracted output."""
    html = build_course_html(entry, university_name)
    buffer = io.BytesIO()
    result = pisa.CreatePDF(html.encode("utf-8"), dest=buffer, encoding="utf-8")
    if result.err:
        raise RuntimeError(f"PDF generation failed for course {entry.id}")
    return buffer.getvalue()


def render_courses_zip(entries: list[CourseEntry], university_name: str) -> bytes:
    """Flat ZIP (no sub-folders), fully in-memory -- mirrors the
    zip-bomb-guard discipline from alumni_intake.py's ZIP READING path
    (bound the amount of work up front) on the write side instead."""
    if len(entries) > MAX_COURSES_PER_ZIP:
        raise TooManyCoursesForZipError(len(entries))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        used_names: dict[str, int] = {}
        for entry in entries:
            filename = build_course_pdf_filename(entry)
            # Two courses can sanitize/truncate to the same filename (e.g.
            # identical course name + intake) -- de-duplicate rather than
            # silently overwrite one course's PDF with another's inside the zip.
            if filename in used_names:
                used_names[filename] += 1
                stem, _, ext = filename.rpartition(".")
                filename = f"{stem} ({used_names[filename]}).{ext}"
            else:
                used_names[filename] = 0
            archive.writestr(filename, render_course_pdf(entry, university_name))
    return buffer.getvalue()
