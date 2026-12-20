"""Kiểm tra tính nhất quán của cả chứng từ (G4T-30, ST16 Whole-document Validation).

Tách riêng khỏi kiểm tra từng trường (G4T-29) và khỏi workflow (G4T-98): một chứng từ có thể có mọi trường
đều hợp lệ mà vẫn sai ở mức tài liệu (ví dụ tổng tiền không khớp). Các quy tắc ở đây không đổi
`field_status` của trường nào. G4T-98 chỉ đọc kết quả (`document_verdict`) để định tuyến queue.

Sprint 4 chỉ kiểm tra hóa đơn XML. Chứng từ PDF / ảnh được ghi một kết quả `not_checked`
(chưa kiểm tra, KHÔNG coi là đạt); kiểm tra dựa trên OCR chuyển Sprint 5.

Mỗi kết quả: `rule_code`, `status` (passed | failed | skipped | not_checked) và `details`, trong đó
`details.blocking` cho biết kiểm tra này có chặn chứng từ khi không đạt hay không. Khi lưu, `details` còn mang
`extraction_run_id` và `job_id` để biết kết quả thuộc lần trích xuất nào.
"""
from decimal import Decimal, InvalidOperation
from typing import Iterable, Literal

from .xml_parser import XmlParseResult

FindingStatus = Literal["passed", "failed", "skipped", "not_checked"]
Verdict = Literal["passed", "failed", "not_checked"]

# Chính sách làm tròn chung: lệch tối đa bao nhiêu vẫn coi là khớp. VND không có đơn vị lẻ nên cho lệch 1 đồng;
# ngoại tệ cho lệch 0,01 (một xu). Mọi phép tính dùng Decimal, không dùng float.
ROUNDING_TOLERANCE: dict[str, Decimal] = {"VND": Decimal("1")}
DEFAULT_TOLERANCE = Decimal("0.01")

NOT_CHECKED_RULE = "whole_document_checks"


def tolerance_for(currency: str | None) -> Decimal:
    return ROUNDING_TOLERANCE.get((currency or "VND").upper(), DEFAULT_TOLERANCE)


def amounts_match(left: Decimal, right: Decimal, tolerance: Decimal) -> bool:
    return abs(left - right) <= tolerance


def _decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _finding(rule_code: str, status: FindingStatus, details: dict, blocking: bool = True) -> dict:
    return {"rule_code": rule_code, "status": status, "details": {**details, "blocking": blocking}}


def document_findings(result: XmlParseResult) -> list[dict]:
    """Chạy mọi kiểm tra mức tài liệu trên kết quả parse XML. Không sửa giá trị nào."""
    by_name = {f.field_name: f for f in result.fields}
    findings = [
        _finding("required_fields_present", "passed" if not result.schema_check.missing_required else "failed",
                 {"missing": result.schema_check.missing_required}),
        _finding("no_field_conflicts", "passed" if not result.schema_check.conflicts else "failed",
                 {"conflicts": result.schema_check.conflicts}),
    ]

    currency = by_name["currency"].normalized_value if "currency" in by_name else None
    tolerance = tolerance_for(currency)

    # EXT 07: tiền trước thuế + tiền thuế = tổng thanh toán, cho phép lệch trong mức làm tròn.
    net, tax, gross = (_decimal(by_name[n].normalized_value) for n in ("net_total", "tax_total", "gross_total"))
    if None in (net, tax, gross):
        findings.append(_finding("totals_consistent", "skipped",
                                 {"reason": "thiếu tổng tiền hoặc thuế; không suy ra giá trị thiếu (EXT 06)"}))
    else:
        difference = net + tax - gross
        findings.append(_finding(
            "totals_consistent", "passed" if amounts_match(net + tax, gross, tolerance) else "failed",
            {"net_total": str(net), "tax_total": str(tax), "gross_total": str(gross),
             "difference": str(difference), "tolerance": str(tolerance)}))

    # Tổng tiền thuế theo từng thuế suất phải bằng tổng tiền thuế của hóa đơn (khi XML có bảng tổng hợp).
    rows = [f for f in result.fields if f.field_name.startswith("tax_breakdown[") and f.field_name.endswith(".tax_amount")]
    amounts = [_decimal(f.normalized_value) for f in rows]
    if not rows or tax is None or None in amounts:
        findings.append(_finding("tax_breakdown_consistent", "skipped",
                                 {"reason": "không có bảng thuế suất đầy đủ hoặc thiếu tổng thuế"}))
    else:
        total = sum(amounts, Decimal(0))
        findings.append(_finding(
            "tax_breakdown_consistent", "passed" if amounts_match(total, tax, tolerance) else "failed",
            {"sum_breakdown": str(total), "tax_total": str(tax), "difference": str(total - tax),
             "tolerance": str(tolerance)}))

    # Ngày: hóa đơn thay thế/điều chỉnh không thể có ngày lập trước hóa đơn gốc mà nó tham chiếu (EXT 03, VN 02).
    issued, related = by_name["issue_date"].normalized_value, by_name["related_invoice_date"].normalized_value
    if issued is None or related is None:
        findings.append(_finding("related_invoice_date_not_after_issue", "skipped",
                                 {"reason": "không có tham chiếu hóa đơn liên quan hoặc thiếu ngày"}))
    else:  # đã chuẩn hóa YYYY-MM-DD nên so chuỗi là so ngày
        findings.append(_finding("related_invoice_date_not_after_issue",
                                 "passed" if related <= issued else "failed",
                                 {"issue_date": issued, "related_invoice_date": related}))

    direction = by_name["direction"]
    findings.append(_finding("direction_determined", "passed" if direction.field_status == "present" else "failed",
                             {"direction": direction.normalized_value}))
    return findings


def not_checked_finding(mime_type: str) -> dict:
    """Chứng từ không phải XML: ghi rõ là chưa kiểm tra mức tài liệu, để không ai hiểu nhầm là đạt."""
    return _finding(NOT_CHECKED_RULE, "not_checked",
                    {"mime_type": mime_type,
                     "reason": "Sprint 4 chỉ kiểm tra hóa đơn XML; kiểm tra dựa trên OCR làm ở Sprint 5"})


def document_verdict(findings: Iterable[dict]) -> Verdict:
    """Kết luận chung cho G4T-98: có kiểm tra chặn nào không đạt -> failed; chưa kiểm tra -> not_checked.

    `skipped` (không đủ dữ liệu để kiểm tra một quy tắc phụ) không làm hỏng chứng từ; thiếu trường bắt buộc đã
    được quy tắc `required_fields_present` bắt riêng.
    """
    findings = list(findings)
    if not findings:
        return "not_checked"
    if any(f["status"] == "failed" and f["details"].get("blocking", True) for f in findings):
        return "failed"
    if any(f["status"] == "not_checked" for f in findings):
        return "not_checked"
    return "passed"
