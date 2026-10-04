"""extract_docx_text()'s password-protection handling (2026-10, real
incident: an admin started AES-encrypting/password-protecting documents
before upload for transfer safety).

A real encrypted DOCX fixture isn't practical to build in this test suite
-- Office's encryption (MS-OFFCRYPTO, an OLE/CFB container) has no
pure-Python *writer* available here (msoffcrypto-tool itself is decrypt-only
by design), and no Office/LibreOffice binary is available in this
environment to shell out to. The encrypted-file paths below mock
msoffcrypto.OfficeFile at the module boundary instead -- this still
exercises the real decision logic in extract_docx_text() (is_encrypted()
check, load_key/decrypt call, wrong-password handling), just not pypdf's
real binary parser the way the PDF-password tests do."""

import io
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.document_text import (
    DocxPasswordRequiredError,
    extract_docx_text,
)


def _real_unencrypted_docx(paragraphs: list[str]) -> bytes:
    from docx import Document

    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_extract_docx_text_real_unencrypted_docx_still_works() -> None:
    """No mocking -- a real python-docx-built file, confirming the new
    is_encrypted() check added ahead of it doesn't break the ordinary
    unprotected case."""
    data = _real_unencrypted_docx(["A Computer Science graduate, CGPA 3.8."])

    result = extract_docx_text(data, "cv.docx")

    assert "A Computer Science graduate, CGPA 3.8." in result


def test_extract_docx_text_real_unencrypted_docx_unaffected_by_a_password_being_given() -> None:
    data = _real_unencrypted_docx(["No protection here."])

    result = extract_docx_text(data, "cv.docx", password="irrelevant-here")

    assert "No protection here." in result


def _mock_encrypted_office_file(
    monkeypatch: pytest.MonkeyPatch, correct_password: str
) -> MagicMock:
    mock_file = MagicMock()
    mock_file.is_encrypted.return_value = True

    def load_key(password: str, **kwargs: Any) -> None:
        if password != correct_password:
            raise Exception("incorrect password")  # msoffcrypto's own real exception shape varies

    mock_file.load_key.side_effect = load_key

    def decrypt(output: io.BytesIO) -> None:
        output.write(_real_unencrypted_docx(["Decrypted content, CGPA 3.9."]))

    mock_file.decrypt.side_effect = decrypt

    mock_msoffcrypto = MagicMock()
    mock_msoffcrypto.OfficeFile.return_value = mock_file
    monkeypatch.setitem(__import__("sys").modules, "msoffcrypto", mock_msoffcrypto)
    return mock_file


def test_extract_docx_text_with_the_right_password_decrypts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_encrypted_office_file(monkeypatch, correct_password="hunter2")

    result = extract_docx_text(b"fake encrypted docx bytes", "cv.docx", password="hunter2")

    assert "Decrypted content, CGPA 3.9." in result


def test_extract_docx_text_with_no_password_given_raises_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_encrypted_office_file(monkeypatch, correct_password="hunter2")

    with pytest.raises(DocxPasswordRequiredError, match="password-protected"):
        extract_docx_text(b"fake encrypted docx bytes", "cv.docx")


def test_extract_docx_text_with_the_wrong_password_raises_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_encrypted_office_file(monkeypatch, correct_password="hunter2")

    with pytest.raises(DocxPasswordRequiredError, match="does not open"):
        extract_docx_text(b"fake encrypted docx bytes", "cv.docx", password="wrong-password")
