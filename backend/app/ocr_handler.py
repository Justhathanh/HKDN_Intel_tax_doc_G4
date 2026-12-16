"""Handler nh?n d?ng k? t? quang h?c (OCR) cho trang PDF scan v? ?nh JPG/PNG (G4T-90, G4T-96).

Tu?n th?:
- Kh?ng ghi ?? hay s?a b?n g?c; m?i b??c render v? ti?n x? l? ?nh th?c hi?n tr?n working copy trong RAM.
- M?i l?i engine/model ho?c file h?ng ???c ?nh x? sang m? c? ??nh trong `jobs.SAFE_ERRORS`.
- Kh?ng ghi n?i dung v?n b?n t?i li?u ra log hay exception (SEC 04).
- T?ng th?i gian OCR cho m?t t?i li?u b? gi?i h?n d??i th?i h?n lease c?a job (`DEFAULT_LEASE = 10 ph?t`).
"""
import io
import os
import shutil
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image

from .jobs import JobError
from .ocr_preprocessing import preprocess_image_bytes

OCR_ENGINE_NAME = "tesseract-ocr"
OCR_ENGINE_VERSION = "0.2.0"
MIN_OCR_CHARS = 5


class OcrError(Exception):
    """L?i OCR v?i m? an to?n thu?c `jobs.SAFE_ERRORS`."""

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
    """Ng??ng ?? tin c?y t?i thi?u to?n trang; c? th? c?u h?nh qua bi?n m?i tr??ng (G4T-96)."""
    return float(os.getenv("OCR_LOW_CONFIDENCE_THRESHOLD", "0.60"))


def max_document_ocr_seconds() -> float:
    """T?ng th?i gian OCR t?i ?a cho 1 t?i li?u (m?c ??nh 480s < 600s lease c?a job extract)."""
    return float(os.getenv("OCR_MAX_DOCUMENT_SECONDS", "480"))


def is_ocr_enabled() -> bool:
    """C? b?t/t?t OCR t? ??ng trong worker (m?c ??nh t?t ? test c?, b?t qua OCR_ENABLED=1 trong Docker)."""
    return os.getenv("OCR_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def is_ocr_available() -> bool:
    """Ki?m tra th? vi?n pytesseract v? binary Tesseract OCR c? s?n s?ng tr?n h? th?ng hay kh?ng."""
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


def extract_ocr_with_lines(image: Image.Image) -> tuple[str, float | None, list[tuple[str, float | None]]]:
    """Ch?y Tesseract OCR v? t?nh ?i?m tin c?y cho c? trang l?n t?ng d?ng v?n b?n."""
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


def default_ocr_backend(image: Image.Image) -> tuple[str, float | None]:
    """G?i Tesseract OCR m?c ??nh; c? th? ti?m (inject) backend kh?c ho?c mock trong test."""
    full_text, avg_conf, _ = extract_ocr_with_lines(image)
    return full_text, avg_conf


def run_ocr_on_image_bytes(
    image_bytes: bytes,
    page_number: int = 1,
    backend: OcrBackendFn = default_ocr_backend,
    threshold: float | None = None,
) -> OcrPageResult:
    """Ch?y OCR cho 1 ?nh (JPG/PNG ho?c trang PDF ?? render)."""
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
    return OcrPageResult(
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


def render_pdf_pages_to_png(pdf_bytes: bytes, page_numbers: list[int], dpi: int = 200) -> dict[int, bytes]:
    """Render c?c trang PDF c?n OCR sang PNG trong RAM b?ng pypdfium2 (Apache-2.0/BSD, kh?ng ch?m b?n g?c)."""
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
    """Render v? ch?y OCR tu?n t? cho c?c trang scan, gi?i h?n t?ng th?i gian nh? h?n lease c?a job."""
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
