"""Kiểm tra kiểu dữ liệu khi Reviewer sửa một trường (G4T-103).

Chặn ngay lúc lưu những giá trị sai kiểu (ngày không phải ngày, số tiền không phải số, MST sai dạng) và đưa giá
trị về đúng dạng chuẩn mà bộ trích xuất dùng (ngày YYYY-MM-DD, số thập phân dấu chấm), để G4T-29/G4T-30 kiểm tra
lại quy tắc nghiệp vụ trên cùng một dạng. Quy tắc nghiệp vụ (ngày không ở tương lai, tổng tiền khớp, ...) vẫn do
G4T-29/G4T-30 kiểm tra sau khi lưu, không lặp lại ở đây.

Kiểu của trường lấy từ khai báo của parser XML (`xml_parser.TCT_HDON_V1`), cùng tên trường cho mọi nguồn.
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from .field_validation import INVOICE_NUMBER_RE, INVOICE_SERIES_RE, PERSONAL_ID_RE, TAX_ID_RE
from .xml_parser import TCT_HDON_V1

_KINDS: dict[str, str] = {spec.name: spec.kind for spec in TCT_HDON_V1.fields}
_BREAKDOWN_KINDS: dict[str, str] = {name: kind for name, _, kind in TCT_HDON_V1.tax_breakdown_fields}
_BREAKDOWN_RE = re.compile(r"^tax_breakdown\[\d+\]\.(?P<name>\w+)$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VN_DATE_RE = re.compile(r"^(?P<d>\d{1,2})[/.-](?P<m>\d{1,2})[/.-](?P<y>\d{4})$")
_PLAIN_NUMBER_RE = re.compile(r"^\d+(\.\d+)?$")
_VN_NUMBER_RE = re.compile(r"^\d{1,3}(\.\d{3})+(,\d+)?$|^\d+,\d+$")  # 1.234.567,5 hoặc 1234,5
_EN_NUMBER_RE = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")           # 1,234,567.5


class InvalidValue(Exception):
    def __init__(self, field_name: str, expected: str):
        super().__init__(field_name, expected)
        self.field_name, self.expected = field_name, expected


def field_kind(field_name: str) -> str:
    """decimal | date | tax_id | code | text."""
    if field_name in _KINDS:
        return _KINDS[field_name]
    match = _BREAKDOWN_RE.match(field_name)
    if match and match["name"] in _BREAKDOWN_KINDS:
        return _BREAKDOWN_KINDS[match["name"]]
    if field_name.endswith("_tax_id"):
        return "tax_id"
    if field_name.endswith("_date"):
        return "date"
    if field_name.endswith(("_amount", "_total")):
        return "decimal"
    return "text"


def _decimal(field_name: str, value: str) -> str:
    compact = value.replace(" ", "")
    if _PLAIN_NUMBER_RE.match(compact):
        text = compact
    elif _VN_NUMBER_RE.match(compact):
        text = compact.replace(".", "").replace(",", ".")
    elif _EN_NUMBER_RE.match(compact):
        text = compact.replace(",", "")
    else:
        raise InvalidValue(field_name, "số không âm, ví dụ 1250000 hoặc 1.250.000")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise InvalidValue(field_name, "số không âm, ví dụ 1250000 hoặc 1.250.000") from None
    return str(amount)


def _date(field_name: str, value: str) -> str:
    try:
        if _ISO_DATE_RE.match(value):
            return date.fromisoformat(value).isoformat()
        match = _VN_DATE_RE.match(value)
        if match:  # Reviewer nhập tay theo thói quen Việt Nam: ngày/tháng/năm
            return date(int(match["y"]), int(match["m"]), int(match["d"])).isoformat()
    except ValueError:
        pass
    raise InvalidValue(field_name, "ngày hợp lệ dạng YYYY-MM-DD hoặc DD/MM/YYYY")


def normalize_correction(field_name: str, value: str, *, document_type: str | None = None) -> str:
    """Giá trị Reviewer nhập → dạng chuẩn để lưu. Sai kiểu thì ném `InvalidValue`."""
    value = value.strip()
    if not value:
        raise InvalidValue(field_name, "không để trống; muốn bỏ lần sửa thì gửi value = null")
    kind = field_kind(field_name)
    if kind == "decimal":
        return _decimal(field_name, value)
    if kind == "date":
        return _date(field_name, value)
    if kind == "tax_id":
        compact = value.replace(" ", "")
        if TAX_ID_RE.match(compact) or PERSONAL_ID_RE.match(compact):
            return compact
        raise InvalidValue(field_name, "MST 10 số, 10 số kèm 3 số chi nhánh (0123456789-001) hoặc 12 số")
    if field_name in ("invoice_number", "related_invoice_number"):
        if INVOICE_NUMBER_RE.match(value):
            return value
        raise InvalidValue(field_name, "số hóa đơn từ 1 đến 8 chữ số")
    if field_name in ("invoice_series", "related_invoice_series"):
        upper = value.upper()
        # The canonical field is reused for receipt/certificate identifiers; only invoice types use the HDon pattern.
        if field_name == "invoice_series" and document_type in {
            "pit_withholding", "fee_receipt", "state_budget_payment", "tax_notice",
        }:
            if re.fullmatch(r"[A-Z0-9][A-Z0-9./-]{1,19}", upper):
                return upper
            raise InvalidValue(field_name, "Ký hiệu chứng từ gồm chữ, số, dấu chấm, gạch nối hoặc gạch chéo")
        if INVOICE_SERIES_RE.match(upper):
            return upper
        raise InvalidValue(field_name, "ký hiệu hóa đơn dạng 1C26TAA hoặc C26TAA")
    return value
