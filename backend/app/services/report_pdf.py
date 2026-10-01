"""Full-depth student recommendation report PDF, rendered fresh at
download time (see app/api/routes/widget.py's GET /widget/reports/{token}
-- never cached, same "always fresh" convention as course_pdf.py's own
download route; the underlying stored MatchResult is immutable once
persisted, so caching the bytes would only save cheap CPU at the cost of
a new binary-storage lifecycle).

Reuses course_pdf.py's own xhtml2pdf mechanism (pisa.CreatePDF on a hand-
written f-string HTML block, in-memory, no disk writes) but NOT its
content-building functions, which are 100% coupled to CourseEntry data --
this file's section/paragraph builders work over MatchResult instead.

Unlike course_pdf.py's template text (100% code-authored ASCII, so the
real xhtml2pdf 0.2.17 non-ASCII-glyph-mismatch bug never bites it), this
report's body text is LLM-generated prose (opening_message, each
candidate's justification, closing_advice, improvement_advice) that can
contain curly quotes, en-dashes, currency symbols, or accented names --
_sanitize_for_pdf actively transliterates/strips those before they ever
reach pisa.CreatePDF, rather than relying on the source never producing
them the way course_pdf.py's own templates do.

Deliberately renders from the DEEP fields only (justification, not
justification_shallow) -- a report is only ever generated after a
student has asked for the full depth (see report_delivery.py)."""

import io
import re
import unicodedata
from html import escape

from xhtml2pdf import pisa

from app.services.matching import MatchResult

_FONT_STACK = "Helvetica, Arial, sans-serif"
_HEADING_SIZE = "14pt"
_BODY_SIZE = "11pt"

_PUNCTUATION_REPLACEMENTS = {
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "–": "-",
    "—": "-",
    "…": "...",
}
_CURRENCY_REPLACEMENTS = {
    "£": "GBP ",
    "€": "EUR ",
    "৳": "BDT ",
}


def _sanitize_for_pdf(text: str) -> str:
    """Transliterates common LLM-prose punctuation/currency symbols to
    plain ASCII, then drops anything else non-ASCII (accented names,
    emoji, etc.) via NFKD decomposition -- see this module's own docstring
    for why this is an active step here, unlike course_pdf.py."""
    for char, replacement in _PUNCTUATION_REPLACEMENTS.items():
        text = text.replace(char, replacement)
    for char, replacement in _CURRENCY_REPLACEMENTS.items():
        text = text.replace(char, replacement)
    text = re.sub(r" {2,}", " ", text)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _paragraphs(text: str) -> str:
    """One <p> per real line/sentence-group in `text` -- justification is
    already newline-separated per point (see matching_ranking.py's own
    prompt), opening_message/closing_advice/improvement_advice are each
    one or two sentences and render as a single paragraph."""
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    return "".join(f"<p>{escape(_sanitize_for_pdf(line))}</p>" for line in lines)


def _section(title: str, text: str | None) -> str:
    if not text:
        return ""
    return f"""
        <div class="section">
          <div class="heading">{escape(title)}</div>
          {_paragraphs(text)}
        </div>"""


def _candidate_section(candidate, rank_display: int) -> str:
    heading = f"{rank_display}. {_sanitize_for_pdf(candidate.university_name)}"
    apply_line = f"<p>Apply: {escape(candidate.apply_url)}</p>" if candidate.apply_url else ""
    return f"""
        <div class="section">
          <div class="heading">{escape(heading)}</div>
          {_paragraphs(candidate.justification)}
          {apply_line}
        </div>"""


def build_report_html(result: MatchResult) -> str:
    sections: list[str] = []
    if not result.ranked_candidates and result.message:
        sections.append(_section("Your Recommendations", result.message))
    sections.append(_section("Your Recommendations", result.opening_message))
    for candidate in result.ranked_candidates:
        sections.append(_candidate_section(candidate, candidate.rank))
    sections.append(_section("Worth Knowing About", result.improvement_advice))
    sections.append(_section("What To Do Next", result.closing_advice))
    section_html = "".join(sections)

    return f"""\
<!doctype html>
<html>
  <head>
    <style>
      @page {{ size: A4; margin: 1in; }}
      body {{
        font-family: {_FONT_STACK}; font-size: {_BODY_SIZE}; font-weight: normal;
        color: #000000; background-color: #ffffff;
      }}
      .heading {{ font-size: {_HEADING_SIZE}; font-weight: normal; margin: 0 0 6px 0; }}
      .section {{ margin: 0 0 16px 0; }}
      p {{ margin: 0 0 6px 0; line-height: 1.4; text-align: left; }}
    </style>
  </head>
  <body>
    <div class="heading">Your University Recommendations</div>
    {section_html}
  </body>
</html>
"""


def render_match_report_pdf(result: MatchResult) -> bytes:
    html = build_report_html(result)
    buffer = io.BytesIO()
    creation_result = pisa.CreatePDF(html.encode("utf-8"), dest=buffer, encoding="utf-8")
    if creation_result.err:
        raise RuntimeError(f"xhtml2pdf failed to render the match report ({creation_result.err})")
    return buffer.getvalue()
