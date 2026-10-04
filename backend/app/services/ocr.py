"""Local Tesseract OCR: the scanned/image-only-PDF fallback, AND (2026-10)
direct OCR for a raw .jpg/.png upload.

extract_pdf_text() (app/services/pdf_section_splitting.py) returns an empty string
for a PDF page with no embedded text layer — pypdf's extract_text() only
reads text-drawing operators in the content stream; it never inspects a
page's raster image, so a scanned/photographed document produces zero
characters with NO exception raised (proven directly: a synthetic
zero-text-object PDF page returns "" from pypdf, matching exactly what's
observed for real scanned passport/certificate/permit PDFs).

This module renders each page of such a PDF to an image (pypdfium2 --
switched from PyMuPDF 2026-08-09, real weight audit: PyMuPDF's real
installed size was 52.71MB for this one page-to-bitmap render call;
pypdfium2's real installed size is 7.94MB, an 85% reduction, with
byte-identical Tesseract OCR output verified against real scanned-document
fixtures before the swap) and runs Tesseract (via pytesseract) on it
instead. Tesseract runs locally — no document image or byte ever leaves
this server, unlike a cloud OCR API. OCR output goes through the EXACT
SAME redact_pii() pass as every other text source before any LLM call —
nothing here is exempt from that rule, and a scanned passport/certificate's
OCR'd text is, if anything, MORE PII-dense than a typed resume. This
module only ever returns plain text; the caller (app/services/
document_text.py's extract_document_text) is responsible for funneling it
into the same pipeline as PDF/TXT/DOCX text.

extract_text_from_image() (2026-10, real CRM-export gap: a genuine passport/
certificate photo uploaded directly as a .jpg/.png, not wrapped in a PDF --
previously rejected outright with UnsupportedDocumentError, 100% manual
entry required every time) skips the PDF-render step entirely and hands
the image straight to the SAME Tesseract call/timeout/error handling the
PDF path already uses — this is genuinely the same OCR operation, just
without a PDF page to render first.

Requires the Tesseract-OCR system binary to be installed separately —
pytesseract is only a thin wrapper that shells out to it. See the Windows
install command in the project docs/README. Settings.tesseract_cmd (env
var TESSERACT_CMD) points pytesseract at the binary when it isn't on PATH;
Settings.ocr_enabled (env var OCR_ENABLED) is a hard on/off switch for
environments without Tesseract installed at all — get_pdf_ocr() then
returns None, and callers must decide how to surface that (document_text.py
raises OcrNotConfiguredError so staff see an explicit, actionable reason
instead of a silently-empty document).
"""

import io
from typing import TYPE_CHECKING, Protocol

from app.core.config import Settings

if TYPE_CHECKING:
    from PIL.Image import Image as PilImage

# below this character count, a PDF's extracted text is treated as "no
# real content" and triggers the OCR fallback — some scanned pages carry a
# tiny sliver of real text (a page number, a watermark) even with no
# meaningful content, so exact-zero alone would miss those.
NEAR_EMPTY_CHARS = 20

_RENDER_DPI = 200  # good OCR accuracy without producing huge images

# A real, confirmed gap (2026-10): pytesseract.image_to_string has no
# timeout by default, so a malformed or unusually dense page can hang the
# underlying tesseract subprocess indefinitely -- this request is
# synchronous end to end (alumni bulk-upload-zip), so a single stuck page
# stalls the whole upload with nothing above it to cut it short. 60s is
# generous for one page (a real OCR pass normally takes low single-digit
# seconds) while still bounding the worst case.
_TESSERACT_TIMEOUT_SECONDS = 60


class OcrError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(f"OCR via Tesseract failed: {detail}")


class PdfOcr(Protocol):
    def extract_text(self, data: bytes) -> str: ...
    def extract_text_from_image(self, data: bytes) -> str: ...


def is_near_empty(text: str) -> bool:
    return len(text.strip()) < NEAR_EMPTY_CHARS


class TesseractPdfOcr:
    """Renders each PDF page to a bitmap (pypdfium2) and runs pytesseract's
    image_to_string on it. The tesseract binary is verified lazily, on
    first actual use, and reused after that — a missing/broken install
    then only breaks the specific document(s) that genuinely need OCR,
    never a batch's other files that have real extractable text already."""

    def __init__(self, tesseract_cmd: str = "") -> None:
        self._tesseract_cmd = tesseract_cmd
        self._verified = False

    def _verify_binary_once(self) -> None:
        if self._verified:
            return
        import pytesseract  # deferred: only needed on this path

        if self._tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = self._tesseract_cmd
        try:
            pytesseract.get_tesseract_version()
        except Exception as exc:
            raise OcrError(f"tesseract binary not found or not runnable: {exc}") from exc
        self._verified = True

    def _ocr_one_image(self, image: "PilImage") -> str:
        import pytesseract

        try:
            return pytesseract.image_to_string(image, timeout=_TESSERACT_TIMEOUT_SECONDS)
        except RuntimeError as exc:
            # pytesseract's own timeout path raises a bare
            # RuntimeError("Tesseract process timeout") -- caught
            # separately only so OcrError's message names it as a
            # timeout specifically, not a generic tesseract failure.
            raise OcrError(
                f"tesseract timed out after {_TESSERACT_TIMEOUT_SECONDS}s: {exc}"
            ) from exc
        except Exception as exc:
            raise OcrError(f"tesseract call failed: {exc}") from exc

    def extract_text(self, data: bytes) -> str:
        import pypdfium2 as pdfium  # deferred, only needed on this path

        # cheap, local, no subprocess -- fail on an unrenderable PDF before
        # ever shelling out to tesseract
        try:
            pdf = pdfium.PdfDocument(data)
        except Exception as exc:
            raise OcrError(f"could not open PDF for rendering: {exc}") from exc

        self._verify_binary_once()
        pages: list[str] = []
        try:
            for page in pdf:
                # pypdfium2 renders by `scale` (pixels per PDF canvas unit,
                # usually 1/72in), not DPI directly -- DPI/72 is pypdfium2's
                # own documented conversion. to_pil() hands back a real PIL
                # image directly, no PNG round-trip needed (unlike the
                # PyMuPDF pixmap.tobytes("png") this replaced).
                bitmap = page.render(scale=_RENDER_DPI / 72)
                pages.append(self._ocr_one_image(bitmap.to_pil()))
        finally:
            pdf.close()

        return "\n\n".join(page_text for page_text in pages if page_text.strip())

    def extract_text_from_image(self, data: bytes) -> str:
        """A real photo/scan uploaded directly as .jpg/.png (2026-10, real
        CRM-export gap: a passport/certificate photo not wrapped in a PDF),
        not a PDF page -- same Tesseract call as extract_text's per-page
        loop, just no PDF render step first."""
        from PIL import Image

        try:
            image = Image.open(io.BytesIO(data))
            image.load()  # force full decode now -- a truncated/corrupt
            # image file can otherwise pass Image.open()'s lazy header-only
            # check and only fail later, deep inside the tesseract call.
        except Exception as exc:
            raise OcrError(f"could not open image: {exc}") from exc

        self._verify_binary_once()
        return self._ocr_one_image(image)


def get_pdf_ocr(settings: Settings) -> PdfOcr | None:
    """None means OCR is disabled (Settings.ocr_enabled=False) — callers
    must decide how to surface that rather than silently doing nothing."""
    if not settings.ocr_enabled:
        return None
    return TesseractPdfOcr(settings.tesseract_cmd)
