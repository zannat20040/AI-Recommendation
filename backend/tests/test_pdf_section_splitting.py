"""extract_pdf_text() -- text extraction only (chunking is deferred to scrape
time, see app.services.pdf_sources's own module docstring)."""

import io

import pypdf
import pytest

from app.services.pdf_section_splitting import (
    PdfExtractionError,
    PdfPasswordRequiredError,
    extract_pdf_text,
)
from tests.test_pdf_sources_smoke import _minimal_pdf


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _FakeReader:
    def __init__(self, pages: list[str]) -> None:
        self.pages = [_FakePage(text) for text in pages]
        self.is_encrypted = False


def test_extract_pdf_text_strips_embedded_nul_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real incident (2026-08-15): pypdf's font/CMap decoding of certain
    non-Latin-script conjuncts (seen in a real Bengali-content PDF) emitted a
    stray NUL byte mid-word. Postgres TEXT columns reject any embedded NUL
    outright (asyncpg CharacterNotInRepertoireError), which surfaced as an
    opaque 500 on upload. Fixed by stripping NUL bytes right after
    extraction, once, for every caller."""
    monkeypatch.setattr(pypdf, "PdfReader", lambda _buf: _FakeReader(["shikkhar\x00thir profile"]))

    result = extract_pdf_text(b"%PDF-fake")

    assert "\x00" not in result
    assert result == "shikkharthir profile"


def test_extract_pdf_text_real_pypdf_wiring_still_works() -> None:
    """No mocking this time -- confirms the sanitization line didn't break
    the real pypdf call path for ordinary extracted text."""
    data = _minimal_pdf(["Tuition is 15,000 GBP per year."])

    result = extract_pdf_text(data)

    assert "15,000 GBP" in result
    assert "\x00" not in result


def test_extract_pdf_text_wraps_real_parse_errors() -> None:
    with pytest.raises(PdfExtractionError):
        extract_pdf_text(b"not a real pdf at all")


def _encrypted_pdf(lines: list[str], password: str) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(_minimal_pdf(lines))).pages:
        writer.add_page(page)
    writer.encrypt(user_password=password, owner_password=password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_extract_pdf_text_with_the_right_password_decrypts_a_real_encrypted_pdf() -> None:
    """Real incident (2026-10): an admin started AES-encrypting/password-
    protecting documents before upload for transfer safety -- without a
    password, extraction fails outright on every such file (see
    PdfPasswordRequiredError)."""
    data = _encrypted_pdf(["Tuition is 15,000 GBP per year."], password="hunter2")

    result = extract_pdf_text(data, "tuition.pdf", password="hunter2")

    assert "15,000 GBP" in result


def test_extract_pdf_text_with_no_password_given_raises_a_clear_error() -> None:
    data = _encrypted_pdf(["Tuition is 15,000 GBP per year."], password="hunter2")

    with pytest.raises(PdfPasswordRequiredError, match="password-protected"):
        extract_pdf_text(data, "tuition.pdf")


def test_extract_pdf_text_with_the_wrong_password_raises_a_clear_error() -> None:
    data = _encrypted_pdf(["Tuition is 15,000 GBP per year."], password="hunter2")

    with pytest.raises(PdfPasswordRequiredError, match="does not open"):
        extract_pdf_text(data, "tuition.pdf", password="wrong-password")


def test_extract_pdf_text_unencrypted_pdf_is_unaffected_by_a_password_being_given() -> None:
    data = _minimal_pdf(["No protection here."])

    result = extract_pdf_text(data, "plain.pdf", password="irrelevant-here")

    assert "No protection here." in result
