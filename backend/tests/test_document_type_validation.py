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


def test_pit_withholding_maps_issuer_and_recipient_and_extracts_pit_fields():
    result = _parse([
        "CHỨNG TỪ KHẤU TRỪ THUẾ THU NHẬP CÁ NHÂN",
        "Ngày 06 tháng 10 năm 2026",
        "Số tham chiếu: CT26T - 0500042",
        "Đơn vị phát hành / Người bán: CÔNG TY TNHH KHÁCH HÀNG DOANH NGHIỆP MẪU A",
        "Mã số thuế: 9911112222",
        "Địa chỉ: Số 456 Đường Võ Văn Tần, Phường 5, Quận 3, TP. Hồ Chí Minh",
        "Đơn vị nhận / Người nộp / Người mua: NGUYỄN VĂN MẪU (CÁ NHÂN GIẢ LẬP)",
        "Mã số thuế: 9988776655",
        "Địa chỉ: Quận Bình Thạnh, TP. Hồ Chí Minh",
        "Tổng thu nhập chịu thuế: 35.000.000 VND",
        "Thuế TNCN đã khấu trừ: 3.500.000 VND",
        "Kỳ trả thu nhập: Tháng 10/2026",
    ])
    fields = {field.field_name: field for field in result.fields}

    assert result.document_type == "pit_withholding"
    assert fields["reference_code"].normalized_value == "CT26T - 0500042"
    assert fields["seller_tax_id"].normalized_value == "9911112222"
    assert fields["seller_address"].normalized_value == "Số 456 Đường Võ Văn Tần, Phường 5, Quận 3, TP. Hồ Chí Minh"
    assert fields["buyer_tax_id"].normalized_value == "9988776655"
    assert fields["buyer_address"].normalized_value == "Quận Bình Thạnh, TP. Hồ Chí Minh"
    assert fields["taxable_income"].normalized_value == "35000000"
    assert fields["tax_withheld"].normalized_value == "3500000"
    assert fields["income_period"].normalized_value == "Tháng 10/2026"
    assert fields["seller_tax_id"].field_status == "present"
    assert fields["buyer_tax_id"].field_status == "present"

    checks = validate_fields(result.fields, document_type=result.document_type)
    assert not any(check.status == "failed" and check.rule_code == "no_conflict" for check in checks)
    assert {check.field_name for check in checks if check.rule_code == "amount_valid"} >= {
        "taxable_income", "tax_withheld"
    }


def test_pit_tax_withholding_rate_is_not_misread_as_withheld_amount():
    result = _parse([
        "CHỨNG TỪ KHẤU TRỪ THUẾ THU NHẬP CÁ NHÂN",
        "1 Thu nhập từ tiền lương, tiền công (Khấu trừ 10%) Tháng 1 35.000.000 3.500.000 3.500.000",
    ])
    fields = {field.field_name: field for field in result.fields}
    assert fields["tax_withheld"].field_status == "missing"


def test_real_dataset_headings_and_pit_ocr_line_breaks():
    fee = _parse(["BIÊN LAI ĐIỆN TỬ THU PHÍ, LỆ PHÍ", "Số biên lai: 00042038"])
    assert fee.document_type == "fee_receipt"
    assert fee.field("receipt_number").normalized_value == "00042038"
    pit = _parse(["CHUNG TỪ KHÁU TRỪ THUÉ THU NHAP CÁ NHÂN",
        "Đơn vị phat hành / Người bán: CONG TY MAU A", "Ma số thuế: 9911112222",
        "Đơn vị nhận / Người nộp / Người mua. NGUYEN VAN MAU", "Mã số thuế: 9988776655",
        "Mẫu chứng từ 03/TNCN | Kỷ hiệu CT26AA | Số chứng từ: 00042045",
        "Loại thu nhập. Thu nhập từ tiền lương, tiền công | Kỳ trả Tháng 07/2026",
        "Thu nhập chịu thuế: 35 000 000 VND | Bảo hiểm bắt buộc 0 VND | Thuế đã khấu trừ:",
        "3 500 000 VND"])
    assert pit.document_type == "pit_withholding"
    assert pit.field("seller_tax_id").normalized_value == "9911112222"
    assert pit.field("buyer_tax_id").normalized_value == "9988776655"
    assert pit.field("buyer_name").normalized_value == "NGUYEN VAN MAU"
    assert pit.field("taxable_income").normalized_value == "35000000"
    assert pit.field("tax_withheld").normalized_value == "3500000"
    assert pit.field("income_period").normalized_value == "Tháng 07/2026"


