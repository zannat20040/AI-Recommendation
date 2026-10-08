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
from datetime import date
from html import escape

from xhtml2pdf import pisa

from app.services.matching import MatchResult

# Mirrors frontend/widget/src/RegistrationCta.tsx's own constant exactly --
# same destination, same "always shown after every real result" rule.
_REGISTRATION_URL = "https://shabujglobal.com/registration"

# Matches the widget's own real, current brand tokens (frontend/widget/src/
# tailwind.css's --color-widget-primary/-brand/-ink/-border/-success, the
# "Genesis Navy" palette docs/design-tokens.md documents -- NOT the older
# "Indigo Nightshift" values email_render.py's own constants are still
# named after; that file is stale, not a style to match here).
_FONT_STACK = "Helvetica, Arial, sans-serif"
_NAVY = "#17356E"
_NAVY_DEEP = "#0F2450"
_TEAL = "#0D9488"
_INK = "#101B33"
_INK_MUTED = "#6B7688"
_INK_SUBTLE = "#9AA3B2"
_BORDER = "#E4E7EF"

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
          <div class="section-title">{escape(title)}</div>
          <div class="section-body">{_paragraphs(text)}</div>
        </div>"""


def _source_label(source: str) -> str:
    """Mirrors the widget's own CandidateCard.tsx::SourceLabel exactly --
    same three real labels, same source of truth (candidate.source, not
    alumni_id alone -- see that component's own docstring)."""
    if source == "alumni":
        return "Based on a similar real student's outcome"
    if source == "approved_corpus":
        return "Based on a similar counsellor-approved recommendation"
    return "Based on matching your profile against university data"


def _candidate_card(candidate, rank_display: int) -> str:
    name = escape(_sanitize_for_pdf(candidate.university_name))
    other_option_row = (
        "" if candidate.meets_threshold else '<p class="other-option">OTHER OPTION TO CONSIDER</p>'
    )
    source_row = f'<p class="source-label">{escape(_source_label(candidate.source).upper())}</p>'
    apply_row = (
        f'<p class="apply-row">Apply: '
        f'<a href="{escape(candidate.apply_url)}">{escape(candidate.apply_url)}</a></p>'
        if candidate.apply_url
        else ""
    )
    # No div-within-div box here on purpose -- an earlier version wrapped
    # this whole card in a bordered/background <div>, and xhtml2pdf (a
    # real, confirmed quirk, not a CSS mistake -- its reportlab-based box
    # model doesn't cleanly contain a parent's border/background to just
    # the parent when block children sit inside it) leaked that border
    # onto EVERY child <p>, rendering each sentence in its own boxed line
    # instead of one bordered card. A single-row, single-cell <table> is
    # xhtml2pdf's own well-supported, well-contained way to get a bordered
    # block (same technique course_pdf.py never needed, since it has no
    # bordered boxes at all) -- the border lives on the <table>/<td>, and
    # nothing inside a table cell leaks it back out to the cell's own
    # children here.
    return f"""
        <table class="candidate" cellpadding="0" cellspacing="0">
          <tr><td class="candidate-cell">
            {other_option_row}
            <p class="uni-name">{rank_display}. {name}</p>
            {source_row}
            {_paragraphs(candidate.justification)}
            {apply_row}
          </td></tr>
        </table>"""


def _registration_cta() -> str:
    """Mirrors frontend/widget/src/RegistrationCta.tsx exactly -- same
    wording, same link, always rendered after every real result (match or
    no_match), never conditional on anything in the result."""
    return f"""
        <p class="cta">
          Not sure how to move forward, or want more detailed guidance on your options? Get in
          touch with one of our counsellors directly &mdash;
          <a href="{escape(_REGISTRATION_URL)}" class="cta-link">CLICK HERE TO CONNECT</a>.
        </p>"""


def build_report_html(result: MatchResult) -> str:
    sections: list[str] = []
    if not result.ranked_candidates and result.message:
        sections.append(_section("Your Recommendations", result.message))
    intro_html = _section("", result.opening_message) if result.opening_message else ""

    candidates_html = "".join(
        _candidate_card(candidate, candidate.rank) for candidate in result.ranked_candidates
    )
    universities_section = (
        f"""
        <div class="section">
          <div class="section-title">Your Recommended Universities</div>
          {candidates_html}
        </div>"""
        if result.ranked_candidates
        else ""
    )

    sections.append(intro_html)
    sections.append(universities_section)
    sections.append(_section("Worth Knowing About", result.improvement_advice))
    sections.append(_section("What To Do Next", result.closing_advice))
    sections.append(_registration_cta())
    section_html = "".join(sections)

    today = date.today().strftime("%d %B %Y")

    return f"""\
<!doctype html>
<html>
  <head>
    <style>
      @page {{ size: A4; margin: 0.7in; }}
      body {{
        font-family: {_FONT_STACK}; font-size: 10.5pt; font-weight: normal;
        color: {_INK}; background-color: #ffffff;
      }}
      .masthead {{ width: 100%; margin: 0 0 22px 0; }}
      .masthead-cell {{ background-color: {_NAVY}; color: #ffffff; padding: 18px 22px 16px 22px; }}
      .brand {{ margin: 0; font-size: 19pt; font-weight: bold; letter-spacing: -0.2pt; }}
      .tagline {{ margin: 6pt 0 0 0; font-size: 9pt; color: #C7D2E8; }}
      .contact {{ margin: 8pt 0 0 0; font-size: 8pt; color: #9FB0D1; }}
      .title-block {{ margin: 0 0 20px 0; }}
      .title-block .title {{ font-size: 18pt; font-weight: bold; color: {_NAVY_DEEP}; }}
      .title-block .date {{ font-size: 9pt; color: {_INK_SUBTLE}; margin-top: 2px; }}
      .section {{ margin: 0 0 18px 0; }}
      .section-title {{
        font-size: 12.5pt; font-weight: bold; color: {_NAVY};
        border-bottom: 1pt solid {_BORDER}; padding-bottom: 5px; margin: 0 0 10px 0;
      }}
      .section-body p {{ margin: 0 0 6px 0; line-height: 1.5; text-align: left; color: {_INK}; }}
      .candidate {{
        width: 100%; border: 0.5pt solid {_BORDER}; margin: 0 0 12px 0;
      }}
      .candidate-cell {{ padding: 12px 14px; }}
      .other-option {{
        margin: 0 0 4px 0; font-size: 8pt; font-weight: bold; letter-spacing: 0.3pt;
        color: {_INK_SUBTLE};
      }}
      .uni-name {{ margin: 0; font-size: 12pt; font-weight: bold; color: {_NAVY_DEEP}; }}
      .source-label {{
        margin: 2px 0 8px 0; font-size: 7.5pt; font-weight: bold; letter-spacing: 0.3pt;
        color: {_INK_SUBTLE};
      }}
      .candidate-cell p {{ margin: 0 0 5px 0; line-height: 1.45; color: {_INK}; font-size: 10pt; }}
      .apply-row {{ margin-top: 6px; font-size: 9.5pt; color: {_TEAL}; font-weight: bold; }}
      .apply-row a {{ color: {_TEAL}; }}
      .cta {{ margin: 4px 0 18px 0; line-height: 1.5; color: {_INK_MUTED}; font-size: 10pt; }}
      .cta-link {{ color: {_TEAL}; font-weight: bold; }}
      .footer {{
        margin-top: 24px; padding-top: 10px; border-top: 1pt solid {_BORDER};
        font-size: 8pt; color: {_INK_SUBTLE}; text-align: center;
      }}
    </style>
  </head>
  <body>
    <table class="masthead" cellpadding="0" cellspacing="0">
      <tr><td class="masthead-cell">
        <p class="brand">SGE AI COUNSELLOR</p>
        <p class="tagline">Your AI-powered guide to finding the right university abroad</p>
        <p class="contact">www.shabujglobal.com</p>
      </td></tr>
    </table>
    <div class="title-block">
      <div class="title">Your University Recommendation Report</div>
      <div class="date">Generated {today}</div>
    </div>
    {section_html}
    <div class="footer">
      ShabujGlobal &mdash; your details stay private and are only shared with
      ShabujGlobal counsellors.
    </div>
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
