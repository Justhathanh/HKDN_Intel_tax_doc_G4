"""Kiểm tra từng trường sau khi trích xuất (G4T-29, ST15 Field-level Validation).

Module này chỉ đọc giá trị đã trích xuất và ghi kết quả kiểm tra vào `field_validations`; KHÔNG sửa
`extracted_fields` (giữ nguyên giá trị gốc). Workflow review (G4T-98) chỉ đọc kết quả ở đây để định tuyến.

Mỗi kết quả gồm: trường (qua `extracted_field_id`), mã quy tắc, đạt hay không, mức độ và thông báo.
Mức độ dùng chính cột `status` đã có, không cần migration:

- `passed`: đạt.
- `warning`: cảnh báo, cần người xem nhưng không chặn (ví dụ OCR có độ tin cậy thấp).
- `failed`: lỗi chặn, chứng từ không được đi tiếp khi chưa sửa.

Trường không bắt buộc mà không có trong chứng từ (`not_present`) thì không có gì để kiểm tra, không sinh kết quả.
Hàm kiểm tra dùng được cho mọi nguồn trích xuất (XML, lớp chữ PDF, OCR) miễn là trường mang tên chuẩn
(`seller_tax_id`, `invoice_number`, ...), giống tên trong `xml_parser.TCT_HDON_V1`.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Literal, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from .domain_models import ExtractedField, ExtractionRun, FieldValidation

CheckStatus = Literal["passed", "warning", "failed"]

VN_TZ = timezone(timedelta(hours=7), "Asia/Ho_Chi_Minh")  # Việt Nam không đổi giờ theo mùa

# MST doanh nghiệp: 10 số, hoặc 10 số + "-" + 3 số chi nhánh. Số định danh cá nhân 12 số (hộ kinh doanh, cá nhân)
# parser vẫn đọc được nhưng AC của G4T-29 chưa nhắc tới, nên tạm để mức cảnh báo cho người xem.
TAX_ID_RE = re.compile(r"^\d{10}(-\d{3})?$")
PERSONAL_ID_RE = re.compile(r"^\d{12}$")
# Số hóa đơn: số tự nhiên, tối đa 8 chữ số, giữ số 0 ở đầu (Nghị định 123/2020, Thông tư 78/2021).
INVOICE_NUMBER_RE = re.compile(r"^\d{1,8}$")
# Ký hiệu hóa đơn: 1 số ký hiệu mẫu (có thể có) + C/K + 2 số năm + 1 chữ loại hóa đơn + 2 ký tự do người bán đặt.
INVOICE_SERIES_RE = re.compile(r"^(?P<form>\d)?[CK](?P<year>\d{2})[TDLMNBGHX][A-Z0-9]{2}$")

TAX_ID_FIELDS = ("seller_tax_id", "buyer_tax_id")
AMOUNT_FIELDS = (
    "net_total",
    "tax_total",
    "gross_total",
    "taxable_income",
    "tax_withheld",
)
REQUIRED_FIELDS = frozenset({"seller_tax_id", "invoice_number", "invoice_series", "issue_date", "gross_total"})
REQUIRED_RECEIPT_FIELDS = frozenset({"receipt_number", "issue_date", "seller_name", "gross_total"})
INVOICE_VALIDATED_FIELDS = frozenset({"invoice_number", "invoice_series", "issue_date"})


class FieldLike(Protocol):
    """Giao diện tối thiểu: dùng được cả `xml_parser.ExtractedField` lẫn bản ghi `domain_models.ExtractedField`."""

    field_name: str
    raw_value: str | None
    normalized_value: str | None
    field_status: str


@dataclass(frozen=True)
class FieldCheck:
    field_name: str
    rule_code: str
    status: CheckStatus
    message: str
    expected_value: str | None = None
    actual_value: str | None = None

    @property
    def blocking(self) -> bool:
        return self.status == "failed"


def today_vn() -> date:
    return datetime.now(VN_TZ).date()


def _is_amount_field(name: str) -> bool:
    return name in AMOUNT_FIELDS or (
        name.startswith("tax_breakdown[") and name.endswith((".net_amount", ".tax_amount")))


def _presence(field: FieldLike, required_fields: frozenset[str] = REQUIRED_FIELDS) -> FieldCheck | None:
    """Thiếu, trùng hoặc đọc chưa chắc: kết luận ngay, không chạy quy tắc định dạng trên giá trị không có."""
    name = field.field_name
    if field.field_status in ("missing", "not_present") or (field.raw_value is None and field.normalized_value is None):
        if name in required_fields:
            return FieldCheck(name, "required_present", "failed", "Thiếu trường bắt buộc.", expected_value="có giá trị")
        return None  # không bắt buộc và không có: không có gì để kiểm tra
    if field.field_status == "conflict":
        return FieldCheck(name, "no_conflict", "failed", "Trường xuất hiện nhiều lần với giá trị khác nhau.",
                          actual_value=field.raw_value)
    return None


def _check_tax_id(field: FieldLike) -> FieldCheck:
    value = (field.normalized_value or field.raw_value or "").replace(" ", "")
    if TAX_ID_RE.match(value):
        return FieldCheck(field.field_name, "tax_id_format", "passed", "MST đúng định dạng.", actual_value=value)
    if PERSONAL_ID_RE.match(value):
        return FieldCheck(field.field_name, "tax_id_format", "warning",
                          "Mã 12 số (số định danh cá nhân), cần người xem xác nhận.", actual_value=value)
    return FieldCheck(field.field_name, "tax_id_format", "failed",
                      "MST phải gồm 10 số, hoặc 10 số kèm 3 số chi nhánh (dạng 0123456789-001).",
                      expected_value="10 số hoặc 10-3 số", actual_value=field.raw_value)


def _check_invoice_number(field: FieldLike) -> FieldCheck:
    value = (field.normalized_value or field.raw_value or "").strip()
    if INVOICE_NUMBER_RE.match(value):
        return FieldCheck(field.field_name, "invoice_number_format", "passed", "Số hóa đơn đúng định dạng.",
                          actual_value=value)
    return FieldCheck(field.field_name, "invoice_number_format", "failed",
                      "Số hóa đơn phải là số, tối đa 8 chữ số.", expected_value="1 đến 8 chữ số",
                      actual_value=field.raw_value)


def _check_invoice_series(field: FieldLike, issue_date: date | None) -> FieldCheck:
    value = (field.normalized_value or field.raw_value or "").strip().upper()
    match = INVOICE_SERIES_RE.match(value)
    if not match:
        return FieldCheck(field.field_name, "invoice_series_format", "failed",
                          "Ký hiệu hóa đơn không đúng dạng, ví dụ đúng: 1C26TAA hoặc C26TAA.",
                          expected_value="[số mẫu]C/K + 2 số năm + loại + 2 ký tự", actual_value=field.raw_value)
    if issue_date is not None and int(match["year"]) != issue_date.year % 100:
        return FieldCheck(field.field_name, "invoice_series_year", "warning",
                          "Năm trong ký hiệu khác năm của ngày lập, cần người xem.",
                          expected_value=f"{issue_date.year % 100:02d}", actual_value=match["year"])
    return FieldCheck(field.field_name, "invoice_series_format", "passed", "Ký hiệu hóa đơn đúng định dạng.",
                      actual_value=value)


def _parse_date(field: FieldLike) -> date | None:
    try:
        return date.fromisoformat((field.normalized_value or "")[:10])
    except ValueError:
        return None


def _check_issue_date(field: FieldLike, today: date) -> FieldCheck:
    parsed = _parse_date(field)
    if parsed is None:
        return FieldCheck(field.field_name, "issue_date_valid", "failed",
                          "Ngày lập không đọc được thành ngày hợp lệ (cần dạng YYYY-MM-DD).",
                          expected_value="YYYY-MM-DD", actual_value=field.raw_value)
    if parsed > today:
        return FieldCheck(field.field_name, "issue_date_not_future", "failed", "Ngày lập sau ngày hiện tại.",
                          expected_value=f"<= {today.isoformat()}", actual_value=parsed.isoformat())
    return FieldCheck(field.field_name, "issue_date_valid", "passed", "Ngày lập hợp lệ.",
                      actual_value=parsed.isoformat())


def _check_amount(field: FieldLike, *, allow_signed: bool = False) -> FieldCheck:
    try:
        amount = Decimal(field.normalized_value) if field.normalized_value is not None else None
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite():
        return FieldCheck(field.field_name, "amount_valid", "failed", "Số tiền không phải số hợp lệ.",
                          expected_value="số, dấu chấm thập phân", actual_value=field.raw_value)
    if amount < 0 and not allow_signed:
        return FieldCheck(field.field_name, "amount_non_negative", "failed", "Số tiền âm.",
                          expected_value=">= 0", actual_value=str(amount))
    return FieldCheck(field.field_name, "amount_valid", "passed", "Số tiền hợp lệ.", actual_value=str(amount))


def _check_confidence(field: FieldLike) -> FieldCheck | None:
    """Trường OCR bị bộ trích xuất đánh `needs_review` (độ tin cậy dưới ngưỡng): cảnh báo, không tự duyệt."""
    if getattr(field, "extraction_method", None) == "ocr" and field.field_status == "needs_review":
        return FieldCheck(field.field_name, "confidence_threshold", "warning",
                          "Độ tin cậy OCR dưới ngưỡng, cần người xem.", actual_value=field.raw_value)
    return None


SUPPORTED_VAT_RATES = frozenset({"0", "5", "8", "10", "KCT", "KKKNT"})


def _check_vat_rate(field: FieldLike) -> FieldCheck:
    value = (field.normalized_value or field.raw_value or "").strip().upper().rstrip("%")
    try:
        number = Decimal(value.replace(",", "."))
        if number.is_finite():
            value = format(number.normalize(), "f")
    except InvalidOperation:
        pass
    if value in SUPPORTED_VAT_RATES:
        return FieldCheck(field.field_name, "vat_rate_supported", "passed", "Thuế suất nằm trong dải hỗ trợ.", actual_value=value)
    return FieldCheck(field.field_name, "vat_rate_supported", "failed", "Thuế suất ngoài dải hỗ trợ, cần kiểm tra bản gốc.", expected_value="0%, 5%, 8%, 10%, KCT, KKKNT", actual_value=value)


def validate_fields(
    fields: Iterable[FieldLike],
    today: date | None = None,
    document_type: str | None = None,
) -> list[FieldCheck]:
    """Chạy quy tắc theo loại chứng từ; không áp bộ trường hóa đơn lên biên lai."""
    today = today or today_vn()
    fields = list(fields)
    by_name = {f.field_name: f for f in fields}
    if document_type is None:
        document_type = "fee_receipt" if any(
            f.field_name == "receipt_number" and f.field_status not in ("missing", "not_present")
            for f in fields
        ) else "invoice"
    invoice_types = {"tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice", "invoice"}
    is_invoice = document_type in invoice_types
    required_fields = (
        REQUIRED_RECEIPT_FIELDS if document_type == "fee_receipt"
        else REQUIRED_FIELDS if is_invoice
        else frozenset()
    )
    buyer_tax = by_name.get("buyer_tax_id")
    if is_invoice and buyer_tax and buyer_tax.normalized_value and TAX_ID_RE.fullmatch(buyer_tax.normalized_value):
        required_fields = required_fields | {"buyer_name"}
    issue = by_name.get("issue_date")
    issue_date = _parse_date(issue) if issue is not None else None

    checks: list[FieldCheck] = []
    for name in sorted(required_fields - by_name.keys()):
        # Bộ trích xuất không trả trường bắt buộc nào đó: vẫn phải báo, nhưng không có extracted_field để gắn.
        checks.append(FieldCheck(name, "required_present", "failed", "Thiếu trường bắt buộc.",
                                 expected_value="có giá trị"))

    for field in fields:
        name = field.field_name
        if not (
            name in TAX_ID_FIELDS
            or name in required_fields
            or (is_invoice and name in INVOICE_VALIDATED_FIELDS)
            or _is_amount_field(name)
            or name == "vat_rate"
            or (name.startswith("tax_breakdown[") and name.endswith(".rate"))
        ):
            continue  # trường khác (page_text, địa chỉ, ...) chưa có quy tắc ở G4T-29
        early = _presence(field, required_fields)
        if early is not None:
            checks.append(early)
            continue
        if field.raw_value is None and field.normalized_value is None:
            continue
        low_conf = _check_confidence(field)
        if low_conf is not None:
            checks.append(low_conf)
        if name in TAX_ID_FIELDS:
            checks.append(_check_tax_id(field))
        elif is_invoice and name == "invoice_number":
            checks.append(_check_invoice_number(field))
        elif is_invoice and name == "invoice_series":
            checks.append(_check_invoice_series(field, issue_date))
        elif name == "issue_date":
            checks.append(_check_issue_date(field, today))
        elif name == "vat_rate" or (name.startswith("tax_breakdown[") and name.endswith(".rate")):
            checks.append(_check_vat_rate(field))
        elif _is_amount_field(name):
            checks.append(_check_amount(field, allow_signed=document_type == "adjustment_invoice" and name in {"net_total", "tax_total", "gross_total"}))
    return checks


def has_blocking(checks: Iterable[FieldCheck]) -> bool:
    return any(c.blocking for c in checks)


def save_field_validations(db: Session, run: ExtractionRun, today: date | None = None) -> list[FieldValidation]:
    """Kiểm tra các trường của một lần trích xuất và lưu vào `field_validations` (cùng transaction của worker).

    Kết quả "thiếu trường bắt buộc" mà bộ trích xuất không trả về thì không có `extracted_field_id` để gắn;
    trường hợp này (hiếm, parser XML luôn trả đủ tên trường) chỉ có trong giá trị trả về của `validate_fields`.
    """
    fields = db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)).all()
    by_name = {f.field_name: f for f in fields}
    rows = []
    for check in validate_fields(fields, today=today, document_type=(run.metadata_json or {}).get("document_type")):
        field = by_name.get(check.field_name)
        if field is None:
            continue
        row = FieldValidation(extracted_field_id=field.id, rule_code=check.rule_code, status=check.status,
                              message=check.message, expected_value=check.expected_value,
                              actual_value=check.actual_value)
        db.add(row)
        rows.append(row)
    db.flush()
    return rows
