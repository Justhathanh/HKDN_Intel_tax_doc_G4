"""Handler nhận dạng ký tự quang học (OCR) cho trang PDF scan và ảnh JPG/PNG (G4T-90).

Tuân thủ:
- Không ghi đè hay sửa bản gốc; mọi bước render và tiền xử lý ảnh thực hiện trên working copy trong RAM.
- Mọi lỗi engine/model hoặc file hỏng được ánh xạ sang mã cố định trong `jobs.SAFE_ERRORS`.
- Không ghi nội dung văn bản tài liệu ra log hay exception (SEC 04).
"""
import io
import os
import shutil
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

OCR_ENGINE_NAME = "tesseract-ocr"
OCR_ENGINE_VERSION = "0.1.0"
MIN_OCR_CHARS = 5
LOW_CONFIDENCE_THRESHOLD = 0.60


class OcrError(Exception):
    """Lỗi OCR với mã an toàn thuộc `jobs.SAFE_ERRORS`."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class OcrPageResult:
    page_number: int
    raw_text: str
    text: str
    char_count: int
    confidence: float | None
    has_text: bool
    reason: str | None = None


OcrBackendFn = Callable[[Image.Image], tuple[str, float | None]]


def is_ocr_available() -> bool:
    """Kiểm tra thư viện và binary Tesseract OCR có sẵn sàng trên hệ thống hay không."""
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def _normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def _preprocess_working_copy(image: Image.Image) -> Image.Image:
    """Tiền xử lý trên bản sao làm việc trong bộ nhớ: chuẩn hóa hướng EXIF và thang xám."""
    working = ImageOps.exif_transpose(image)
    if working.mode != "L":
        working = working.convert("L")
    return working


def default_ocr_backend(image: Image.Image) -> tuple[str, float | None]:
    """Gọi Tesseract OCR mặc định; có thể tiêm (inject) backend khác hoặc mock trong test."""
    try:
        import pytesseract
        from pytesseract import Output, TesseractError, TesseractNotFoundError
    except ImportError as exc:
        raise OcrError("ocr_unavailable") from exc

    lang = os.getenv("OCR_LANG", "vie+eng")
    timeout = float(os.getenv("OCR_TIMEOUT_SECONDS", "30"))
    try:
        data = pytesseract.image_to_data(image, lang=lang, timeout=timeout, output_type=Output.DICT)
    except RuntimeError as exc:
        raise OcrError("ocr_timeout") from exc
    except (TesseractNotFoundError, TesseractError, OSError) as exc:
        raise OcrError("ocr_unavailable") from exc

    words: list[str] = []
    confs: list[float] = []
    for word, conf in zip(data.get("text", []), data.get("conf", [])):
        cleaned = (word or "").strip()
        if not cleaned:
            continue
        words.append(cleaned)
        try:
            score = float(conf)
            if score >= 0:
                confs.append(score / 100.0)
        except (ValueError, TypeError):
            pass

    avg_conf = round(sum(confs) / len(confs), 4) if confs else None
    return " ".join(words), avg_conf


def run_ocr_on_image_bytes(
    image_bytes: bytes,
    page_number: int = 1,
    backend: OcrBackendFn = default_ocr_backend,
) -> OcrPageResult:
    """Chạy OCR cho 1 ảnh (JPG/PNG hoặc trang PDF đã render)."""
    if not image_bytes:
        raise OcrError("parser_error")
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.load()
            working = _preprocess_working_copy(img)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise OcrError("parser_error") from exc

    raw_text, confidence = backend(working)
    text = _normalize_text(raw_text)
    char_count = len([c for c in text if not c.isspace()])
    if char_count < MIN_OCR_CHARS:
        return OcrPageResult(
            page_number=page_number,
            raw_text=raw_text,
            text=text,
            char_count=char_count,
            confidence=confidence,
            has_text=False,
            reason="ocr_empty_text",
        )
    return OcrPageResult(
        page_number=page_number,
        raw_text=raw_text,
        text=text,
        char_count=char_count,
        confidence=confidence,
        has_text=True,
        reason="low_confidence" if (confidence is not None and confidence < LOW_CONFIDENCE_THRESHOLD) else None,
    )


def render_pdf_pages_to_png(pdf_bytes: bytes, page_numbers: list[int], dpi: int = 200) -> dict[int, bytes]:
    """Render các trang PDF cần OCR sang PNG trong RAM (không chạm bản gốc)."""
    if not page_numbers:
        return {}
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise OcrError("ocr_unavailable") from exc

    rendered: dict[int, bytes] = {}
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise OcrError("pdf_unreadable") from exc

    try:
        for page_no in page_numbers:
            if page_no < 1 or page_no > len(doc):
                raise OcrError("pdf_unreadable")
            page = doc.load_page(page_no - 1)
            pix = page.get_pixmap(dpi=dpi)
            rendered[page_no] = pix.tobytes("png")
    finally:
        doc.close()
    return rendered
    