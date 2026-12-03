"""Handler nhận dạng ký tự quang học (OCR) cho trang PDF scan và ảnh JPG/PNG (G4T-90).

Tuân thủ:
- Không ghi đè hay sửa bản gốc; mọi bước render và tiền xử lý ảnh thực hiện trên working copy trong RAM.
- Mọi lỗi engine/model hoặc file hỏng được ánh xạ sang mã cố định trong `jobs.SAFE_ERRORS`.
- Không ghi nội dung văn bản tài liệu ra log hay exception (SEC 04).
- Tổng thời gian OCR cho một tài liệu bị giới hạn dưới thời hạn lease của job (`DEFAULT_LEASE = 10 phút`).
"""
import io
import os
import shutil
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

OCR_ENGINE_NAME = "tesseract-ocr"
OCR_ENGINE_VERSION = "0.1.0"
MIN_OCR_CHARS = 5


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


def low_confidence_threshold() -> float:
    """Ngưỡng độ tin cậy tối thiểu; có thể cấu hình qua biến môi trường (G4T-96)."""
    return float(os.getenv("OCR_LOW_CONFIDENCE_THRESHOLD", "0.60"))


def max_document_ocr_seconds() -> float:
    """Tổng thời gian OCR tối đa cho 1 tài liệu (mặc định 480s < 600s lease của job extract)."""
    return float(os.getenv("OCR_MAX_DOCUMENT_SECONDS", "480"))


def is_ocr_enabled() -> bool:
    """Cờ bật/tắt OCR tự động trong worker (mặc định tắt ở test cũ, bật qua OCR_ENABLED=1 trong Docker)."""
    return os.getenv("OCR_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def is_ocr_available() -> bool:
    """Kiểm tra thư viện pytesseract và binary Tesseract OCR có sẵn sàng trên hệ thống hay không."""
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
    threshold: float | None = None,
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
    conf_threshold = low_confidence_threshold() if threshold is None else threshold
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
        reason="low_confidence" if (confidence is not None and confidence < conf_threshold) else None,
    )


def render_pdf_pages_to_png(pdf_bytes: bytes, page_numbers: list[int], dpi: int = 200) -> dict[int, bytes]:
    """Render các trang PDF cần OCR sang PNG trong RAM bằng pypdfium2 (Apache-2.0/BSD, không chạm bản gốc)."""
    if not page_numbers:
        return {}
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise OcrError("ocr_unavailable") from exc

    rendered: dict[int, bytes] = {}
    scale = dpi / 72.0
    try:
        pdf = pdfium.PdfDocument(pdf_bytes)
    except Exception as exc:  # noqa: BLE001
        raise OcrError("pdf_unreadable") from exc

    try:
        total_pages = len(pdf)
        for page_no in page_numbers:
            if page_no < 1 or page_no > total_pages:
                raise OcrError("pdf_unreadable")
            page = pdf[page_no - 1]
            try:
                bitmap = page.render(scale=scale)
                pil_image = bitmap.to_pil()
                buf = io.BytesIO()
                pil_image.save(buf, format="PNG")
                rendered[page_no] = buf.getvalue()
            finally:
                page.close()
    finally:
        pdf.close()
    return rendered


def ocr_pdf_pages(
    pdf_bytes: bytes,
    page_numbers: list[int],
    backend: OcrBackendFn = default_ocr_backend,
    max_total_seconds: float | None = None,
) -> dict[int, OcrPageResult]:
    """Render và chạy OCR tuần tự cho các trang scan, giới hạn tổng thời gian nhỏ hơn lease của job."""
    if not page_numbers:
        return {}
    budget = max_document_ocr_seconds() if max_total_seconds is None else max_total_seconds
    deadline = time.monotonic() + budget
    rendered_pages = render_pdf_pages_to_png(pdf_bytes, page_numbers)
    threshold = low_confidence_threshold()
    results: dict[int, OcrPageResult] = {}
    for page_no in page_numbers:
        if time.monotonic() >= deadline:
            raise OcrError("ocr_timeout")
        results[page_no] = run_ocr_on_image_bytes(
            rendered_pages[page_no],
            page_number=page_no,
            backend=backend,
            threshold=threshold,
        )
    return results
    