def test_subtype_printed_total_and_original_date_are_distinct():
    for heading, expected in [("HÓA ĐƠN GTGT ĐIỀU CHỈNH", "adjustment_invoice"), ("HÓA ĐƠN GTGT THAY THẾ", "replacement_invoice")]:
        result = _parse([heading, "Ngày 12 tháng 07 năm 2026", "Mẫu số: 01/GTGT | Ký hiệu: C26TAA | Số hóa đơn: 00042012",
            "Ngày hóa đơn gốc: Ngày 01 tháng 07 năm 2026", "STT", "1", "Dịch vụ giả lập", "Gói", "1", "100.000", "100.000", "108.000", "Số tiền viết bằng chữ: ..."])
        assert result.document_type == expected
        assert result.field("invoice_series").normalized_value == "C26TAA"
        assert result.field("issue_date").normalized_value == "2026-07-12"
        assert result.field("gross_total").normalized_value == "108000"
        assert result.field("gross_total").source_anchor["layout"] == "printed_total_before_amount_in_words"



def test_same_type_distinct_invoice_pages_are_mixed_but_repeated_header_is_not():
    from app.ocr_handler import OcrPageResult
    from app.ocr_invoice_parser import parse_invoice_ocr_results
    def page(n, number):
        text = "HOA DON GTGT\nSo: " + number + "\nMST: 0101234567"
        return OcrPageResult(n, text, text, len(text), .99, True)
    first = page(1, "00000001")
    assert parse_invoice_ocr_results([first, page(2, "00000002")]).document_type == "MIXED"
    assert parse_invoice_ocr_results([first, page(2, "00000001")]).document_type == "tax_invoice"


def test_unknown_submission_receipt_with_invoice_is_mixed():
    from app.ocr_handler import OcrPageResult
    from app.ocr_invoice_parser import parse_invoice_ocr_results
    lines = ["HOA DON GTGT\nSo: 00000001", "BIEN NHAN NOP HO SO KHAI THUE\nMST: 0101234567"]
    pages = [OcrPageResult(i, text, text, len(text), .99, True) for i, text in enumerate(lines, 1)]
    assert parse_invoice_ocr_results(pages).document_type == "MIXED"


def test_state_budget_heading_takes_precedence_and_requires_payment_reference():
    result = _parse(["GIAY NOP TIEN VAO NGAN SACH NHA NUOC", "Mau so: 02", "Ngay 01 thang 01 nam 2026", "MST: 0101234567", "Tong tien thanh toan: 123000"])
    assert result.document_type == "state_budget_payment"
    finding = next(f for f in result.findings if f["rule_code"] == "required_fields_present")
    assert finding["status"] == "failed" and "reference_code" in finding["details"]["missing"]



def test_business_invalid_vat_rate_and_buyer_name_are_blocked():
    result = _parse(["HOA DON GTGT", "So: 123", "Người bán: A", "MST: 0101234567", "Người mua: ", "MST: 0101234568", "Thuế suất GTGT: 15%", "Tổng tiền thanh toán: 115000"])
    # VAT rate must be validated, not normalized to a supported value.
    checks = validate_fields(result.fields, document_type="tax_invoice")
    assert any(c.rule_code == "vat_rate_supported" and c.blocking for c in checks)
    assert any(c.field_name == "buyer_name" and c.blocking for c in checks)


def test_negative_quantity_is_preserved_and_blocks_non_adjustment_invoice():
    result = _parse(["HOA DON GTGT", "1 | Dich vu | Goi | -2 | 100 | -200"])
    assert any(f["rule_code"] == "line_quantity_non_negative" and f["status"] == "failed" for f in result.findings)



def test_ocr_invoice_number_does_not_take_incidental_body_number():
    from app.ocr_handler import OcrPageResult
    from app.ocr_invoice_parser import parse_invoice_ocr_results
    text = "HOA DON GTGT\nSo: 00001234\nMST: 0101234567\nSo 4"
    p = OcrPageResult(1,text,text,len(text),.99,True)
    assert parse_invoice_ocr_results([p]).field("invoice_number").normalized_value == "00001234"


def test_pit_does_not_duplicate_invoice_only_amount_and_number():
    result = _parse(["CHỨNG TỪ KHẤU TRỪ THUẾ THU NHẬP CÁ NHÂN", "Mẫu: 03/TNCN | Ký hiệu: CT26AA | Số chứng từ: 00042054", "Thuế TNCN đã khấu trừ: 3.500.000 VND", "Tổng tiền thanh toán: 3.500.000"])
    assert result.field("invoice_form").normalized_value == "03/TNCN"
    assert result.field("reference_code").normalized_value == "00042054"
    assert result.field("tax_withheld").normalized_value == "3500000"
    for name in ("invoice_number", "gross_total", "vat_rate", "line_items"):
        assert result.field(name).field_status == "not_present"
