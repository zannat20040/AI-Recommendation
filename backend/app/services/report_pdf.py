"""Full-depth student recommendation report PDF, rendered fresh at
download time (see app/api/routes/widget.py's GET /widget/reports/{token}
-- never cached, same "always fresh" convention as course_pdf.py's own
download route; the underlying stored MatchResult is immutable once
persisted, so caching the bytes would only save cheap CPU at the cost of
a new binary-storage lifecycle).

2026-10: drawn directly with reportlab (the library xhtml2pdf is built on,
already installed, no new binary dependency) instead of an HTML -> xhtml2pdf
pass. The report's design -- a full-bleed navy masthead, a tinted intro box,
rounded cards with a numbered circle and a pill badge, a dashed rule before
the closing "overall" line, a navy call-to-action panel and a "1 / 2" page
footer -- needs rounded corners, circles and dashed rules that xhtml2pdf's
box model cannot draw, so each of those is a small custom Flowable here.
Each card's reasoning renders as ONE flowing paragraph (the model writes it
one point per line; the lines are joined), followed by the dashed rule and
the italic overall-fit line, which the reasoning prompt always writes last.

The report's body text is LLM-generated prose that can contain curly
quotes, en-dashes, currency symbols or accented names; the built-in
Helvetica font only covers WinAnsi, so _sanitize_for_pdf transliterates or
strips those before anything is drawn (the same step the xhtml2pdf version
needed for its own, different glyph bug).

Deliberately renders from the DEEP fields only (justification, not
justification_shallow) -- a report is only ever generated after a
student has asked for the full depth (see report_delivery.py)."""

import io
import re
import unicodedata
from datetime import date
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    NextPageTemplate,
    PageTemplate,
    Paragraph,
    Spacer,
)

from app.services.matching import MatchResult

# Mirrors frontend/widget/src/RegistrationCta.tsx's own constant exactly --
# same destination, same "always shown after every real result" rule.
_REGISTRATION_URL = "https://shabujglobal.com/registration"

# Matches the widget's own real, current brand tokens (frontend/widget/src/
# tailwind.css's --color-widget-primary/-brand/-ink/-border/-success, the
# "Genesis Navy" palette docs/design-tokens.md documents).
_NAVY = HexColor("#17356E")
_NAVY_DEEP = HexColor("#0F2450")
_TEAL = HexColor("#0D9488")
_INK = HexColor("#101B33")
_INK_MUTED = HexColor("#5B667A")
_INK_SUBTLE = HexColor("#9AA3B2")
_BORDER = HexColor("#E4E7EF")
_DIVIDER = HexColor("#EEF0F5")
_INTRO_BG = HexColor("#EFF3FB")
_PILL_BG = HexColor("#FEF3D6")
_PILL_BORDER = HexColor("#F2D98D")
_PILL_TEXT = HexColor("#8A5A00")
_MASTHEAD_RULE = HexColor("#3B5688")
_MASTHEAD_TAGLINE = HexColor("#C7D2E8")
_MASTHEAD_DATE = HexColor("#A8B7D6")

