"""Bóc tách & chuẩn hóa các trường dữ liệu hóa đơn có cấu trúc từ OCR và PDF text-layer (G4T-26, G4T-27, G4T-96).

Tuân thủ:
- Khớp tên trường canonical với `TCT_HDON_V1` trong `app/xml_parser.py`.
- Hỗ trợ cả OCR (`extraction_method="ocr"`, có `confidence` theo dòng) và PDF text-layer (`extraction_method="pdf_text"`, `confidence=None`).
- Lưu song song `raw_value` (bằng chứng gốc, không bao giờ ghi đè) và `normalized_value` (đã chuẩn hóa).
- Ngưỡng tin cậy OCR dùng để phân luồng `needs_review` (Reviewer kiểm tra), KHÔNG dùng để tự động approve chứng từ.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from functools import lru_cache
from contextvars import ContextVar
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Literal, Sequence

from pydantic import BaseModel

from .ocr_handler import OcrPageResult
from .classification import classify_text, DocumentType, normalize_classification_text

OCR_PARSER_NAME = "ocr-invoice-parser"
OCR_PARSER_VERSION = "0.5.0"

FieldStatus = Literal["present", "missing", "not_present", "needs_review", "conflict"]

TAX_ID_RE = re.compile(r"^\d{10}(?:-\d{3})?$|^\d{12}$")

CRITICAL_INVOICE_FIELDS: frozenset[str] = frozenset(
    {
        "receipt_number",
        "seller_tax_id",
        "buyer_tax_id",
        "invoice_number",
        "issue_date",
        "net_total",
        "tax_total",
        "gross_total",
        "taxable_income",
        "tax_withheld",
    }
)

REQUIRED_OCR_FIELDS: tuple[str, ...] = (
    "seller_tax_id",
    "invoice_number",
    "issue_date",
    "seller_name",
    "gross_total",
)
REQUIRED_RECEIPT_FIELDS: tuple[str, ...] = ("receipt_number", "issue_date", "seller_name", "gross_total")
REQUIRED_NON_INVOICE_FIELDS = {
    "state_budget_payment": ("reference_code", "issue_date", "buyer_tax_id", "gross_total"),
    "tax_notice": ("reference_code", "issue_date", "buyer_tax_id", "gross_total"),
    "pit_withholding": ("reference_code", "issue_date", "seller_tax_id", "taxable_income", "tax_withheld", "income_period"),
}

ALL_OCR_FIELDS: tuple[str, ...] = (
    "receipt_number",
    "reference_code",
    "invoice_form",
    "invoice_series",
    "invoice_number",
    "issue_date",
    "currency",
    "seller_name",
    "seller_tax_id",
    "seller_address",
    "buyer_name",
    "buyer_tax_id",
    "buyer_address",
    "vat_rate",
    "net_total",
    "tax_total",
    "gross_total",
    "tax_authority_code",
    "taxable_income",
    "tax_withheld",
    "income_period",
    "line_items",
)

_RECEIPT_NUMBER_RE = re.compile(
    r"(?:số\s*(?:tham\s+chiếu|biên\s+lai|chứng\s+từ))\s*[:\-]?\s*([A-Z0-9][A-Z0-9./\-]*(?:\s*[-/]\s*[A-Z0-9]+)?)",
    re.IGNORECASE,
)
_REFERENCE_LABEL_RE = re.compile(
    r"(?:mã\s+(?:thông\s+báo|tham\s+chiếu|chứng\s+từ)|"
    r"số\s+(?:tham\s+chiếu|thông\s+báo|chứng\s+từ|giấy\s+nộp\s+tiền))\s*[:\-]?\s*",
    re.IGNORECASE,
)
_REF_STOPWORDS = frozenset({
    "ngày", "tháng", "năm", "mẫu", "ký", "số", "đơn", "người", "cơ", "kho",
    "mst", "mã", "công", "bên", "tổng", "qua", "tại", "đã", "và", "vào", "của",
    "địa", "chi", "thuế", "tiền",
})
_REF_TOKEN_CHAR_RE = re.compile(r"^[A-Za-z0-9À-ỹ./\-]+$")
_REF_DATE_TOKEN_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$|^\d{4}-\d{1,2}-\d{1,2}$")


def _fold_label(text: str) -> str:
    # Keep one codepoint per input character so match offsets remain evidence offsets.
    return "".join("".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c))[:1] or ch for ch in text).translate(str.maketrans({"đ": "d", "Đ": "D"}))


_OCR_LABEL_FALLBACK = ContextVar("ocr_label_fallback", default=False)


@lru_cache(maxsize=128)
def _folded_pattern(pattern: re.Pattern) -> re.Pattern:
    return re.compile(_fold_label(pattern.pattern), pattern.flags)


class _EvidenceMatch:
    def __init__(self, match, source: str):
        self.match, self.source = match, source

    def group(self, index=0):
        a, b = self.match.span(index)
        return None if a < 0 else self.source[a:b]

    def groups(self):
        return tuple(self.group(i) for i in range(1, self.match.re.groups + 1))

    def end(self, index=0):
        return self.match.end(index)


def _label_match(pattern: re.Pattern, line: str, start: int = 0):
    match = pattern.search(line, start)
    if match is not None or not _OCR_LABEL_FALLBACK.get():
        return match
    match = _folded_pattern(pattern).search(_fold_label(line), start)
    return _EvidenceMatch(match, line) if match else None


def _extract_reference_code(line: str) -> str | None:
    """Bắt mã/số tham chiếu có tiếng Việt và khoảng trắng (vd: GNT-2026-GIẢ LẬP-01)."""
    text = unicodedata.normalize("NFC", line)
    m = _label_match(_REFERENCE_LABEL_RE, text)
    if not m:
        return None
    tail = text[m.end():].lstrip()
    if not tail:
        return None
    chunk = re.split(r"[|;,:\n\r]", tail, maxsplit=1)[0].strip()
    tokens = chunk.split()
    if not tokens:
        return None
    first = tokens[0].strip(" -/")
    if not first or not re.match(r"^[A-Za-z0-9]", first) or not _REF_TOKEN_CHAR_RE.match(tokens[0]):
        return None
    kept = [tokens[0]]
    for tok in tokens[1:4]:
        if tok in {"-", "/"}:
            kept.append(tok)
            continue
        if not _REF_TOKEN_CHAR_RE.match(tok) or _REF_DATE_TOKEN_RE.match(tok):
            break
        cleaned_tok = tok.strip(".-/")
        if not cleaned_tok or cleaned_tok.lower() in _REF_STOPWORDS:
            break
        if kept[-1] in {"-", "/"} or tok == tok.upper() or any(ch.isdigit() for ch in tok):
            kept.append(tok)
        else:
            break
    while kept and kept[-1] in {"-", "/"}:
        kept.pop()
    val = " ".join(kept).strip(" -/")
    return val or None

_INVOICE_FORM_RE = re.compile(
    r"(?:mẫu\s+số|ký\s+hiệu\s+mẫu(?:\s+số)?\s+hóa\s+đơn|mẫu\s+hđ)\s*[:\-]?\s*([A-Z0-9/\-]{1,20})",
    re.IGNORECASE,
)
_INVOICE_SERIES_RE = re.compile(
    r"(?:ký\s+hiệu(?:\s+hóa\s+đơn|\s+hđ)?)\s*[:\-]?\s*([A-Z0-9/\-]{2,20})",
    re.IGNORECASE,
)
_INVOICE_NUMBER_RE = re.compile(
    r"(?:số(?:\s+hóa\s+đơn|\s+hđ)?)\s*[:\-]?\s*(\d{1,10})(?![/\w])",
    re.IGNORECASE,
)

_NON_INVOICE_NUM_PREFIX_RE = re.compile(
    r"(?:mã|mẫu|cơ\s+sở|phòng|quầy|bàn|nhà|tầng|lô|điện\s+thoại|đt|tài\s+khoản|tk|"
    r"chứng\s+từ|tham\s+chiếu|biên\s+bản|hợp\s+đồng|đơn\s+hàng|hđ\s+gốc|serial|mã\s+tra\s+cứu)$",
    re.IGNORECASE,
)
_ADDRESS_LIKE_RE = re.compile(r"(?:địa\s+chỉ|đ/c)", re.IGNORECASE)
_INVOICE_NUMBER_CANDIDATE_RE = re.compile(
    r"(?<![a-zA-ZÀ-ỹ])(số(?:\s+hóa\s+đơn|\s+hđ)?)\s*([:\-])?\s*(\d{1,10})(?![/\w%]|[.,]\d)",
    re.IGNORECASE,
)
_SIGNATURE_DATE_RE = re.compile(
    r"(?:(?:đã|chữ|người|bên|ngày|thời\s+gian)\s+ký|ký\s+(?:tên|bởi|số|ngày|duyệt|nhận|xác\s+nhận|đóng\s+dấu)|signature|signed)",
    re.IGNORECASE,
)


def _extract_invoice_number(line: str, is_address_line: bool = False) -> str | None:
    """Bắt số hóa đơn, bỏ qua dòng địa chỉ, tiền tố khác (mã số, mẫu số, số ĐT...) và địa chỉ xuống dòng."""
    if is_address_line or _ADDRESS_LIKE_RE.search(line):
        return None
    for m in _INVOICE_NUMBER_CANDIDATE_RE.finditer(line):
        prefix = line[: m.start()].rstrip()
        if _NON_INVOICE_NUM_PREFIX_RE.search(prefix):
            continue
        kw, sep, num = m.group(1).lower(), m.group(2), m.group(3)
        after = line[m.end() :].lstrip(" ,")
        if not sep and "hóa" not in kw and "hđ" not in kw:
            if after and not re.match(r"^(?:ngày|ký\s+hiệu|mẫu|\||$)", after, re.IGNORECASE):
                continue
        return num
    return None

_VN_WORDS_DATE_RE = re.compile(
    r"ngày\s*(\d{1,2})\s*tháng\s*(\d{1,2})\s*năm\s*(\d{4})",
    re.IGNORECASE,
)
_SLASH_DATE_RE = re.compile(
    r"(?:ngày(?:\s+(?:lập|hóa\s+đơn|hđ))?\s*[:\-]?\s*)(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(
    r"(?:ngày(?:\s+(?:lập|hóa\s+đơn|hđ))?\s*[:\-]?\s*)(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})",
    re.IGNORECASE,
)
_TAX_ID_LABEL_RE = re.compile(
    r"(?:m[aã]\s+s[oố]\s+thu[eế]|mst)\s*[:\-]?\s*([0-9\s.\-]{8,20})",
    re.IGNORECASE,
)
_SELLER_NAME_RE = re.compile(
    r"(?:đơn\s+vị\s+phát\s+hành(?:\s*/\s*người\s+bán)?|"
    r"cơ\s+quan\s+thuế|kho\s+bạc\s+nhà\s+nước|đơn\s+vị\s+chi\s+trả|tổ\s+chức\s+chi\s+trả|"
    r"đơn\s+vị\s+bán(?:\s+hàng)?|người\s+bán(?:\s+hàng)?|"
    r"tên\s+đơn\s+vị\s+bán)\s*[:\-]\s*(.+)",
    re.IGNORECASE,
)
_BUYER_NAME_RE = re.compile(
    # Longest labels first; accept common issuer/recipient labels in the dataset.
    r"(?:đơn\s+vị\s+nhận\s*/\s*người\s+nộp\s*/\s*người\s+mua|"
    r"đơn\s+vị\s+nhận|người\s+nộp\s+thuế|người\s+nộp|người\s+nhận\s+thu\s+nhập|"
    r"tên\s+đơn\s+vị\s+mua\s+hàng|tên\s+đơn\s+vị\s+mua|"
    r"đơn\s+vị\s+mua\s+hàng|đơn\s+vị\s+mua|"
    r"họ\s+tên\s+người\s+mua\s+hàng|họ\s+tên\s+người\s+mua|khách\s+hàng)"
    r"\s*[:.\-]\s*(.+)",
    re.IGNORECASE,
)
_OCR_BUYER_NO_DELIMITER_RE = re.compile(
    r"^\s*(?:don\s+vi\s+nhan\s*/\s*nguoi\s+nop\s*/\s*nguoi\s+mua|"
    r"ten\s+don\s+vi\s+mua(?:\s+hang)?|nguoi\s+nhan\s+thu\s+nhap)\s+(.+)", re.IGNORECASE,
)
_ADDRESS_RE = re.compile(
    r"(?:địa\s+chỉ(?:\s+(?:bán|mua|trụ\s+sở))?|đ/c)\s*[:\-]?\s*(.+)",
    re.IGNORECASE,
)
_BUYER_SECTION_RE = re.compile(
    r"^\s*(?:"
    r"đơn\s+vị\s+nhận|"
    r"người\s+nộp(?:\s+thuế)?|"
    r"người\s+mua|"
    r"đơn\s+vị\s+mua(?:\s+hàng)?|"
    r"tên\s+đơn\s+vị\s+mua(?:\s+hàng)?|"
    r"khách\s+hàng|"
    r"người\s+nhận\s+thu\s+nhập|"
    r"họ\s+tên\s+người\s+mua"
    r")",
    re.IGNORECASE,
)
_CURRENCY_RE = re.compile(
    r"(?:đơn\s+vị\s+tiền\s+tệ|loại\s+tiền)\s*[:\-]?\s*([A-ZĐ]{3})",
    re.IGNORECASE,
)
_MCCQT_RE = re.compile(
    r"(?:mã(?:\s+của)?\s+(?:cơ\s+quan\s+thuế|cqt)|mccqt)\s*[:\-]?\s*([A-Z0-9\-]{10,45})",
    re.IGNORECASE,
)
_VAT_RATE_RE = re.compile(
    r"(?:thuế\s+suất(?:\s+gtgt)?|tsuat)\s*[:\-]?\s*(\d{1,2}(?:[.,]\d+)?\s*%|không\s+chịu\s+thuế|kct|kkknt)",
    re.IGNORECASE,
)
_TAX_TOTAL_WITH_RATE_RE = re.compile(
    r"(?:tổng\s+tiền\s+thuế(?:\s+gtgt)?|tiền\s+thuế\s+gtgt|thuế\s+gtgt)"
    r"\s*(?:\(\s*(\d{1,2}(?:[.,]\d+)?\s*%)\s*\)|[:\-]?\s*(\d{1,2}(?:[.,]\d+)?\s*%))",
    re.IGNORECASE,
)
_NET_TOTAL_RE = re.compile(
    r"(?:cộng\s+tiền\s+hàng(?:\s+hóa,?\s+dịch\s+vụ)?|tổng\s+tiền\s+hàng|tiền\s+hàng\s+chưa(?:\s+có)?\s+thuế)\s*[:\-]?\s*([0-9.,\s\-]+(?:vnđ|vnd|đ|₫)?)",
    re.IGNORECASE,
)
_TAX_TOTAL_RE = re.compile(
    r"(?:tổng\s+tiền\s+thuế(?:\s+gtgt)?|tiền\s+thuế\s+gtgt|thuế\s+gtgt)"
    r"(?:\s*(?:\(\s*\d{1,2}(?:[.,]\d+)?\s*%\s*\)|[:\-]?\s*\d{1,2}(?:[.,]\d+)?\s*%))?"
    r"\s*(?:[:]|-(?=\s))?\s*(-?[0-9][0-9.,\s]*(?:vnđ|vnd|đ|₫)?)(?![0-9.,\s]*%)",
    re.IGNORECASE,
)
_PIT_TAXABLE_INCOME_RE = re.compile(
    r"(?:tổng\s+)?thu\s+nhập\s+chịu\s+thuế\s*[:\-]?\s*([0-9.,\s]+(?:vnđ|vnd|đ|₫)?)",
    re.IGNORECASE,
)
_PIT_TAX_WITHHELD_RE = re.compile(
    r"(?:số\s+tiền\s+(?:thuế\s+)?(?:tncn\s+)?(?:đã\s+)?khấu\s+trừ|"
    r"thuế\s+(?:tncn\s+)?(?:đã\s+)?khấu\s+trừ)\s*[:\-]?\s*([0-9.,\s]+(?:vnđ|vnd|đ|₫)?)",
    re.IGNORECASE,
)
_PIT_INCOME_PERIOD_RE = re.compile(
    r"(?:kỳ\s+trả(?:\s+thu\s+nhập)?|kỳ\s+tính\s+thuế|thời\s+gian\s+chi\s+trả)\s*[:\-]?\s*([^|]+)$",
    re.IGNORECASE,
)
_GROSS_TOTAL_RE = re.compile(
    r"(?:tổng\s+cộng\s+tiền\s+thanh\s+toán|tổng\s+cộng\s+thanh\s+toán|"
    r"tổng\s+tiền\s+thanh\s+toán|tổng\s+thanh\s+toán|"
    r"tổng\s+số\s+tiền|tổng\s+tiền\s+phải\s+nộp|số\s+tiền\s+phải\s+nộp|"
    r"tổng\s+tiền\s+nộp|số\s+tiền\s+nộp(?:\s+nsnn)?|tổng\s+cộng)"
    r"\s*[:\-]?\s*(-?[0-9][0-9.,\s]*(?:vnđ|vnd|đ|₫)?)",
    re.IGNORECASE,
)
# Dòng hàng hóa dịch vụ: "1 | Dịch vụ tư vấn thuế | Gói | 1 | 10.000.000 | 10.000.000" hoặc tách bằng tab / >=2 khoảng trắng
_LINE_ITEM_PIPE_RE = re.compile(
    r"^\s*(\d{1,3})\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*(-?[0-9.,]+)\s*\|\s*(-?[0-9.,]+)\s*\|\s*(-?[0-9.,]+)\s*$"
)
_LINE_ITEM_COLS_RE = re.compile(
    r"^\s*(\d{1,3})\s{2,}(.+?)\s{2,}(\S+)\s{2,}(-?[0-9.,]+)\s{2,}(-?[0-9.,]+)\s{2,}(-?[0-9.,]+)\s*$"
)


def critical_field_threshold() -> float:
    return float(os.getenv("OCR_CRITICAL_FIELD_THRESHOLD", "0.98"))


def other_field_threshold() -> float:
    return float(os.getenv("OCR_OTHER_FIELD_THRESHOLD", "0.95"))


def threshold_for_field(field_name: str) -> float:
    if field_name in CRITICAL_INVOICE_FIELDS:
        return critical_field_threshold()
    return other_field_threshold()


class OcrExtractedField(BaseModel):
    field_name: str
    raw_value: str | None
    normalized_value: str | None
    field_status: FieldStatus
    confidence: float | None = None
    extraction_method: Literal["ocr", "pdf_text"] = "ocr"
    source_anchor: dict[str, Any]


class OcrInvoiceParseResult(BaseModel):
    parser_name: str = OCR_PARSER_NAME
    parser_version: str = OCR_PARSER_VERSION
    document_type: Literal["tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice", "state_budget_payment", "tax_notice", "fee_receipt", "pit_withholding", "MIXED", "unknown"] = "unknown"
    fields: list[OcrExtractedField]
    findings: list[dict[str, Any]]

    def field(self, name: str) -> OcrExtractedField | None:
        return next((f for f in self.fields if f.field_name == name), None)

    @property
    def has_fields_needing_review(self) -> bool:
        return any(f.field_status in {"needs_review", "conflict"} for f in self.fields)


def _normalize_tax_id(raw: str | None) -> tuple[str | None, FieldStatus]:
    if raw is None:
        return None, "missing"
    cleaned = re.sub(r"[\s.]", "", raw.strip())
    if not cleaned:
        return None, "missing"
    if TAX_ID_RE.match(cleaned):
        return cleaned, "present"
    return None, "needs_review"


def _normalize_vn_decimal(raw: str | None, scale: int = 2) -> tuple[str | None, FieldStatus]:
    """Chuẩn hóa số tiền/số lượng tiếng Việt về Decimal chuẩn, làm tròn ROUND_HALF_UP."""
    if raw is None:
        return None, "missing"
    cleaned = re.sub(r"(?:vnd|vnđ|đ|₫|\s)", "", raw.strip(), flags=re.IGNORECASE)
    if not cleaned:
        return None, "missing"

    if "." in cleaned and "," in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "." in cleaned:
        parts = cleaned.split(".")
        unsigned0 = parts[0].lstrip("-")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and unsigned0.isdigit()):
            cleaned = "".join(parts)
    elif "," in cleaned:
        parts = cleaned.split(",")
        unsigned0 = parts[0].lstrip("-")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and unsigned0.isdigit()):
            cleaned = "".join(parts)
        else:
            cleaned = cleaned.replace(",", ".")

    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        return None, "needs_review"

    if not val.is_finite():
        return None, "needs_review"

    quant = Decimal("1").scaleb(-scale)
    rounded = val.quantize(quant, rounding=ROUND_HALF_UP)
    normalized = format(rounded.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    if normalized == "-0":
        normalized = "0"
    return normalized, "present"


def _normalize_currency(raw: str | None) -> tuple[str | None, FieldStatus]:
    if raw is None or not raw.strip():
        return None, "missing"
    up = unicodedata.normalize("NFC", raw).strip().upper()
    if up in {"VNĐ", "VND", "Đ", "₫"}:
        return "VND", "present"
    if re.fullmatch(r"[A-Z]{3}", up):
        return up, "present"
    return None, "needs_review"


def _normalize_vat_rate(raw: str | None) -> tuple[str | None, FieldStatus]:
    if raw is None or not raw.strip():
        return None, "missing"
    cleaned = " ".join(unicodedata.normalize("NFC", raw).strip().lower().split())
    if cleaned in {"không chịu thuế", "kct"}:
        return "KCT", "present"
    if cleaned == "kkknt":
        return "KKKNT", "present"
    m = re.fullmatch(r"(\d{1,2}(?:[.,]\d+)?)\s*%", cleaned)
    if m:
        num = m.group(1).replace(",", ".")
        return f"{num}%", "present"
    return None, "needs_review"


def _build_iso_date(year_s: str, month_s: str, day_s: str) -> tuple[str | None, FieldStatus]:
    try:
        parsed = date(int(year_s), int(month_s), int(day_s))
    except ValueError:
        return None, "needs_review"
    return parsed.isoformat(), "present"


def _extract_date_from_line(line: str) -> tuple[str, str | None, FieldStatus] | None:
    m_vn = _label_match(_VN_WORDS_DATE_RE, line)
    if m_vn:
        norm, status = _build_iso_date(m_vn.group(3), m_vn.group(2), m_vn.group(1))
        return m_vn.group(0).strip(), norm, status

    m_iso = _label_match(_ISO_DATE_RE, line)
    if m_iso:
        norm, status = _build_iso_date(m_iso.group(1), m_iso.group(2), m_iso.group(3))
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}", norm, status

    m_slash = _label_match(_SLASH_DATE_RE, line)
    if m_slash:
        norm, status = _build_iso_date(m_slash.group(3), m_slash.group(2), m_slash.group(1))
        return f"{m_slash.group(1)}/{m_slash.group(2)}/{m_slash.group(3)}", norm, status

    return None


def _clean_text_value(raw: str | None) -> str:
    if raw is None:
        return ""
    return " ".join(unicodedata.normalize("NFC", raw).split()).strip(" :-")


def _parse_line_item_row(line: str) -> dict[str, str] | None:
    m = _LINE_ITEM_PIPE_RE.match(line) or _LINE_ITEM_COLS_RE.match(line)
    if not m:
        return None
    idx_s, name_s, unit_s, qty_s, price_s, total_s = m.groups()
    qty_norm, qty_st = _normalize_vn_decimal(qty_s, scale=4)
    price_norm, price_st = _normalize_vn_decimal(price_s, scale=2)
    total_norm, total_st = _normalize_vn_decimal(total_s, scale=2)
    if "needs_review" in {qty_st, price_st, total_st}:
        return None
    return {
        "line_no": str(int(idx_s)),
        "name": _clean_text_value(name_s),
        "unit": _clean_text_value(unit_s),
        "quantity": qty_norm or "",
        "unit_price": price_norm or "",
        "amount": total_norm or "",
    }



_MONEY_TOKEN_RE = re.compile(r"^-?\d{1,3}(?:[.,]\d{3})+$|^-?\d+(?:[.,]\d+)?$")
_QTY_TOKEN_RE = re.compile(r"^-?\d+(?:[.,]\d+)?$")
_VAT_TOKEN_RE = re.compile(r"^(?:\d{1,2}(?:[.,]\d+)?\s*%|kct|kkknt)$", re.IGNORECASE)


def _parse_vertical_invoice_table(
    lines: list[tuple[str, float | None]], page_number: int
) -> tuple[list[tuple[str, dict[str, str], float | None, int, int]], list[tuple[str, str, int]]]:
    """Parse rows where PDF text extraction emits each visual table cell as a separate line.

    Only accepts a complete, ordered row (description, unit, quantity, unit price,
    amount, VAT rate, tax, gross). It never manufactures missing cells.
    """
    values = [raw.strip() for raw, _ in lines]
    parsed: list[tuple[str, dict[str, str], float | None, int, int]] = []
    consumed: set[int] = set()
    row_totals: list[tuple[str, str, int]] = []
    i = 0
    while i < len(values):
        if not re.fullmatch(r"\d{1,3}", values[i]):
            i += 1
            continue
        row_no = int(values[i])
        if row_no < 1:
            i += 1
            continue
        found = None
        # Find the unit cell, requiring all six following cells to have expected types.
        for unit_idx in range(i + 2, min(i + 10, len(values) - 6)):
            unit = values[unit_idx]
            if not unit or _QTY_TOKEN_RE.fullmatch(unit):
                continue
            qty, price, amount, vat, tax, gross = values[unit_idx + 1:unit_idx + 7]
            if (
                _QTY_TOKEN_RE.fullmatch(qty)
                and _MONEY_TOKEN_RE.fullmatch(price)
                and _MONEY_TOKEN_RE.fullmatch(amount)
                and _VAT_TOKEN_RE.fullmatch(vat)
                and _MONEY_TOKEN_RE.fullmatch(tax)
                and _MONEY_TOKEN_RE.fullmatch(gross)
            ):
                description = " ".join(x for x in values[i + 1:unit_idx] if x)
                if description and not re.search(r"(?:stt|đơn giá|thành tiền|thuế suất|tiền thuế)", description, re.I):
                    found = (unit_idx, description, unit, qty, price, amount, vat, tax, gross)
                    break
        if found is None:
            i += 1
            continue
        unit_idx, description, unit, qty, price, amount, vat, tax, gross = found
        qn, qs = _normalize_vn_decimal(qty, scale=4)
        pn, ps = _normalize_vn_decimal(price, scale=2)
        an, ass = _normalize_vn_decimal(amount, scale=2)
        tn, ts = _normalize_vn_decimal(tax, scale=2)
        gn, gs = _normalize_vn_decimal(gross, scale=2)
        vn, vs = _normalize_vat_rate(vat)
        if "needs_review" in {qs, ps, ass, ts, gs, vs} or None in {qn, pn, an, tn, gn, vn}:
            i += 1
            continue
        item = {
            "line_no": str(row_no), "name": _clean_text_value(description),
            "unit": _clean_text_value(unit), "quantity": qn or "",
            "unit_price": pn or "", "amount": an or "",
        }
        parsed.append(("\n".join(values[i:unit_idx + 7]), item, None, page_number, i + 1))
        row_totals.append((an, tn, gn))
        consumed.update(range(i, unit_idx + 7))
        i = unit_idx + 7

    # Fallback for common sales-invoice tables with six cells per row:
    # STT, description (possibly wrapped), unit, quantity, unit price, amount.
    # Keep the existing eight-cell VAT-aware parser above as the preferred path.
    six_cell_amounts: list[Decimal] = []
    for i, token in enumerate(values):
        if i in consumed or not re.fullmatch(r"\d{1,3}", token):
            continue
        row_no = int(token)
        if row_no < 1:
            continue
        for unit_idx in range(i + 2, min(i + 10, len(values) - 3)):
            cell_range = set(range(i, unit_idx + 4))
            if cell_range & consumed:
                continue
            unit = values[unit_idx]
            if not unit or _QTY_TOKEN_RE.fullmatch(unit):
                continue
            qty, price, amount = values[unit_idx + 1:unit_idx + 4]
            if not (
                _QTY_TOKEN_RE.fullmatch(qty)
                and _MONEY_TOKEN_RE.fullmatch(price)
                and _MONEY_TOKEN_RE.fullmatch(amount)
            ):
                continue
            description = " ".join(x for x in values[i + 1:unit_idx] if x)
            if not description or re.search(
                r"(?:stt|đơn giá|thành tiền|thuế suất|tiền thuế)", description, re.I
            ):
                continue
            qn, qs = _normalize_vn_decimal(qty, scale=4)
            pn, ps = _normalize_vn_decimal(price, scale=2)
            an, ass = _normalize_vn_decimal(amount, scale=2)
            if "needs_review" in {qs, ps, ass} or None in {qn, pn, an}:
                continue
            item = {
                "line_no": str(row_no), "name": _clean_text_value(description),
                "unit": _clean_text_value(unit), "quantity": qn or "",
                "unit_price": pn or "", "amount": an or "",
            }
            parsed.append(("\n".join(values[i:unit_idx + 4]), item, None, page_number, i + 1))
            six_cell_amounts.append(Decimal(an))
            consumed.update(cell_range)
            break

    # In a six-cell sales invoice with no explicit VAT/tax breakdown, accept a
    # trailing total only when it exactly equals the sum of parsed line amounts.
    if parsed and six_cell_amounts:
        has_tax_breakdown = bool(re.search(
            r"(?:thuế\s+suất|tiền\s+thuế|thuế\s+gtgt|cộng\s+tiền\s+hàng|"
            r"tổng\s+tiền\s+thanh\s+toán)", "\n".join(values), re.I
        ))
        if not has_tax_breakdown:
            last = max(consumed)
            trailing = [
                (idx, value) for idx, value in enumerate(values[last + 1:], start=last + 1)
                if _MONEY_TOKEN_RE.fullmatch(value)
            ]
            if trailing:
                idx, raw_total = trailing[-1]
                normalized_total, total_status = _normalize_vn_decimal(raw_total)
                expected_total = sum(six_cell_amounts, Decimal(0))
                if total_status == "present" and normalized_total is not None:
                    if Decimal(normalized_total) == expected_total:
                        row_totals.append((normalized_total, "0", normalized_total))
                        row_totals_summary = [("gross_total", normalized_total, idx + 1)]
                        # Return line items and verified gross total; do not invent net/tax.
                        return parsed, row_totals_summary

    # A trailing three-value summary is accepted only when it exactly reconciles
    # to the parsed line-item amounts/taxes/gross values.
    if parsed:
        last = max(consumed)
        summary: list[tuple[int, str]] = []
        for idx in range(last + 1, len(values)):
            token = values[idx]
            if re.search(r"số tiền viết bằng chữ|người mua hàng|người bán hàng|ký bởi", token, re.I):
                break
            if _MONEY_TOKEN_RE.fullmatch(token):
                summary.append((idx, token))
        if len(summary) >= 3:
            tail = summary[-3:]
            parsed_net = sum((Decimal(x[0]) for x in row_totals), Decimal(0))
            parsed_tax = sum((Decimal(x[1]) for x in row_totals), Decimal(0))
            parsed_gross = sum((Decimal(x[2]) for x in row_totals), Decimal(0))
            normalized = [_normalize_vn_decimal(x[1])[0] for x in tail]
            expected = [format(x.normalize(), "f") for x in (parsed_net, parsed_tax, parsed_gross)]
            if normalized == expected:
                row_totals_summary = [(normalized[0] or "", "net_total", tail[0][0] + 1),
                                      (normalized[1] or "", "tax_total", tail[1][0] + 1),
                                      (normalized[2] or "", "gross_total", tail[2][0] + 1)]
                # Return summary in a stable (field, value, line) form.
                return parsed, [(field, value, line) for value, field, line in row_totals_summary]
    return parsed, []


def _apply_confidence_gate(
    field_name: str,
    status: FieldStatus,
    confidence: float | None,
    anchor: dict[str, Any],
    extraction_method: Literal["ocr", "pdf_text"] = "ocr",
) -> tuple[FieldStatus, dict[str, Any]]:
    if extraction_method == "pdf_text":
        # PDF có sẵn lớp chữ đọc trực tiếp từ text-layer, không có điểm tin cậy OCR
        return status, {**anchor, "extraction_method": "pdf_text"}

    threshold = threshold_for_field(field_name)
    enriched_anchor = {
        **anchor,
        "confidence_threshold": threshold,
        "is_critical_field": field_name in CRITICAL_INVOICE_FIELDS,
    }
    if status != "present":
        return status, enriched_anchor
    if confidence is None:
        return "needs_review", {**enriched_anchor, "review_reason": "missing_confidence"}
    if confidence < threshold:
        return "needs_review", {**enriched_anchor, "review_reason": "below_confidence_threshold"}
    return "present", enriched_anchor



def ocr_document_findings(
    fields: list[OcrExtractedField],
    extraction_method: Literal["ocr", "pdf_text"] = "ocr",
    document_type: Literal[
        "tax_invoice",
        "sales_invoice",
        "adjustment_invoice",
        "replacement_invoice",
        "state_budget_payment",
        "tax_notice",
        "fee_receipt",
        "pit_withholding",
        "MIXED",
        "unknown",
    ] = "unknown",
) -> list[dict[str, Any]]:
    """Tạo danh sách kiểm tra chéo theo đúng loại chứng từ."""
    by_name = {f.field_name: f for f in fields}

    invoice_types = {
        "tax_invoice",
        "sales_invoice",
        "adjustment_invoice",
        "replacement_invoice",
    }

    is_invoice = document_type in invoice_types

    required_fields = (
        REQUIRED_RECEIPT_FIELDS
        if document_type == "fee_receipt"
        else REQUIRED_OCR_FIELDS
        if is_invoice
        else REQUIRED_NON_INVOICE_FIELDS.get(document_type, ())
    )

    # Không truy cập by_name[name] trực tiếp vì parser có thể không trả
    # về một trường bắt buộc.
    missing = [
        name
        for name in required_fields
        if name not in by_name or by_name[name].field_status in {"missing", "not_present"} or by_name[name].normalized_value is None
    ]

    low_conf = [
        f.field_name
        for f in fields
        if f.field_status == "needs_review"
    ]

    conflicts = [
        f.field_name
        for f in fields
        if f.field_status == "conflict"
    ]

    is_unidentified = document_type in {"unknown", "MIXED"}

    unidentified_reason = (
        "Phát hiện nhiều loại chứng từ trong cùng một tệp; cần tách trang hoặc Reviewer kiểm tra."
        if document_type == "MIXED"
        else "Không đủ dấu hiệu nhận diện; Requester cần xác nhận loại chứng từ."
        if document_type == "unknown"
        else None
    )

    findings: list[dict[str, Any]] = [
        {
            "rule_code": "document_type_identified",
            "status": "failed" if is_unidentified else "passed",
            "details": {
                "document_type": document_type,
                "blocking": is_unidentified,
                "reason": unidentified_reason,
            },
        },
        {
            "rule_code": "required_fields_present",
            "status": "passed" if not missing else "failed",
            "details": {
                "missing": missing,
                "extraction_method": extraction_method,
            },
        },
        {
            "rule_code": "ocr_field_confidence_thresholds",
            "status": "passed" if not low_conf else "failed",
            "details": {
                "needs_review_fields": low_conf,
                "critical_threshold": critical_field_threshold(),
                "other_threshold": other_field_threshold(),
                "extraction_method": extraction_method,
            },
        },
        {
            "rule_code": "no_field_conflicts",
            "status": "passed" if not conflicts else "failed",
            "details": {
                "conflicts": conflicts,
                "extraction_method": extraction_method,
            },
        },
    ]

    if is_invoice:
        buyer_tax = by_name.get("buyer_tax_id")
        buyer_name = by_name.get("buyer_name")
        if buyer_tax and buyer_tax.normalized_value and TAX_ID_RE.fullmatch(buyer_tax.normalized_value):
            missing_buyer = buyer_name is None or not buyer_name.normalized_value
            findings.append({"rule_code": "buyer_identity_complete", "status": "failed" if missing_buyer else "passed",
                             "details": {"missing": ["buyer_name"] if missing_buyer else [], "blocking": True}})
        items_field = by_name.get("line_items")
        if items_field and items_field.normalized_value and document_type != "adjustment_invoice":
            negative = []
            try:
                for item in json.loads(items_field.normalized_value):
                    quantity = Decimal(str(item.get("quantity")))
                    if quantity.is_finite() and quantity < 0:
                        negative.append(item.get("line_no"))
            except (ValueError, TypeError, InvalidOperation, AttributeError):
                pass  # Missing/unreadable item cells are not fabricated.
            findings.append({"rule_code": "line_quantity_non_negative", "status": "failed" if negative else "passed",
                             "details": {"line_numbers": negative, "blocking": True}})

    # Phép đối chiếu net + tax = gross chỉ có ý nghĩa với hóa đơn.
    if not is_invoice or document_type == "sales_invoice":
        findings.append(
            {
                "rule_code": "totals_consistent",
                "status": "skipped",
                "details": {
                    "reason": (
                        "Không áp dụng phép kiểm tra tổng tiền hóa đơn "
                        f"cho loại chứng từ {document_type}."
                    ),
                    "document_type": document_type,
                },
            }
        )
        return findings

    def _dec(name: str) -> Decimal | None:
        field = by_name.get(name)

        if (
            field is None
            or field.field_status not in {"present", "needs_review"}
            or field.normalized_value is None
        ):
            return None

        try:
            value = Decimal(field.normalized_value)
        except InvalidOperation:
            return None

        return value if value.is_finite() else None

    net = _dec("net_total")
    tax = _dec("tax_total")
    gross = _dec("gross_total")

    if None in (net, tax, gross):
        findings.append(
            {
                "rule_code": "totals_consistent",
                "status": "skipped",
                "details": {
                    "reason": (
                        "Thiếu tổng tiền hoặc thuế; "
                        "không suy ra giá trị thiếu (EXT 06)."
                    ),
                },
            }
        )
    else:
        findings.append(
            {
                "rule_code": "totals_consistent",
                "status": "passed" if net + tax == gross else "failed",
                "details": {
                    "net_total": str(net),
                    "tax_total": str(tax),
                    "gross_total": str(gross),
                },
            }
        )

    return findings

def _detect_document_type(text: str) -> str:
    # Dataset Generator taxonomy; only explicit document signals can assign a type.
    heading_type = classify_text(text).document_type
    # Reuse the same explicit heading matcher for receipts and PIT certificates.
    # Mixed documents must not be forced into a single receipt type.
    if heading_type in {DocumentType.MIXED, DocumentType.FEE_RECEIPT, DocumentType.PIT_WITHHOLDING,
                        DocumentType.ADJUSTMENT_INVOICE, DocumentType.REPLACEMENT_INVOICE, DocumentType.TAX_NOTICE,
                        DocumentType.STATE_BUDGET_PAYMENT, DocumentType.SALES_INVOICE}:
        return heading_type.value
    folded_heading = normalize_classification_text(text)
    if heading_type == DocumentType.TAX_INVOICE and any(phrase in folded_heading for phrase in ("hoa don gtgt", "hoa don gia tri gia tang", "vat invoice")):
        return "tax_invoice"
    normalized_text = unicodedata.normalize("NFC", text).lower()
    if re.search(r"biên\s+lai\s+(?:thu\s+tiền|thu\s+phí|thu\s+lệ\s+phí)", normalized_text):
        return "fee_receipt"
    if re.search(r"(?:hóa|hoá)\s+đơn\s+điều\s+chỉnh", normalized_text):
        return "adjustment_invoice"
    if re.search(r"(?:hóa|hoá)\s+đơn\s+thay\s+thế", normalized_text):
        return "replacement_invoice"
    if re.search(r"(?:chứng\s+từ\s+khấu\s+trừ\s+thuế\s+(?:thu\s+nhập\s+cá\s+nhân|tncn)|khấu\s+trừ\s+thuế\s+tncn)", normalized_text):
        return "pit_withholding"
    if re.search(r"(?:giấy\s+nộp\s+tiền\s+vào\s+ngân\s+sách\s+nhà\s+nước|chứng\s+từ\s+nộp\s+ngân\s+sách\s+nhà\s+nước|nộp\s+tiền\s+vào\s+nsnn)", normalized_text):
        return "state_budget_payment"
    if re.search(
        r"(?:thông\s+báo[\s\S]{0,160}(?:nộp\s+tiền\s+thuế|tiền\s+chậm\s+nộp|thuế|nghĩa\s+vụ\s+thuế|mã\s+số\s+thuế)|"
        r"(?:thuế|nghĩa\s+vụ\s+thuế)[\s\S]{0,160}thông\s+báo|thông\s+tin\s+nghĩa\s+vụ\s+thuế)",
        normalized_text,
    ):
        return "tax_notice"
    if re.search(r"(?:hóa|hoá)\s+đơn\s+(?:giá\s+trị\s+gia\s+tăng|gtgt)", normalized_text):
        return "tax_invoice"
    if re.search(r"(?:hóa|hoá)\s+đơn\s+bán\s+hàng", normalized_text):
        return "sales_invoice"
    # Some official invoice templates omit the literal "Hóa đơn GTGT" heading.
    # Require coherent invoice identifiers, seller/tax identity and payment totals.
    if (
        re.search(r"(?:mẫu\s+số|ký\s+hiệu(?:\s+hóa\s+đơn|\s+hđ)?)", normalized_text)
        and re.search(r"(?:đơn\s+vị\s+bán|người\s+bán)", normalized_text)
        and re.search(r"(?:mã\s+số\s+thuế|\bmst\b)", normalized_text)
        and re.search(r"(?:tổng\s+cộng\s+tiền\s+thanh\s+toán|tổng\s+tiền\s+thanh\s+toán)", normalized_text)
    ):
        return "tax_invoice"
    # Fallback for invoice templates whose seller label is omitted or OCR-split.
    # Require invoice number + issue date + tax ID + payment total together.
    if (
        _INVOICE_NUMBER_CANDIDATE_RE.search(normalized_text)
        and re.search(
            r"ng\u00e0y\s*(?:l\u1eadp\s*)?[:\-]?\s*\d{1,2}[/\-]\d{1,2}[/\-]\d{4}"
            r"|ng\u00e0y\s*\d{1,2}\s*th\u00e1ng\s*\d{1,2}\s*n\u0103m\s*\d{4}",
            normalized_text,
        )
        and re.search(r"(?:m\u00e3\s+s\u1ed1\s+thu\u1ebf|\bmst\b)", normalized_text)
        and re.search(
            r"(?:t\u1ed5ng\s+c\u1ed9ng|t\u1ed5ng\s+thanh\s+to\u00e1n|"
            r"t\u1ed5ng\s+ti\u1ec1n\s+thanh\s+to\u00e1n|s\u1ed1\s+ti\u1ec1n\s+ph\u1ea3i\s+n\u1ed9p)",
            normalized_text,
        )
    ):
        return "tax_invoice"
    return "unknown"


def _contains_distinct_page_documents(page_entries) -> bool:
    """Multiple explicit identifiers indicate separate documents, not continuation pages."""
    identities = set()
    known_page = False
    independent_receipt = False
    for _, rows in page_entries:
        text = "\n".join(line for line, _ in rows)
        document_type = _detect_document_type(text)
        heading = normalize_classification_text("\n".join(line for line, _ in rows[:12]))
        if document_type == "unknown":
            independent_receipt |= "bien nhan nop ho so khai thue" in heading
            continue
        known_page = True
        if document_type not in {"tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice"}:
            continue
        # Only use the explicit invoice number near the heading, not original references or totals.
        for line, _ in rows[:12]:
            folded = _fold_label(line).lower()
            if re.search(r"(?:hoa don goc|tham chieu|ma tai lieu)", folded):
                continue
            number = re.search(r"(?:^|[|;])\s*so(?:\s+hoa\s+don)?\s*[:.]?\s*(\d{1,8})(?![\d/])", folded)
            if number:
                identities.add((document_type, number.group(1)))
                break
    return len(identities) > 1 or (known_page and independent_receipt)


def _parse_line_stream(
    page_entries: list[tuple[int, list[tuple[str, float | None]]]],
    extraction_method: Literal["ocr", "pdf_text"],
) -> OcrInvoiceParseResult:
    all_text = "\n".join(raw for _, rows in page_entries for raw, _ in rows)
    page_types = {
        _detect_document_type("\n".join(raw for raw, _ in rows))
        for _, rows in page_entries
    }
    page_types.discard("unknown")
    if len(page_types) > 1 or _contains_distinct_page_documents(page_entries):
        document_type = "MIXED"
    elif len(page_types) == 1:
        document_type = next(iter(page_types))
    else:
        document_type = _detect_document_type(all_text)
    candidates: dict[str, list[tuple[str, str | None, FieldStatus, float | None, dict[str, Any]]]] = {
        name: [] for name in ALL_OCR_FIELDS
    }
    parsed_items: list[tuple[str, dict[str, str], float | None, int, int]] = []

    for page_number, line_items in page_entries:
        vertical_items, vertical_summary = _parse_vertical_invoice_table(line_items, page_number)
        parsed_items.extend(vertical_items)
        if vertical_items:
            candidates["line_items"].append((
                "\n".join(x[0] for x in vertical_items),
                json.dumps([x[1] for x in vertical_items], ensure_ascii=False),
                "present", None,
                {"page_number": page_number, "line_numbers": [x[4] for x in vertical_items],
                 "item_count": len(vertical_items), "layout": "vertical_cells", "label": "line_items"},
            ))
            for field_name, value, line_no in vertical_summary:
                candidates[field_name].append((value, value, "present", None,
                    {"page_number": page_number, "line_number": line_no,
                     "layout": "verified_vertical_table_summary", "label": field_name}))
        in_buyer_section = False
        explicit_invoice_numbers = []
        for line_no, (raw_line, line_conf) in enumerate(line_items, start=1):
            line = unicodedata.normalize("NFC", raw_line.strip())
            if not line:
                continue

            if _label_match(_BUYER_SECTION_RE, line):
                in_buyer_section = True

            anchor_base = {"page_number": page_number, "line_number": line_no}

            # Dòng hàng hóa / dịch vụ (line_items)
            item_obj = _parse_line_item_row(line)
            if item_obj is not None:
                parsed_items.append((raw_line.strip(), item_obj, line_conf, page_number, line_no))
                continue

            if document_type in {"tax_notice", "state_budget_payment", "pit_withholding"}:
                raw_reference = _extract_reference_code(line)
                if raw_reference and not (document_type == "tax_notice" and raw_reference.upper() == "01/NVT" and re.search(r"mã\s+thông\s+báo", line, re.I)):
                    candidates["reference_code"].append(
                        (raw_reference, raw_reference, "present", line_conf,
                         {**anchor_base, "label": "reference_code"})
                    )

            if document_type == "fee_receipt":
                m_receipt = _label_match(_RECEIPT_NUMBER_RE, line)
                if m_receipt:
                    raw_receipt = m_receipt.group(1).strip(" -/")
                    candidates["receipt_number"].append(
                        (raw_receipt, raw_receipt, "present", line_conf,
                         {**anchor_base, "label": "receipt_number"})
                    )

            m_form = _label_match(_INVOICE_FORM_RE, line)
            if document_type == "pit_withholding" and not m_form and line_no <= 12:
                m_form = _label_match(re.compile(r"\bmẫu(?:\s+chứng\s+từ)?\s*[:.]\s*([0-9]{1,2}/TNCN)\b", re.I), line)
            if m_form:
                raw_v = m_form.group(1).strip()
                val = raw_v.upper()
                candidates["invoice_form"].append((raw_v, val, "present", line_conf, {**anchor_base, "label": "invoice_form"}))

            m_series = _label_match(_INVOICE_SERIES_RE, line, m_form.end() if m_form else 0)
            if m_series:
                raw_v = m_series.group(1).strip()
                val = raw_v.upper()
                candidates["invoice_series"].append((raw_v, val, "present", line_conf, {**anchor_base, "label": "invoice_series"}))

            m_addr = _label_match(_ADDRESS_RE, line)
            inv_num_val = _extract_invoice_number(line, is_address_line=bool(m_addr))
            if extraction_method == "ocr" and document_type in {"tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice"}:
                folded = _fold_label(line).lower()
                if line_no <= 14 and not re.search(r"(?:hoa don goc|tham chieu|ma tai lieu)", folded):
                    for hit in re.finditer(r"\bso(?:\s+hoa\s+don|\s+hd)?\s*[:.]\s*(\d{1,8})(?![\d/])", folded):
                        if not re.search(r"(?:mau|ma|ho)\s*$", folded[:hit.start()]):
                            raw_v = hit.group(1)
                            explicit_invoice_numbers.append((raw_v, raw_v, "present", line_conf, {**anchor_base, "label":"invoice_number"}))
                # Weak body candidates must not override a missing header or invent a short number.
                inv_num_val = None
            if inv_num_val is not None:
                raw_v = inv_num_val
                candidates["invoice_number"].append((raw_v, raw_v, "present", line_conf, {**anchor_base, "label": "invoice_number"}))

            # Related invoice dates and payment deadlines are not issue dates.
            other_date = re.search(r"(?:ngày\s+hóa\s+đơn\s+gốc|hạn\s+nộp|ngày\s+đến\s+hạn)", line, re.I)
            date_hit = None if _SIGNATURE_DATE_RE.search(line) or other_date else _extract_date_from_line(line)
            if date_hit:
                raw_d, norm_d, status_d = date_hit
                candidates["issue_date"].append((raw_d, norm_d, status_d, line_conf, {**anchor_base, "label": "issue_date"}))

            m_curr = _label_match(_CURRENCY_RE, line)
            if m_curr:
                raw_c = m_curr.group(1).strip()
                norm_c, status_c = _normalize_currency(raw_c)
                candidates["currency"].append((raw_c, norm_c, status_c, line_conf, {**anchor_base, "label": "currency"}))

            m_mccqt = _label_match(_MCCQT_RE, line)
            if m_mccqt:
                raw_m = m_mccqt.group(1).strip()
                candidates["tax_authority_code"].append((raw_m, raw_m.upper(), "present", line_conf, {**anchor_base, "label": "mccqt"}))

            m_vat = _label_match(_VAT_RATE_RE, line) or _label_match(_TAX_TOTAL_WITH_RATE_RE, line)
            if m_vat:
                raw_vr = next((g for g in m_vat.groups() if g is not None), "").strip()
                norm_vr, status_vr = _normalize_vat_rate(raw_vr)
                candidates["vat_rate"].append((raw_vr, norm_vr, status_vr, line_conf, {**anchor_base, "label": "vat_rate"}))
            elif re.fullmatch(r"\d{1,2}(?:[.,]\d+)?\s*%", line):
                norm_vr, status_vr = _normalize_vat_rate(line)
                candidates["vat_rate"].append((line, norm_vr, status_vr, line_conf,
                                               {**anchor_base, "label": "vat_rate", "layout": "vertical_table_cell"}))

            # "Mã của cơ quan thuế" contains the substring "cơ quan thuế"; it is an authority code, not a seller name.
            m_seller = None if m_mccqt else _label_match(_SELLER_NAME_RE, line)
            if m_seller:
                raw_s = m_seller.group(1).strip()
                cleaned_seller = _clean_text_value(raw_s)
                if cleaned_seller:
                    candidates["seller_name"].append(
                        (raw_s, cleaned_seller, "present", line_conf, {**anchor_base, "label": "seller_name"})
                    )

            m_buyer = _label_match(_BUYER_NAME_RE, line)
            if m_buyer is None and extraction_method == "ocr":
                hit = _OCR_BUYER_NO_DELIMITER_RE.search(_fold_label(line))
                if hit:
                    m_buyer = _EvidenceMatch(hit, line)
            if m_buyer:
                raw_b = m_buyer.group(1).strip()
                cleaned_buyer = _clean_text_value(raw_b)
                if cleaned_buyer:
                    candidates["buyer_name"].append(
                        (raw_b, cleaned_buyer, "present", line_conf, {**anchor_base, "label": "buyer_name"})
                    )

            if m_addr:
                raw_a = m_addr.group(1).strip()
                cleaned_addr = _clean_text_value(raw_a)
                if cleaned_addr:
                    addr_target = "buyer_address" if in_buyer_section else "seller_address"
                    candidates[addr_target].append(
                        (raw_a, cleaned_addr, "present", line_conf, {**anchor_base, "label": addr_target})
                    )

            m_mst = _label_match(_TAX_ID_LABEL_RE, line)
            if m_mst:
                raw_mst = m_mst.group(1).strip()
                norm_mst, status_mst = _normalize_tax_id(raw_mst)
                target = "buyer_tax_id" if in_buyer_section else "seller_tax_id"
                candidates[target].append((raw_mst, norm_mst, status_mst, line_conf, {**anchor_base, "label": target}))

            if document_type == "pit_withholding":
                m_taxable = _label_match(_PIT_TAXABLE_INCOME_RE, line)
                if m_taxable:
                    raw_amount = m_taxable.group(1).strip()
                    normalized, status = _normalize_vn_decimal(raw_amount)
                    candidates["taxable_income"].append((raw_amount, normalized, status, line_conf,
                        {**anchor_base, "label": "taxable_income"}))

                m_withheld = _label_match(_PIT_TAX_WITHHELD_RE, line)
                if m_withheld:
                    raw_amount = m_withheld.group(1).strip()
                    normalized, status = _normalize_vn_decimal(raw_amount)
                    candidates["tax_withheld"].append((raw_amount, normalized, status, line_conf,
                        {**anchor_base, "label": "tax_withheld"}))

                # A line-ending withholding label followed by a standalone amount is
                # common in OCR. Do not borrow amounts from unrelated table rows.
                if not m_withheld and re.search(r"thuế\s+(?:tncn\s+)?(?:đã\s+)?khấu\s+trừ\s*:\s*$", line, re.I) and line_no < len(line_items):
                    next_raw, next_conf = line_items[line_no]
                    if re.fullmatch(r"\s*[0-9][0-9.,\s]*(?:vnđ|vnd|đ|₫)\s*", next_raw, re.I):
                        raw_amount = next_raw.strip()
                        normalized, status = _normalize_vn_decimal(raw_amount)
                        confidence = min(c for c in (line_conf, next_conf) if c is not None) if line_conf is not None or next_conf is not None else None
                        candidates["tax_withheld"].append((raw_amount, normalized, status, confidence,
                            {**anchor_base, "line_numbers": [line_no, line_no + 1], "label": "tax_withheld"}))

                m_period = _label_match(_PIT_INCOME_PERIOD_RE, line)
                if m_period:
                    raw_period = m_period.group(1).strip()
                    if raw_period:
                        candidates["income_period"].append((raw_period, _clean_text_value(raw_period),
                            "present", line_conf, {**anchor_base, "label": "income_period"}))

            # The generated GTGT adjustment/replacement PDF prints a numeric
            # grand total immediately before its explicit total-in-words label.
            # Extract the visible number, never derive VAT or invent a total.
            if (document_type in {"adjustment_invoice", "replacement_invoice"} and vertical_items
                    and re.match(r"^số\s+tiền\s+viết\s+bằng\s+chữ\s*:", line, re.I)
                    and line_no > 1 and not candidates["gross_total"]):
                previous_raw, previous_conf = line_items[line_no - 2]
                previous_amount = previous_raw.strip()
                if _MONEY_TOKEN_RE.fullmatch(previous_amount):
                    amount, amount_status = _normalize_vn_decimal(previous_amount)
                    if amount is not None:
                        conf = min(c for c in (previous_conf, line_conf) if c is not None) if previous_conf is not None or line_conf is not None else None
                        candidates["gross_total"].append((previous_amount, amount, amount_status, conf,
                            {"page_number": page_number, "line_number": line_no - 1,
                             "line_numbers": [line_no - 1, line_no], "layout": "printed_total_before_amount_in_words", "label": "gross_total"}))

            m_gross = _label_match(_GROSS_TOTAL_RE, line)
            if m_gross:
                raw_g = m_gross.group(1).strip()
                norm_g, status_g = _normalize_vn_decimal(raw_g)
                candidates["gross_total"].append((raw_g, norm_g, status_g, line_conf, {**anchor_base, "label": "gross_total"}))
            else:
                m_net = _label_match(_NET_TOTAL_RE, line)
                if m_net:
                    raw_n = m_net.group(1).strip()
                    norm_n, status_n = _normalize_vn_decimal(raw_n)
                    candidates["net_total"].append((raw_n, norm_n, status_n, line_conf, {**anchor_base, "label": "net_total"}))

                m_tax = _label_match(_TAX_TOTAL_RE, line)
                if m_tax:
                    raw_t = m_tax.group(1).strip()
                    norm_t, status_t = _normalize_vn_decimal(raw_t)
                    candidates["tax_total"].append((raw_t, norm_t, status_t, line_conf, {**anchor_base, "label": "tax_total"}))

        candidates["invoice_number"].extend(explicit_invoice_numbers)

    if parsed_items:
        raw_joined = "\n".join(x[0] for x in parsed_items)
        norm_json = json.dumps([x[1] for x in parsed_items], ensure_ascii=False)
        confs = [x[2] for x in parsed_items if x[2] is not None]
        min_conf = min(confs) if confs else None
        candidates["line_items"].append(
            (
                raw_joined,
                norm_json,
                "present",
                min_conf,
                {
                    "page_number": parsed_items[0][3],
                    "line_number": parsed_items[0][4],
                    "line_numbers": [x[4] for x in parsed_items],
                    "item_count": len(parsed_items),
                    "label": "line_items",
                },
            )
        )

    resolved_fields: list[OcrExtractedField] = []
    pit_not_applicable = {"receipt_number", "invoice_number", "vat_rate", "net_total", "tax_total", "gross_total", "tax_authority_code", "line_items"}
    for name in ALL_OCR_FIELDS:
        if document_type == "pit_withholding" and name in pit_not_applicable:
            # These invoice-only values must not duplicate withholding evidence or trigger false warnings.
            resolved_fields.append(OcrExtractedField(field_name=name, raw_value=None, normalized_value=None,
                field_status="not_present", confidence=None, extraction_method=extraction_method,
                source_anchor={"page_number": 1, "reason": "not_applicable_for_document_type"}))
            continue
        hits = candidates[name]
        if not hits:
            resolved_fields.append(
                OcrExtractedField(
                    field_name=name,
                    raw_value=None,
                    normalized_value=None,
                    field_status="missing",
                    confidence=None,
                    extraction_method=extraction_method,
                    source_anchor={
                        "page_number": 1,
                        "reason": f"not_found_in_{extraction_method}_text",
                        "confidence_threshold": threshold_for_field(name),
                    },
                )
            )
            continue

        distinct_norms = {h[1] for h in hits if h[1] is not None}
        if len(distinct_norms) > 1:
            resolved_fields.append(
                OcrExtractedField(
                    field_name=name,
                    raw_value=" | ".join(dict.fromkeys(h[0] for h in hits)),
                    normalized_value=None,
                    field_status="conflict",
                    confidence=hits[0][3],
                    extraction_method=extraction_method,
                    source_anchor={
                        **hits[0][4],
                        "conflict_count": len(distinct_norms),
                        "confidence_threshold": threshold_for_field(name),
                    },
                )
            )
            continue

        raw_val, norm_val, base_status, conf, anchor = hits[0]
        final_status, final_anchor = _apply_confidence_gate(
            name, base_status, conf, anchor, extraction_method=extraction_method
        )
        resolved_fields.append(
            OcrExtractedField(
                field_name=name,
                raw_value=raw_val,
                normalized_value=norm_val,
                field_status=final_status,
                confidence=conf,
                extraction_method=extraction_method,
                source_anchor=final_anchor,
            )
        )

    # Infer invoice type from extracted structure when the document
    # detector cannot recognize an explicit invoice heading.
    if document_type == "unknown":
        field_map = {f.field_name: f for f in resolved_fields}

        def has_value(name: str) -> bool:
            field = field_map.get(name)
            return bool(field and field.normalized_value is not None)

        has_complete_totals = all(
            has_value(name)
            for name in ("net_total", "tax_total", "gross_total")
        )

        invoice_number = field_map.get("invoice_number")
        has_invoice_number = bool(
            invoice_number
            and (
                invoice_number.normalized_value is not None
                or invoice_number.field_status == "conflict"
            )
        )

        has_vat_marker = bool(
            re.search(r"\bGTGT\b|\bVAT\b|thu[e\u1ebf]", all_text, re.IGNORECASE)
        )

        has_invoice_structure = (
            has_complete_totals
            and (
                (
                    has_invoice_number
                    and has_vat_marker
                )
                or (
                    has_value("seller_tax_id")
                    and has_value("line_items")
                )
                or (
                    has_invoice_number
                    and has_value("issue_date")
                    and has_value("seller_tax_id")
                )
            )
        )

        if has_invoice_structure:
            document_type = "tax_invoice"

    findings = ocr_document_findings(
        resolved_fields, extraction_method=extraction_method, document_type=document_type
    )
    return OcrInvoiceParseResult(document_type=document_type, fields=resolved_fields, findings=findings)


def parse_invoice_ocr_results(pages: list[OcrPageResult]) -> OcrInvoiceParseResult:
    """Bóc tách các trường hóa đơn từ kết quả OCR (`extraction_method='ocr'`)."""
    entries: list[tuple[int, list[tuple[str, float | None]]]] = []
    for page in pages:
        if not page.has_text:
            continue
        lines = (
            page.lines
            if page.lines
            else [(ln.strip(), page.confidence) for ln in page.text.splitlines() if ln.strip()]
        )
        entries.append((page.page_number, lines))
    token = _OCR_LABEL_FALLBACK.set(True)
    try:
        return _parse_line_stream(entries, extraction_method="ocr")
    finally:
        _OCR_LABEL_FALLBACK.reset(token)


def _split_pdf_text_layer(text: str) -> list[str]:
    """Split flattened PDF text on explicit cell delimiters without inventing data."""
    if "\n" in text:
        return [line.strip() for line in text.splitlines() if line.strip()]
    if "|" in text:
        return [part.strip() for part in text.split("|") if part.strip()]
    return [text.strip()] if text.strip() else []


def parse_invoice_pdf_text_results(pages: Sequence[Any]) -> OcrInvoiceParseResult:
    """Bóc tách các trường hóa đơn từ lớp chữ sẵn có của PDF (`extraction_method='pdf_text'`)."""
    entries: list[tuple[int, list[tuple[str, float | None]]]] = []
    for page in pages:
        if not page.has_text_layer or not page.text.strip():
            continue
        lines = [(line, None) for line in _split_pdf_text_layer(page.text)]
        entries.append((page.page_number, lines))
    return _parse_line_stream(entries, extraction_method="pdf_text")
