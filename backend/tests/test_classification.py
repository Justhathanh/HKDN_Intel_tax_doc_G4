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