_PAGE_W, _PAGE_H = A4
_MARGIN = 45.0
_CONTENT_W = _PAGE_W - 2 * _MARGIN
_MASTHEAD_H = 160.0
_FOOTER_BASELINE = 25.0
_FOOTER_TEXT = (
    "ShabujGlobal — your details stay private and are only shared with " "ShabujGlobal counsellors."
)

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
    for why this is an active step."""
    for char, replacement in _PUNCTUATION_REPLACEMENTS.items():
        text = text.replace(char, replacement)
    for char, replacement in _CURRENCY_REPLACEMENTS.items():
        text = text.replace(char, replacement)
    text = re.sub(r" {2,}", " ", text)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _markup(text: str) -> str:
    """Sanitized, XML-escaped text for a reportlab Paragraph."""
    return xml_escape(_sanitize_for_pdf(text))


def _style(name: str, **kw: object) -> ParagraphStyle:
    options: dict[str, object] = {"fontName": "Helvetica", "textColor": _INK, **kw}
    return ParagraphStyle(name, **options)


_STYLE_INTRO = _style("intro", fontSize=11, leading=15.5)
_STYLE_HEADING = _style(
    "heading",
    fontName="Helvetica-Bold",
    fontSize=13,
    leading=16,
    textColor=_NAVY,
    spaceBefore=14,
    spaceAfter=8,
)
_STYLE_BODY = _style("body", fontSize=10.3, leading=14.8)
_STYLE_OVERALL = _style(
    "overall", fontName="Helvetica-Oblique", fontSize=9.3, leading=13.5, textColor=_INK_MUTED
)
_STYLE_CTA = _style("cta", fontSize=9.6, leading=13.5, textColor=white)
_STYLE_SECTION_TEXT = _style("section_text", fontSize=10.3, leading=15, spaceAfter=6)


def _split_name(university_name: str) -> tuple[str, str | None]:
    """ "Ulster University (London and Birmingham Campuses)" -> the name and the
    campus note, shown on two lines the way the report's design does."""
    match = re.match(r"^(.*?)\s*\((.+)\)\s*$", university_name)
    if match and match.group(1):
        return match.group(1), match.group(2)
    return university_name, None


def _source_label(source: str) -> str:
    """Mirrors the widget's own CandidateCard.tsx::SourceLabel exactly --
    same three real labels, same source of truth (candidate.source, not
    alumni_id alone -- see that component's own docstring)."""
    if source == "alumni":
        return "Based on a similar real student's outcome"
    if source == "approved_corpus":
        return "Based on a similar counsellor-approved recommendation"
    return "Based on matching your profile against university data"


def _reasoning_parts(justification: str) -> tuple[str, str | None]:
    """The model writes a justification as one point per line with the
    overall-fit line always last (matching_ranking.py's prompt). Returns the
    points joined into one paragraph, and the overall line separately. A
    single line is the overall line only when it is one ("Overall, ...")."""
    lines = [line.strip() for line in justification.split("\n") if line.strip()]
    if not lines:
        return "Details unavailable for this match right now.", None
    if len(lines) == 1:
        return (lines[0], None) if not lines[0].lower().startswith("overall") else ("", lines[0])
    return " ".join(lines[:-1]), lines[-1]


class _IntroBox(Flowable):
    """The tinted opening box: pale fill, a navy bar down the left edge."""

    _BAR = 3.0
    _PAD_X = 14.0
    _PAD_Y = 10.0

    def __init__(self, text: str) -> None:
        super().__init__()
        self._paragraph = Paragraph(_markup(text), _STYLE_INTRO)

    def wrap(self, avail_w: float, avail_h: float) -> tuple[float, float]:
        self.width = avail_w
        inner_w = avail_w - self._BAR - self._PAD_X * 2
        _w, text_h = self._paragraph.wrap(inner_w, avail_h)
        self.height = text_h + self._PAD_Y * 2
        return self.width, self.height

    def draw(self) -> None:
        canv = self.canv
        canv.setFillColor(_INTRO_BG)
        canv.roundRect(0, 0, self.width, self.height, 4, stroke=0, fill=1)
        canv.setFillColor(_NAVY)
        canv.rect(0, 0, self._BAR, self.height, stroke=0, fill=1)
        self._paragraph.drawOn(canv, self._BAR + self._PAD_X, self._PAD_Y)


