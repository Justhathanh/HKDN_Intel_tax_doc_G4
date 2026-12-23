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
    assert result.document_type == "tax_invoice"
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


def test_dataset_document_taxonomy_classifies_all_eight_types():
    cases = [
        ("HÓA ĐƠN GIÁ TRỊ GIA TĂNG", "tax_invoice"),
        ("HÓA ĐƠN BÁN HÀNG", "sales_invoice"),
        ("HÓA ĐƠN ĐIỀU CHỈNH", "adjustment_invoice"),
        ("HÓA ĐƠN THAY THẾ", "replacement_invoice"),
        ("GIẤY NỘP TIỀN VÀO NGÂN SÁCH NHÀ NƯỚC", "state_budget_payment"),
        ("THÔNG BÁO THUẾ", "tax_notice"),
        ("THÔNG BÁO VỀ VIỆC NỘP TIỀN\nTHUẾ VÀ TIỀN CHẬM NỘP", "tax_notice"),
        ("BIÊN LAI THU TIỀN PHÍ, LỆ PHÍ", "fee_receipt"),
        ("CHỨNG TỪ KHẤU TRỪ THUẾ THU NHẬP CÁ NHÂN", "pit_withholding"),
    ]
    for heading, expected_type in cases:
        result = _parse([heading, "Mã số thuế: 9900000003", "Ngày lập: 14/08/2026"])
        assert result.document_type == expected_type, (heading, result.document_type)


def test_non_invoice_document_types_do_not_receive_invoice_required_checks():
    invoice_only_required_fields = {"seller_tax_id", "invoice_number", "invoice_series"}
    for document_type in (
        "state_budget_payment", "tax_notice", "fee_receipt", "pit_withholding"
    ):
        checks = validate_fields([], document_type=document_type)
        missing = {
            check.field_name for check in checks
            if check.rule_code == "required_present" and check.status == "failed"
        }
        assert not (missing & invoice_only_required_fields), (document_type, missing)

        if document_type == "fee_receipt":
            assert missing == {"receipt_number", "issue_date", "seller_name", "gross_total"}
        else:
            assert not missing, (document_type, missing)


def test_adjustment_and_replacement_invoice_keep_invoice_validation_schema():
    for document_type in ("adjustment_invoice", "replacement_invoice", "tax_invoice", "sales_invoice"):
        checks = validate_fields([], document_type=document_type)
        missing = {check.field_name for check in checks
                   if check.rule_code == "required_present" and check.status == "failed"}
        assert {"seller_tax_id", "invoice_number", "invoice_series", "issue_date", "gross_total"} == missing


def test_tax_notice_extracts_reference_issuer_recipient_and_total():
    result = _parse([
        "THÔNG BÁO THUẾ",
        "Mã thông báo: TB-542/CCT-QLN",
        "Ngày 11 tháng 08 năm 2026",
        "Cơ quan thuế: CHI CỤC THUẾ KHU VỰC MẪU",
        "Mã số thuế: 9900000002",
        "Người nộp thuế: CÔNG TY TNHH KHÁCH HÀNG DOANH NGHIỆP MẪU A",
        "Tổng số tiền: 9.000.000",
    ])
    fields = {field.field_name: field for field in result.fields}
    assert result.document_type == "tax_notice"
    assert fields["reference_code"].normalized_value == "TB-542/CCT-QLN"
    assert fields["seller_name"].normalized_value == "CHI CỤC THUẾ KHU VỰC MẪU"
    assert fields["seller_tax_id"].normalized_value == "9900000002"
    assert fields["buyer_name"].normalized_value == "CÔNG TY TNHH KHÁCH HÀNG DOANH NGHIỆP MẪU A"
    assert fields["gross_total"].normalized_value == "9000000"
