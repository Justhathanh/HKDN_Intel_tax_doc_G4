from app.classification import (
    ClassificationStatus,
    DocumentType,
    classify_text,
)
from app.states import State


def test_classify_invoice():
    res = classify_text("Hóa đơn GTGT điện tử - Invoice #001")
    assert res.document_type == DocumentType.INVOICE
    assert res.classification_status == ClassificationStatus.CLASSIFIED
    assert res.allow_extraction is True
    assert res.target_state != State.APPROVED


def test_classify_tax_notice():
    res = classify_text("Thông báo nộp thuế - Tax notice 2026")
    assert res.document_type == DocumentType.TAX_NOTICE
    assert res.classification_status == ClassificationStatus.CLASSIFIED
    assert res.allow_extraction is True


def test_classify_tax_payment_receipt():
    res = classify_text("Giấy nộp tiền vào ngân sách nhà nước - biên lai")
    assert res.document_type == DocumentType.TAX_PAYMENT_RECEIPT
    assert res.classification_status == ClassificationStatus.CLASSIFIED
    assert res.allow_extraction is True


def test_classify_unknown_empty():
    res = classify_text("   ")
    assert res.document_type == DocumentType.UNKNOWN
    assert res.classification_status == ClassificationStatus.NEEDS_REVIEW
    assert res.allow_extraction is False
    assert res.target_state == State.NEEDS_REVIEW


def test_classify_unknown_non_tax():
    res = classify_text("Chào mừng bạn đến với khóa học lập trình Python")
    assert res.document_type == DocumentType.UNKNOWN
    assert res.classification_status == ClassificationStatus.NEEDS_REVIEW
    assert res.allow_extraction is False


def test_classify_mixed_multiple_types():
    res = classify_text("Hóa đơn GTGT kèm giấy nộp tiền vào ngân sách")
    assert res.document_type == DocumentType.MIXED
    assert res.classification_status == ClassificationStatus.NEEDS_REVIEW
    assert res.allow_extraction is False
    assert res.target_state == State.NEEDS_REVIEW



def test_classify_all_eight_dataset_document_types():
    cases = [
        ("HÓA ĐƠN GIÁ TRỊ GIA TĂNG", DocumentType.TAX_INVOICE),
        ("HÓA ĐƠN BÁN HÀNG", DocumentType.SALES_INVOICE),
        ("HÓA ĐƠN ĐIỀU CHỈNH", DocumentType.ADJUSTMENT_INVOICE),
        ("HÓA ĐƠN THAY THẾ", DocumentType.REPLACEMENT_INVOICE),
        ("GIẤY NỘP TIỀN VÀO NGÂN SÁCH NHÀ NƯỚC", DocumentType.STATE_BUDGET_PAYMENT),
        ("THÔNG BÁO THUẾ", DocumentType.TAX_NOTICE),
        ("THÔNG BÁO VỀ VIỆC NỘP TIỀN THUẾ VÀ TIỀN CHẬM NỘP", DocumentType.TAX_NOTICE),
        ("BIÊN LAI THU PHÍ, LỆ PHÍ", DocumentType.FEE_RECEIPT),
        ("CHỨNG TỪ KHẤU TRỪ THUẾ THU NHẬP CÁ NHÂN", DocumentType.PIT_WITHHOLDING),
    ]
    for heading, expected_type in cases:
        result = classify_text(heading)
        assert result.document_type == expected_type, (heading, result)
        assert result.classification_status == ClassificationStatus.CLASSIFIED
        assert result.allow_extraction is True
        assert result.target_state == State.NEEDS_REVIEW


def test_specific_invoice_types_do_not_collapse_to_generic_tax_invoice():
    cases = [
        ("HÓA ĐƠN BÁN HÀNG", DocumentType.SALES_INVOICE),
        ("HÓA ĐƠN ĐIỀU CHỈNH", DocumentType.ADJUSTMENT_INVOICE),
        ("HÓA ĐƠN THAY THẾ", DocumentType.REPLACEMENT_INVOICE),
    ]
    for heading, expected_type in cases:
        assert classify_text(heading).document_type == expected_type


def test_dataset_electronic_fee_receipt_and_mixed_accent_pit_ocr():
    cases = [
        ("BIÊN LAI ĐIỆN TỬ THU PHÍ, LỆ PHÍ", DocumentType.FEE_RECEIPT),
        ("CHUNG TỪ KHÁU TRỪ THUÉ THU NHAP CÁ NHÂN", DocumentType.PIT_WITHHOLDING),
    ]
    for heading, expected in cases:
        assert classify_text(heading).document_type == expected
        assert classify_text(heading).allow_extraction
    assert classify_text("Chào mừng đến khóa học Python").document_type == DocumentType.UNKNOWN
    assert classify_text(cases[0][0] + "\n" + cases[1][0]).document_type == DocumentType.MIXED


def test_mixed_parser_result_cannot_be_reported_as_classified_invoice():
    from app.extraction import _classification_metadata
    metadata = _classification_metadata(classify_text("Hoa don GTGT").to_dict(), "MIXED")
    assert metadata["document_type"] == "MIXED"
    assert metadata["classification_status"] == "needs_review"
    assert not metadata["allow_extraction"]


def test_dataset_subtype_headings_do_not_collapse_or_become_mixed():
    adjust = "HÓA ĐƠN GTGT ĐIỀU CHỈNH"
    replace = "HÓA ĐƠN GTGT THAY THẾ"
    assert classify_text(adjust).document_type == DocumentType.ADJUSTMENT_INVOICE
    assert classify_text(replace).document_type == DocumentType.REPLACEMENT_INVOICE
    assert classify_text(adjust + "\nHÓA ĐƠN GTGT").document_type == DocumentType.MIXED
    assert classify_text("THÔNG BÁO NGHĨA VỤ THUẾ").document_type == DocumentType.TAX_NOTICE