class _CandidateCard(Flowable):
    """One recommended university: rounded border, numbered circle, name (+ a
    campus note), an optional pill badge, the source label, the reasoning as
    a paragraph, a dashed rule and the italic overall-fit line."""

    _INDENT = 40.6  # name / label / reasoning column, from the card's left edge
    _PAD_R = 11.6
    _RADIUS = 9.0
    _CIRCLE_R = 9.7

    def __init__(self, candidate) -> None:
        super().__init__()
        self._rank = candidate.rank
        self._name, self._subtitle = _split_name(_sanitize_for_pdf(candidate.university_name))
        self._source = _sanitize_for_pdf(_source_label(candidate.source)).upper()
        self._other_option = not candidate.meets_threshold
        self._apply_url = candidate.apply_url
        body, overall = _reasoning_parts(candidate.justification or "")
        self._body = Paragraph(_markup(body), _STYLE_BODY) if body else None
        self._overall = Paragraph(_markup(overall), _STYLE_OVERALL) if overall else None

    def wrap(self, avail_w: float, avail_h: float) -> tuple[float, float]:
        self.width = avail_w
        text_w = avail_w - self._INDENT - self._PAD_R
        self._header_h = 48.0 if self._subtitle else 37.0
        height = self._header_h + 10.0 + 15.0  # header, gap, source label row
        self._body_h = self._body.wrap(text_w, avail_h)[1] if self._body else 0.0
        height += self._body_h
        self._overall_h = self._overall.wrap(text_w, avail_h)[1] if self._overall else 0.0
        if self._overall:
            height += 8.0 + 8.0 + self._overall_h  # gap, dashed rule, gap, line
        if self._apply_url:
            height += 8.0 + 11.0
        self.height = height + 13.0
        return self.width, self.height

    def draw(self) -> None:
        canv = self.canv
        top = self.height
        canv.setLineWidth(0.65)
        canv.setStrokeColor(_BORDER)
        canv.setFillColor(white)
        canv.roundRect(0, 0, self.width, self.height, self._RADIUS, stroke=1, fill=1)

        # header: numbered circle, name, optional campus note, optional pill
        row_y = top - 20.0
        circle_cx = 22.0
        canv.setFillColor(_NAVY)
        canv.circle(circle_cx, row_y, self._CIRCLE_R, stroke=0, fill=1)
        canv.setFillColor(white)
        canv.setFont("Helvetica-Bold", 9.5)
        canv.drawCentredString(circle_cx, row_y - 3.3, str(self._rank))
        canv.setFillColor(_NAVY_DEEP)
        canv.setFont("Helvetica-Bold", 11)
        canv.drawString(self._INDENT, row_y - 3.0, self._name)
        if self._subtitle:
            canv.setFillColor(_INK_MUTED)
            canv.setFont("Helvetica", 8.4)
            canv.drawString(self._INDENT, row_y - 17.5, self._subtitle)
        if self._other_option:
            self._draw_pill(canv, self.width - self._PAD_R, row_y)

        canv.setStrokeColor(_DIVIDER)
        canv.setLineWidth(0.65)
        canv.line(0, top - self._header_h, self.width, top - self._header_h)

        # body: source label, reasoning paragraph, dashed rule, overall line
        y = top - self._header_h - 10.0
        canv.saveState()  # character spacing is graphics state: keep it off the body text
        label = canv.beginText()
        label.setTextOrigin(self._INDENT, y - 7.0)
        label.setFont("Helvetica-Bold", 7.4)
        label.setFillColor(_INK_SUBTLE)
        label.setCharSpace(0.4)
        label.textOut(self._source)
        canv.drawText(label)
        canv.restoreState()
        y -= 15.0
        if self._body:
            y -= self._body_h
            self._body.drawOn(canv, self._INDENT, y)
        if self._overall:
            y -= 8.0
            canv.setStrokeColor(_BORDER)
            canv.setLineWidth(0.6)
            canv.setDash(2.5, 2)
            canv.line(self._INDENT, y, self.width - self._PAD_R, y)
            canv.setDash()
            y -= 8.0 + self._overall_h
            self._overall.drawOn(canv, self._INDENT, y)
        if self._apply_url:
            y -= 8.0 + 11.0
            canv.setFillColor(_TEAL)
            canv.setFont("Helvetica-Bold", 9.5)
            canv.drawString(self._INDENT, y + 2.0, "Apply: " + _sanitize_for_pdf(self._apply_url))
            canv.linkURL(
                self._apply_url,
                (self._INDENT, y, self.width - self._PAD_R, y + 11.0),
                relative=1,
                thickness=0,
            )

    def _draw_pill(self, canv, right_x: float, center_y: float) -> None:
        text = "OTHER OPTION TO CONSIDER"
        font, size, spacing = "Helvetica-Bold", 7.4, 0.3
        text_w = stringWidth(text, font, size) + spacing * len(text)
        pill_w, pill_h = text_w + 18.0, 16.7
        x = right_x - pill_w
        y = center_y - pill_h / 2
        canv.setFillColor(_PILL_BG)
        canv.setStrokeColor(_PILL_BORDER)
        canv.setLineWidth(0.6)
        canv.roundRect(x, y, pill_w, pill_h, pill_h / 2, stroke=1, fill=1)
        canv.saveState()
        label = canv.beginText()
        label.setTextOrigin(x + 9.0, y + 5.6)
        label.setFont(font, size)
        label.setFillColor(_PILL_TEXT)
        label.setCharSpace(spacing)
        label.textOut(text)
        canv.drawText(label)
        canv.restoreState()


