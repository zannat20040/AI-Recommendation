"""app/services/report_pdf.py -- the full-depth match report PDF.
_sanitize_for_pdf is tested directly (the built-in Helvetica font only covers
WinAnsi, so LLM-prose punctuation/currency/accents are transliterated or
stripped before anything is drawn); render_match_report_pdf is tested end to
end by rendering a real PDF and reading its text back with pypdf."""

from __future__ import annotations

import io

from pypdf import PdfReader

from app.services.matching import MatchResult, RankedCandidate
from app.services.report_pdf import (
    _reasoning_parts,
    _sanitize_for_pdf,
    _split_name,
    render_match_report_pdf,
)


def _pdf_text(result: MatchResult) -> str:
    """Every page's text, whitespace-normalised so a wrapped paragraph reads as
    one line of words."""
    reader = PdfReader(io.BytesIO(render_match_report_pdf(result)))
    return " ".join(" ".join(page.extract_text().split()) for page in reader.pages)


def _candidate(rank: int = 1, **overrides: object) -> RankedCandidate:
    fields: dict[str, object] = {
        "master_university_id": f"uni-{rank}",
        "university_name": f"Uni {rank}",
        "rank": rank,
        "justification": "Fits well.",
        "justification_shallow": "Fits.",
    }
    return RankedCandidate(**(fields | overrides))  # type: ignore[arg-type]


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
            _candidate(
                university_name="Université Example",
                justification="The tuition is £18,200 a year.\nThis is a “strong” match for you.",
                apply_url="https://uni-a.example.com/apply",
            )
        ],
        closing_advice="Good luck – you've got this!",
    )


def test_render_match_report_pdf_does_not_raise_on_non_ascii_content() -> None:
    pdf_bytes = render_match_report_pdf(_result_with_non_ascii_text())
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 100


def test_report_text_is_sanitized_not_raw_non_ascii() -> None:
    text = _pdf_text(_result_with_non_ascii_text())
    assert "£" not in text
    assert "GBP 18,200" in text
    assert "Jose" in text


def test_report_includes_every_ranked_candidate() -> None:
    result = MatchResult(
        path="university_fallback",
        ranked_candidates=[
            _candidate(1, justification="Fits well."),
            _candidate(2, justification="Also real."),
        ],
    )
    text = _pdf_text(result)
    assert "Uni 1" in text and "Fits well." in text
    assert "Uni 2" in text and "Also real." in text


def test_report_uses_the_no_match_message_when_there_are_no_candidates() -> None:
    result = MatchResult(path="no_match", message="No real matches were found this time.")
    assert "No real matches were found this time." in _pdf_text(result)


def test_reasoning_points_render_as_one_paragraph_with_the_overall_line_last() -> None:
    result = MatchResult(
        path="university_fallback",
        ranked_candidates=[
            _candidate(
                justification=(
                    "The course is an MSc.\n"
                    "Entry requires a 2:2.\n"
                    "Tuition is GBP 18,310.\n"
                    "Overall, this one is a stretch."
                )
            )
        ],
    )
    text = _pdf_text(result)
    # the three points read straight on from one another, not as separate bullets
    assert "The course is an MSc. Entry requires a 2:2. Tuition is GBP 18,310." in text
    assert text.index("Tuition is GBP 18,310.") < text.index("Overall, this one is a stretch.")


def test_reasoning_parts_split_points_from_the_overall_line() -> None:
    assert _reasoning_parts("A.\nB.\nOverall, C.") == ("A. B.", "Overall, C.")
    assert _reasoning_parts("Overall, only this.") == ("", "Overall, only this.")
    assert _reasoning_parts("A single point.") == ("A single point.", None)
    body, overall = _reasoning_parts("")
    assert "unavailable" in body and overall is None  # AI failure: nothing is blank


def test_campus_note_is_split_from_the_university_name() -> None:
    assert _split_name("Ulster University (London and Birmingham Campuses)") == (
        "Ulster University",
        "London and Birmingham Campuses",
    )
    assert _split_name("Oxford Brookes University") == ("Oxford Brookes University", None)


def test_pill_badge_only_on_a_candidate_that_is_not_a_confirmed_match() -> None:
    result = MatchResult(
        path="alumni_precedent",
        ranked_candidates=[
            _candidate(1, meets_threshold=True),
            _candidate(2, meets_threshold=False),
        ],
    )
    assert _pdf_text(result).count("OTHER OPTION TO CONSIDER") == 1


def test_report_has_the_masthead_cta_and_page_footer() -> None:
    text = _pdf_text(MatchResult(path="university_fallback", ranked_candidates=[_candidate()]))
    assert "SGE AI COUNSELLOR" in text
    assert "Your University Recommendation Report" in text
    assert "Connect with a counsellor" in text
    assert "1 / 1" in text
    assert "details stay private" in text


def test_apply_url_is_shown_and_linked() -> None:
    result = MatchResult(
        path="university_fallback",
        ranked_candidates=[_candidate(apply_url="https://uni.example.com/apply")],
    )
    pdf = render_match_report_pdf(result)
    assert "https://uni.example.com/apply" in _pdf_text(result)
    reader = PdfReader(io.BytesIO(pdf))
    links = [
        annot.get_object().get("/A", {}).get("/URI")
        for page in reader.pages
        for annot in (page.get("/Annots") or [])
    ]
    assert "https://uni.example.com/apply" in links
    assert "https://shabujglobal.com/registration" in links  # the counsellor button


def test_a_long_report_flows_onto_a_second_page() -> None:
    long_text = "A long reasoning sentence about this course and its entry rules. " * 12
    result = MatchResult(
        path="university_fallback",
        ranked_candidates=[_candidate(i, justification=long_text) for i in range(1, 9)],
    )
    reader = PdfReader(io.BytesIO(render_match_report_pdf(result)))
    pages = len(reader.pages)
    assert pages >= 2
    assert f"{pages} / {pages}" in " ".join(
        " ".join(p.extract_text().split()) for p in reader.pages
    )
