"""Local Tesseract OCR: scanned/image-only PDFs, and direct .jpg/.png uploads."""

import io
import os
import shutil

import pytesseract
import pytest

from app.core.config import Settings
from app.services.ocr import OcrError, TesseractPdfOcr, get_pdf_ocr, is_near_empty

_configured_cmd = Settings().tesseract_cmd
TESSERACT_INSTALLED = shutil.which("tesseract") is not None or (
    bool(_configured_cmd) and os.path.isfile(_configured_cmd)
)


@pytest.fixture(autouse=True)
def _restore_tesseract_cmd():
    """Some tests point pytesseract at a missing binary; that setting is global."""
    before = pytesseract.pytesseract.tesseract_cmd
    yield
    pytesseract.pytesseract.tesseract_cmd = before


def test_is_near_empty_true_for_truly_empty() -> None:
    assert is_near_empty("") is True


def test_is_near_empty_true_below_the_threshold() -> None:
    assert is_near_empty("Page 3") is True  # a stray page-number artifact


def test_is_near_empty_false_for_real_content() -> None:
    text = "Bachelor of Science in Computer Science, awarded with First Class Honours."
    assert is_near_empty(text) is False


def test_get_pdf_ocr_returns_none_when_disabled() -> None:
    settings = Settings(pinecone_api_key="pc-test", gemini_api_key="g-test", ocr_enabled=False)
    assert get_pdf_ocr(settings) is None


def test_get_pdf_ocr_returns_a_client_when_enabled() -> None:
    settings = Settings(pinecone_api_key="pc-test", gemini_api_key="g-test", ocr_enabled=True)
    assert isinstance(get_pdf_ocr(settings), TesseractPdfOcr)


def test_constructing_tesseract_pdf_ocr_does_not_touch_the_binary_yet() -> None:
    """Lazy by design: a missing/broken tesseract install must not break
    every document in a batch, only the specific one(s) that actually need
    OCR."""
    ocr = TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")
    assert ocr._verified is False  # never touched until extract_text() is called


def test_extract_text_fails_on_an_unrenderable_pdf_before_touching_the_binary() -> None:
    """The PDF-open check is cheap and local; it must run BEFORE shelling
    out to tesseract, so a garbage PDF fails with a clear rendering error,
    not a confusing tesseract error."""
    ocr = TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")

    with pytest.raises(OcrError, match="could not open PDF for rendering"):
        ocr.extract_text(b"this is not a pdf")

    assert ocr._verified is False  # still never touched


def test_extract_text_reports_a_clear_error_for_a_missing_binary() -> None:
    import fitz

    pdf = fitz.open()
    pdf.new_page()
    data = pdf.tobytes()
    pdf.close()

    ocr = TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")

    with pytest.raises(OcrError, match="tesseract binary not found or not runnable"):
        ocr.extract_text(data)


@pytest.mark.skipif(
    not TESSERACT_INSTALLED, reason="tesseract binary not installed on this machine"
)
def test_extract_text_runs_real_tesseract_on_a_rendered_page() -> None:
    """No mocking -- renders real text to an image (mirroring a scanned
    document with no text layer) and runs it through the actual tesseract
    binary."""
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Bachelor of Science in Computer Science", fontsize=24)
    # re-render the page as a flat image so there's no text layer for
    # pypdf-style extraction to find -- matches how a scanned PDF looks
    pixmap = page.get_pixmap(dpi=150)
    image_doc = fitz.open()
    image_page = image_doc.new_page(width=pixmap.width, height=pixmap.height)
    image_page.insert_image(image_page.rect, pixmap=pixmap)
    data = image_doc.tobytes()
    image_doc.close()
    doc.close()

    result = TesseractPdfOcr(_configured_cmd).extract_text(data)

    assert "bachelor" in result.lower()
    assert "computer science" in result.lower()


def test_extract_text_from_image_fails_on_an_unopenable_image_before_touching_the_binary() -> None:
    """Mirrors extract_text's own PDF-open check -- a corrupt/truncated
    image must fail with a clear, local error before ever shelling out to
    tesseract, not a confusing tesseract-side failure."""
    ocr = TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")

    with pytest.raises(OcrError, match="could not open image"):
        ocr.extract_text_from_image(b"this is not an image")

    assert ocr._verified is False  # still never touched


def test_extract_text_from_image_reports_a_clear_error_for_a_missing_binary() -> None:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color="white").save(buf, format="PNG")

    ocr = TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")

    with pytest.raises(OcrError, match="tesseract binary not found or not runnable"):
        ocr.extract_text_from_image(buf.getvalue())


@pytest.mark.skipif(
    not TESSERACT_INSTALLED, reason="tesseract binary not installed on this machine"
)
def test_extract_text_from_image_runs_real_tesseract_on_a_real_jpg() -> None:
    """No mocking -- a real .jpg (2026-10, real CRM-export gap: a
    passport/certificate photo uploaded directly, not wrapped in a PDF),
    run through the actual tesseract binary, same as a real scanned
    document would be."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (600, 100), color="white")
    draw = ImageDraw.Draw(image)
    draw.text((10, 30), "Bachelor of Science in Computer Science", fill="black")
    buf = io.BytesIO()
    image.save(buf, format="JPEG")

    result = TesseractPdfOcr(_configured_cmd).extract_text_from_image(buf.getvalue())

    assert "bachelor" in result.lower()
    assert "computer science" in result.lower()


@pytest.mark.skipif(
    not TESSERACT_INSTALLED, reason="tesseract binary not installed on this machine"
)
def test_extract_text_reports_a_clear_error_on_tesseract_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real gap fixed 2026-10: pytesseract.image_to_string had no timeout,
    so a single stuck page could hang the whole (synchronous) alumni
    bulk-upload request indefinitely. A timeout must surface as a clear
    OcrError, not an unhandled hang or a generic failure message."""
    import pytesseract

    def fake_image_to_string(image: object, timeout: int = 0) -> str:
        raise RuntimeError("Tesseract process timeout")

    monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)

    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Anything", fontsize=24)
    pixmap = page.get_pixmap(dpi=150)
    image_doc = fitz.open()
    image_page = image_doc.new_page(width=pixmap.width, height=pixmap.height)
    image_page.insert_image(image_page.rect, pixmap=pixmap)
    data = image_doc.tobytes()
    image_doc.close()
    doc.close()

    with pytest.raises(OcrError, match="timed out"):
        TesseractPdfOcr(_configured_cmd).extract_text(data)