class _CtaPanel(Flowable):
    """The navy call-to-action panel, mirroring frontend/widget/src/
    RegistrationCta.tsx: same wording, same destination, always shown after
    every real result (match or no_match)."""

    _PAD = 13.5
    _BUTTON_W = 146.0
    _BUTTON_H = 26.0
    _TEXT = (
        "Not sure how to move forward, or want more detailed guidance on your options? "
        "Get in touch with one of our counsellors directly."
    )

    def __init__(self) -> None:
        super().__init__()
        self._paragraph = Paragraph(_markup(self._TEXT), _STYLE_CTA)

    def wrap(self, avail_w: float, avail_h: float) -> tuple[float, float]:
        self.width = avail_w
        text_w = avail_w - self._PAD * 2 - self._BUTTON_W - 14.0
        _w, text_h = self._paragraph.wrap(text_w, avail_h)
        self.height = max(text_h, self._BUTTON_H) + 28.0
        return self.width, self.height

    def draw(self) -> None:
        canv = self.canv
        canv.setFillColor(_NAVY)
        canv.roundRect(0, 0, self.width, self.height, 8, stroke=0, fill=1)
        text_h = self._paragraph.height
        self._paragraph.drawOn(canv, self._PAD, (self.height - text_h) / 2)

        bx = self.width - self._PAD - self._BUTTON_W
        by = (self.height - self._BUTTON_H) / 2
        canv.setFillColor(white)
        canv.roundRect(bx, by, self._BUTTON_W, self._BUTTON_H, 5, stroke=0, fill=1)
        label = "Connect with a counsellor"
        canv.setFillColor(_NAVY_DEEP)
        canv.setFont("Helvetica-Bold", 9)
        label_w = stringWidth(label, "Helvetica-Bold", 9)
        arrow_w = 11.0
        start_x = bx + (self._BUTTON_W - (label_w + 5.0 + arrow_w)) / 2
        mid_y = by + self._BUTTON_H / 2
        canv.drawString(start_x, mid_y - 3.1, label)
        # arrow drawn as lines: Helvetica (WinAnsi) has no right-arrow glyph
        ax = start_x + label_w + 5.0
        canv.setStrokeColor(_NAVY_DEEP)
        canv.setLineWidth(1.1)
        canv.line(ax, mid_y, ax + arrow_w, mid_y)
        canv.line(ax + arrow_w - 3.2, mid_y + 3.0, ax + arrow_w, mid_y)
        canv.line(ax + arrow_w - 3.2, mid_y - 3.0, ax + arrow_w, mid_y)
        canv.linkURL(
            _REGISTRATION_URL,
            (bx, by, bx + self._BUTTON_W, by + self._BUTTON_H),
            relative=1,
            thickness=0,
        )


