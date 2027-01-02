"""Handler nhận dạng ký tự quang học (OCR) cho trang PDF scan và ảnh JPG/PNG (G4T-90, G4T-96).

Tuân thủ:
- Không ghi đè hay sửa bản gốc; mọi bước render và tiền xử lý ảnh thực hiện trên working copy trong RAM.
- Mọi lỗi engine/model hoặc file hỏng được ánh xạ sang mã cố định trong `jobs.SAFE_ERRORS`.
- Không ghi nội dung văn bản tài liệu ra log hay exception (SEC 04).
- Tổng thời gian OCR cho một tài liệu bị giới hạn dưới thời hạn lease của job (`DEFAULT_LEASE = 10 phút`).
"""
import io
import os
import re
import shutil
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image

from .jobs import JobError
from .ocr_preprocessing import preprocess_image_bytes

OCR_ENGINE_NAME = "tesseract-ocr"
OCR_ENGINE_VERSION = "0.3.0"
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
    preprocess_metadata: dict | None = None
    lines: list[tuple[str, float | None]] = field(default_factory=list)


OcrBackendFn = Callable[[Image.Image], tuple]


def low_confidence_threshold() -> float:
    """Ngưỡng độ tin cậy tối thiểu toàn trang; có thể cấu hình qua biến môi trường (G4T-96)."""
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


def _normalize_line(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw or "")
    return " ".join(text.split()).strip()


def _normalize_text(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw or "")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def extract_ocr_with_lines(image: Image.Image, *, psm: int | None = None, timeout_override: float | None = None) -> tuple[str, float | None, list[tuple[str, float | None]]]:
    """Chạy Tesseract OCR và tính điểm tin cậy cho cả trang lẫn từng dòng văn bản."""
    try:
        import pytesseract
        from pytesseract import Output, TesseractError, TesseractNotFoundError
    except ImportError as exc:
        raise OcrError("ocr_unavailable") from exc

    lang = os.getenv("OCR_LANG", "vie+eng")
    timeout = float(os.getenv("OCR_TIMEOUT_SECONDS", "30"))
    if timeout_override is not None:
        timeout = min(timeout, timeout_override)
    config = f"--psm {psm}" if psm is not None else ""
    try:
        data = pytesseract.image_to_data(image, lang=lang, timeout=timeout, config=config, output_type=Output.DICT)
    except RuntimeError as exc:
        raise OcrError("ocr_timeout") from exc
    except (TesseractNotFoundError, TesseractError, OSError) as exc:
        raise OcrError("ocr_unavailable") from exc

    n_items = len(data.get("text", []))
    blocks = data.get("block_num", [0] * n_items)
    pars = data.get("par_num", [0] * n_items)
    lines_idx = data.get("line_num", [0] * n_items)

    grouped_words: dict[tuple[int, int, int], list[str]] = {}
    grouped_confs: dict[tuple[int, int, int], list[float]] = {}
    line_order: list[tuple[int, int, int]] = []
    all_confs: list[float] = []

    for i in range(n_items):
        cleaned = (data["text"][i] or "").strip()
        if not cleaned:
            continue
        key = (int(blocks[i]), int(pars[i]), int(lines_idx[i]))
        if key not in grouped_words:
            grouped_words[key] = []
            grouped_confs[key] = []
            line_order.append(key)
        grouped_words[key].append(cleaned)
        try:
            score = float(data["conf"][i])
            if score >= 0:
                norm_score = score / 100.0
                grouped_confs[key].append(norm_score)
                all_confs.append(norm_score)
        except (ValueError, TypeError):
            pass

    line_results: list[tuple[str, float | None]] = []
    for key in line_order:
        line_text = _normalize_line(" ".join(grouped_words[key]))
        if not line_text:
            continue
        l_confs = grouped_confs[key]
        line_conf = round(sum(l_confs) / len(l_confs), 4) if l_confs else None
        line_results.append((line_text, line_conf))

    full_text = "\n".join(item[0] for item in line_results)
    avg_conf = round(sum(all_confs) / len(all_confs), 4) if all_confs else None
    return full_text, avg_conf, line_results


