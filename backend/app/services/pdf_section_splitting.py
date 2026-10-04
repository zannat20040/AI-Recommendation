"""Raw PDF bytes -> text extraction.

Chunking is deferred to scrape time (app.services.chunking.chunk_markdown,
called from app.services.scraping) -- this module only extracts text;
there is no heading detection or section splitting here anymore.
"""

import io


class PdfExtractionError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"could not extract text from PDF: {detail}")


class PdfPasswordRequiredError(Exception):
    def __init__(self, filename: str, wrong_password_given: bool) -> None:
        detail = (
            "the password given does not open this PDF"
            if wrong_password_given
            else "this PDF is password-protected -- a password is required to extract it"
        )
        super().__init__(f"{filename!r}: {detail}")


def extract_pdf_text(
    data: bytes, filename: str = "document.pdf", password: str | None = None
) -> str:
    from pypdf import PdfReader  # deferred: pypdf import is measurably slow
    from pypdf.errors import FileNotDecryptedError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # decrypt() returns PasswordType.NOT_DECRYPTED (falsy via int 0)
            # on a wrong/missing password rather than raising -- must check
            # the return value, not just catch an exception, or a wrong
            # password silently proceeds to extract_text() on a still-locked
            # reader, which raises the much less clear FileNotDecryptedError
            # a few lines later instead of a real "wrong password" message.
            if not reader.decrypt(password or ""):
                raise PdfPasswordRequiredError(filename, wrong_password_given=password is not None)
        # Some embedded/subset fonts (seen in real-world non-Latin-script PDFs,
        # e.g. Bengali conjuncts) make pypdf emit stray NUL bytes mid-word --
        # Postgres TEXT columns reject those outright (asyncpg
        # CharacterNotInRepertoireError), so strip here once for every caller
        # rather than at each DB-writing call site.
        pages = [(page.extract_text() or "").replace("\x00", "") for page in reader.pages]
    except PdfPasswordRequiredError:
        raise
    except FileNotDecryptedError as exc:
        raise PdfPasswordRequiredError(filename, wrong_password_given=password is not None) from exc
    except Exception as exc:
        raise PdfExtractionError(str(exc)) from exc
    return "\n\n".join(page for page in pages if page.strip())
