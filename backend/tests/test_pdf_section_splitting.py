"""extract_pdf_text() -- text extraction only (chunking is deferred to scrape
time, see app.services.pdf_sources's own module docstring)."""

import pypdf
import pytest

from app.services.pdf_section_splitting import PdfExtractionError, extract_pdf_text


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _FakeReader:
    def __init__(self, pages: list[str]) -> None:
        self.pages = [_FakePage(text) for text in pages]


def test_extract_pdf_text_strips_embedded_nul_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real incident (2026-08-15): pypdf's font/CMap decoding of certain
    non-Latin-script conjuncts (seen in a real Bengali-content PDF) emitted a
    stray NUL byte mid-word. Postgres TEXT columns reject any embedded NUL
    outright (asyncpg CharacterNotInRepertoireError), which surfaced as an
    opaque 500 on upload. Fixed by stripping NUL bytes right after
    extraction, once, for every caller."""
    monkeypatch.setattr(
        pypdf, "PdfReader", lambda _buf: _FakeReader(["shikkhar\x00thir profile"])
    )

    result = extract_pdf_text(b"%PDF-fake")

    assert "\x00" not in result
    assert result == "shikkharthir profile"


def test_extract_pdf_text_real_pypdf_wiring_still_works() -> None:
    """No mocking this time -- confirms the sanitization line didn't break
    the real pypdf call path for ordinary extracted text."""
    from tests.test_pdf_sources_smoke import _minimal_pdf

    data = _minimal_pdf(["Tuition is 15,000 GBP per year."])

    result = extract_pdf_text(data)

    assert "15,000 GBP" in result
    assert "\x00" not in result


def test_extract_pdf_text_wraps_real_parse_errors() -> None:
    with pytest.raises(PdfExtractionError):
        extract_pdf_text(b"not a real pdf at all")