class _NumberedCanvas(rl_canvas.Canvas):
    """Draws the footer (privacy line + "page / pages") on every page once the
    total page count is known."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self) -> None:  # noqa: N802 -- reportlab's own method name
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total)
            super().showPage()
        super().save()

    def _draw_footer(self, total: int) -> None:
        self.setFillColor(_INK_SUBTLE)
        self.setFont("Helvetica", 7.4)
        self.drawString(_MARGIN, _FOOTER_BASELINE, _FOOTER_TEXT)
        self.drawRightString(_PAGE_W - _MARGIN, _FOOTER_BASELINE, f"{self._pageNumber} / {total}")


def _draw_masthead(canv: rl_canvas.Canvas, doc: BaseDocTemplate) -> None:
    """First page only: the full-bleed navy block with brand, tagline, site,
    rule, report title and date."""
    canv.saveState()
    canv.setFillColor(_NAVY)
    canv.rect(0, _PAGE_H - _MASTHEAD_H, _PAGE_W, _MASTHEAD_H, stroke=0, fill=1)

    canv.setFillColor(white)
    canv.setFont("Helvetica-Bold", 11.5)
    canv.drawString(_MARGIN, _PAGE_H - 42, "SGE AI COUNSELLOR")
    canv.setFillColor(_MASTHEAD_TAGLINE)
    canv.setFont("Helvetica", 8.4)
    canv.drawString(
        _MARGIN, _PAGE_H - 55, "Your AI-powered guide to finding the right university abroad"
    )
    canv.drawRightString(_PAGE_W - _MARGIN, _PAGE_H - 42, "www.shabujglobal.com")

    canv.setStrokeColor(_MASTHEAD_RULE)
    canv.setLineWidth(0.6)
    canv.line(_MARGIN, _PAGE_H - 73, _PAGE_W - _MARGIN, _PAGE_H - 73)

    canv.setFillColor(white)
    canv.setFont("Helvetica-Bold", 21)
    canv.drawString(_MARGIN, _PAGE_H - 110, "Your University Recommendation Report")
    canv.setFillColor(_MASTHEAD_DATE)
    canv.setFont("Helvetica", 8.4)
    canv.drawString(_MARGIN, _PAGE_H - 129, f"Generated {doc.report_date}")
    canv.restoreState()


def _section(title: str, text: str) -> list[Flowable]:
    return [
        Paragraph(_markup(title), _STYLE_HEADING),
        Paragraph(_markup(text), _STYLE_SECTION_TEXT),
    ]


def _build_story(result: MatchResult) -> list[Flowable]:
    story: list[Flowable] = [NextPageTemplate("later")]
    if result.opening_message:
        story.append(_IntroBox(result.opening_message))
    if result.ranked_candidates:
        story.append(Paragraph("Your Recommended Universities", _STYLE_HEADING))
        for candidate in result.ranked_candidates:
            story.append(_CandidateCard(candidate))
            story.append(Spacer(1, 9))
    elif result.message:
        story.extend(_section("Your Recommendations", result.message))
    if result.improvement_advice:
        story.extend(_section("Worth Knowing About", result.improvement_advice))
    if result.closing_advice:
        story.extend(_section("What To Do Next", result.closing_advice))
    story.append(Spacer(1, 8))
    story.append(_CtaPanel())
    return story


def render_match_report_pdf(result: MatchResult) -> bytes:
    buffer = io.BytesIO()
    doc = BaseDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=_MARGIN,
        rightMargin=_MARGIN,
        topMargin=_MARGIN,
        bottomMargin=52,
        title="Your University Recommendation Report",
        author="SGE AI Counsellor",
    )
    doc.report_date = date.today().strftime("%d %B %Y")
    first_frame = Frame(
        _MARGIN,
        52,
        _CONTENT_W,
        _PAGE_H - _MASTHEAD_H - 13 - 52,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="first",
    )
    later_frame = Frame(
        _MARGIN,
        52,
        _CONTENT_W,
        _PAGE_H - _MARGIN - 52,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="later",
    )
    doc.addPageTemplates(
        [
            PageTemplate(id="first", frames=[first_frame], onPage=_draw_masthead),
            PageTemplate(id="later", frames=[later_frame]),
        ]
    )
    doc.build(_build_story(result), canvasmaker=_NumberedCanvas)
    return buffer.getvalue()
