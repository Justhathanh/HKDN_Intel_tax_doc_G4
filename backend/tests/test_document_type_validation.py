from types import SimpleNamespace

from app.field_validation import validate_fields
from app.ocr_invoice_parser import parse_invoice_pdf_text_results


def _parse(lines):
    page = SimpleNamespace(page_number=1, has_text_layer=True, text="\n".join(lines))
    return parse_invoice_pdf_text_results([page])


def test_fee_receipt_uses_receipt_schema_and_preserves_reference_number():
    result = _parse([
        "BIÊN LAI THU TIỀN PHÍ, LỆ PHÍ",
        "Ngày 14 tháng 08 năm 2026 | Số tham chiếu: BL26P - 0400043",
        "Đơn vị phát hành / Người bán: TRUNG TÂM PHỤC VỤ HÀNH CHÍNH CÔNG MẪU",
        "Mã số thuế: 9900000003",
        "Địa chỉ: TP. Hồ Chí Minh",
        "Đơn vị nhận / Người nộp / Người mua: CÔNG TY TNHH THƯƠNG MẠI MẪU A",
        "Mã số thuế: 9901111222",
        "Địa chỉ: Địa chỉ giả lập, TP. Hồ Chí Minh",
        "Tổng cộng: 500.000",
    ])
    fields = {field.field_name: field for field in result.fields}

    assert result.document_type == "fee_receipt"
    assert fields["receipt_number"].normalized_value == "BL26P - 0400043"
    assert fields["receipt_number"].field_status == "present"
    assert fields["invoice_number"].field_status == "missing"
    assert fields["seller_name"].normalized_value == "TRUNG TÂM PHỤC VỤ HÀNH CHÍNH CÔNG MẪU"
    assert fields["buyer_name"].normalized_value == "CÔNG TY TNHH THƯƠNG MẠI MẪU A"
    assert fields["gross_total"].normalized_value == "500000"

    checks = validate_fields(result.fields, document_type=result.document_type)
    blocking = [check for check in checks if check.status == "failed"]
    assert not blocking, blocking
    assert not any(check.rule_code == "required_present" and check.field_name in {
        "invoice_number", "invoice_series", "seller_tax_id"
    } for check in checks)


def test_invoice_schema_still_requires_invoice_number_and_series():
    result = _parse([
        "HÓA ĐƠN GIÁ TRỊ GIA TĂNG",
        "Ngày lập: 14/08/2026",
        "Đơn vị bán hàng: CÔNG TY MẪU",
        "Mã số thuế: 9900000003",
        "Tổng cộng tiền thanh toán: 500.000",
    ])
    assert result.document_type == "invoice"
    checks = validate_fields(result.fields, document_type=result.document_type)
    missing = {check.field_name for check in checks
               if check.rule_code == "required_present" and check.status == "failed"}
    assert {"invoice_number", "invoice_series"}.issubset(missing)


def test_unclassified_document_does_not_receive_invoice_required_fields():
    result = _parse([
        "PHIẾU GIAO NHẬN HỒ SƠ",
        "Người gửi: CÔNG TY MẪU A",
        "Ngày tiếp nhận: 14/08/2026",
    ])
    assert result.document_type == "unknown"
    finding = next(x for x in result.findings if x["rule_code"] == "document_type_identified")
    assert finding["status"] == "failed"
    assert finding["details"]["blocking"] is True
    checks = validate_fields(result.fields, document_type=result.document_type)
    assert not any(
        check.rule_code == "required_present" and check.status == "failed"
        for check in checks
    )