def _fold_ocr_header(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c)).replace("đ", "d")


_HEADER_FORM = re.compile(r"\bmau\s+so\s*[:.]?\s*([0-9][a-z0-9/-]{0,19})\b", re.I)
_HEADER_NUMBER = re.compile(r"\bso(?:\s+hoa\s+don|\s+hd)?\s*[:.]\s*([0-9]{1,8})(?![0-9/])", re.I)


def _header_identifiers(lines):
    found = {}
    for raw, confidence in lines:
        folded = _fold_ocr_header(raw)
        form = _HEADER_FORM.search(folded)
        if form:
            found.setdefault("form", (raw[form.start():form.end()], confidence))
        for number in _HEADER_NUMBER.finditer(folded):
            if re.search(r"(?:mau|ma|ho)\s*$", folded[:number.start()]):
                continue
            found.setdefault("number", (raw[number.start():number.end()], confidence))
    return found


def missing_invoice_header_fields(lines):
    heading = _fold_ocr_header(" ".join(line for line, _ in lines[:10]))
    if not re.search(r"hoa\s+don\s+(?:gia\s+tri\s+gia\s+tang|gtgt|ban\s+hang|dieu\s+chinh|thay\s+the)", heading):
        return set()
    return {"form", "number"} - _header_identifiers(lines[:12]).keys()


def recover_invoice_header(image: Image.Image, page: OcrPageResult) -> OcrPageResult:
    """A bounded sparse-text retry only for missing explicit invoice header labels."""
    missing = missing_invoice_header_fields(page.lines)
    if not missing:
        return page
    try:
        crop = image.crop((0, 0, image.width, max(1, round(image.height * .27))))
        _, _, secondary = extract_ocr_with_lines(crop, psm=11, timeout_override=10)
    except OcrError:
        return page  # A retry must never discard primary OCR evidence.
    candidates = _header_identifiers(secondary)
    recovered = [candidates[key] for key in sorted(missing) if key in candidates and candidates[key][1] is not None and candidates[key][1] >= .60]
    if recovered:
        evidence = "\n".join(line for line, _ in recovered)
        page.lines = recovered + page.lines
        page.raw_text += "\n" + evidence
        page.text = "\n".join(line for line, _ in page.lines)
        page.char_count = sum(not c.isspace() for c in page.text)
        page.preprocess_metadata = {**(page.preprocess_metadata or {}), "header_ocr_recovered": len(recovered)}
    return page


def default_ocr_backend(image: Image.Image) -> tuple[str, float | None]:
    """Gọi Tesseract OCR mặc định; có thể tiêm (inject) backend khác hoặc mock trong test."""
    full_text, avg_conf, _ = extract_ocr_with_lines(image)
    return full_text, avg_conf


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
        prep = preprocess_image_bytes(image_bytes, page_number=page_number)
    except JobError as exc:
        raise OcrError(exc.code) from exc

    if backend is default_ocr_backend:
        raw_text, confidence, line_entries = extract_ocr_with_lines(prep.working_image)
        text = _normalize_text(raw_text)
    else:
        backend_out = backend(prep.working_image)
        if len(backend_out) == 3:
            raw_text, confidence, raw_lines = backend_out
            text = _normalize_text(raw_text)
            line_entries = [(_normalize_line(lt), lc) for lt, lc in raw_lines if _normalize_line(lt)]
        else:
            raw_text, confidence = backend_out
            text = _normalize_text(raw_text)
            line_entries = [(line, confidence) for line in text.splitlines() if line]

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
            preprocess_metadata=prep.to_metadata(),
            lines=line_entries,
        )
    result = OcrPageResult(
        page_number=page_number,
        raw_text=raw_text,
        text=text,
        char_count=char_count,
        confidence=confidence,
        has_text=True,
        reason="low_confidence" if (confidence is not None and confidence < conf_threshold) else None,
        preprocess_metadata=prep.to_metadata(),
        lines=line_entries,
    )

    return recover_invoice_header(prep.working_image, result) if backend is default_ocr_backend else result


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
