"""app/services/report_pdf.py -- the full-depth match report PDF.
_sanitize_for_pdf is tested directly (the real, documented xhtml2pdf
0.2.17 non-ASCII glyph-mismatch bug this exists to work around, see that
module's own docstring); render_match_report_pdf is tested end to end
with deliberately non-ASCII LLM-prose-shaped text, proving the real
render doesn't raise and the sanitize step actually ran before the HTML
ever reached pisa.CreatePDF."""

from __future__ import annotations

from app.services.matching import MatchResult, RankedCandidate
from app.services.report_pdf import (
    _sanitize_for_pdf,
    build_report_html,
    render_match_report_pdf,
)


def test_sanitize_replaces_curly_quotes_and_dashes() -> None:
    text = "‘Hello’ – a “test” — really…"
    sanitized = _sanitize_for_pdf(text)
    assert sanitized == "'Hello' - a \"test\" - really..."
    assert sanitized.isascii()


def test_sanitize_replaces_currency_symbols() -> None:
    assert _sanitize_for_pdf("£18,200 a year") == "GBP 18,200 a year"


def test_sanitize_strips_remaining_non_ascii_via_transliteration() -> None:
    sanitized = _sanitize_for_pdf("José Muñoz studied here")
    assert sanitized.isascii()
    assert "Jose" in sanitized


def _result_with_non_ascii_text() -> MatchResult:
    return MatchResult(
        path="university_fallback",
        opening_message="Hi José — here's what we found for you…",
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Université Example",
                rank=1,
                justification=(
                    "The tuition is £18,200 a year.\n" "This is a “strong” match for you."
                ),
                justification_shallow="A strong match.",
                apply_url="https://uni-a.example.com/apply",
            )
        ],
        closing_advice="Good luck – you've got this!",
        improvement_advice=None,
    )


def test_build_report_html_contains_sanitized_text_not_raw_non_ascii() -> None:
    html = build_report_html(_result_with_non_ascii_text())
    assert "’" not in html
    assert "—" not in html
    assert "£" not in html
    assert "GBP 18,200" in html
    assert "Jose" in html


def test_render_match_report_pdf_does_not_raise_on_non_ascii_content() -> None:
    pdf_bytes = render_match_report_pdf(_result_with_non_ascii_text())
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 100


def test_build_report_html_includes_every_ranked_candidate() -> None:
    result = MatchResult(
        path="university_fallback",
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Uni A",
                rank=1,
                justification="Fits well.",
                justification_shallow="Fits.",
            ),
            RankedCandidate(
                master_university_id="uni-b",
                university_name="Uni B",
                rank=2,
                justification="Also real.",
                justification_shallow="Real.",
            ),
        ],
    )
    html = build_report_html(result)
    assert "Uni A" in html
    assert "Fits well." in html
    assert "Uni B" in html
    assert "Also real." in html


def test_build_report_html_uses_the_no_match_message_when_there_are_no_candidates() -> None:
    result = MatchResult(path="no_match", message="No real matches were found this time.")
    html = build_report_html(result)
    assert "No real matches were found this time." in html
