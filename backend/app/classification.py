"""Document classification integration (G4T-54 & G4T-55).

Classifies tax documents into:
- INVOICE
- TAX_NOTICE
- TAX_PAYMENT_RECEIPT
- UNKNOWN (insufficient evidence)
- MIXED (multiple document types detected in one file)

Rules (ST11 / G4T-24):
- Never auto-approve.
- UNKNOWN / MIXED or low confidence must transition to NEEDS_REVIEW and not proceed
  to business extraction as a confirmed document type.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import unicodedata
import re

from .states import State


class DocumentType(StrEnum):
    TAX_INVOICE = "tax_invoice"
    SALES_INVOICE = "sales_invoice"
    ADJUSTMENT_INVOICE = "adjustment_invoice"
    REPLACEMENT_INVOICE = "replacement_invoice"
    STATE_BUDGET_PAYMENT = "state_budget_payment"
    TAX_NOTICE = "tax_notice"
    FEE_RECEIPT = "fee_receipt"
    PIT_WITHHOLDING = "pit_withholding"
    UNKNOWN = "unknown"
    MIXED = "MIXED"

    # Backward-compatible aliases for legacy code/tests
    INVOICE = "tax_invoice"
    TAX_PAYMENT_RECEIPT = "state_budget_payment"

class ClassificationStatus(StrEnum):
    CLASSIFIED = "classified"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True)
class ClassificationResult:
    document_type: DocumentType
    classification_status: ClassificationStatus
    confidence: float
    reason: str
    target_state: State
    allow_extraction: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "document_type": self.document_type.value,
            "classification_status": self.classification_status.value,
            "confidence": self.confidence,
            "reason": self.reason,
            "target_state": self.target_state.value,
            "allow_extraction": self.allow_extraction,
        }


_KEYWORDS: dict[DocumentType, tuple[str, ...]] = {
    DocumentType.ADJUSTMENT_INVOICE: (
        "hoa don dieu chinh", "hóa đơn điều chỉnh", "adjustment invoice",
        "hoa don gtgt dieu chinh", "hoa don gia tri gia tang dieu chinh", "hoa don ban hang dieu chinh",
    ),
    DocumentType.REPLACEMENT_INVOICE: (
        "hoa don thay the", "hóa đơn thay thế", "replacement invoice",
        "hoa don gtgt thay the", "hoa don gia tri gia tang thay the", "hoa don ban hang thay the",
    ),
    DocumentType.PIT_WITHHOLDING: (
        "chung tu khau tru thue thu nhap ca nhan",
        "chứng từ khấu trừ thuế thu nhập cá nhân",
        "khau tru thue tncn", "khấu trừ thuế tncn", "pit withholding",
    ),
    DocumentType.STATE_BUDGET_PAYMENT: (
        "gi\u1ea5y n\u1ed9p ti\u1ec1n v\u00e0o ng\u00e2n s\u00e1ch",
        "giay nop tien vao ngan sach nha nuoc",
        "giấy nộp tiền vào ngân sách nhà nước",
        "chung tu nop ngan sach nha nuoc",
        "chứng từ nộp ngân sách nhà nước",
        "nop tien vao nsnn", "nộp tiền vào nsnn",
        "state budget payment",
    ),
    DocumentType.TAX_NOTICE: (
        "thong bao thue", "thông báo thuế", "thong bao nghia vu thue",
        "thong bao nop thue", "thông báo nộp thuế",
        "thong bao ve viec nop tien thue", "thông báo về việc nộp tiền thuế",
        "thong bao ve viec nop tien thue va tien cham nop",
        "thông báo về việc nộp tiền thuế và tiền chậm nộp",
        "thong bao tien cham nop", "thông báo tiền chậm nộp",
        "tax notice",
    ),
    DocumentType.FEE_RECEIPT: (
        "bien lai thu tien phi", "biên lai thu tiền phí",
        "bien lai thu le phi", "biên lai thu lệ phí",
        "bien lai thu phi, le phi", "biên lai thu phí, lệ phí",
        "bien lai dien tu thu phi, le phi", "bien lai dien tu thu phi le phi",
        "bien lai dien tu thu tien phi", "bien lai dien tu thu le phi",
        "fee receipt",
    ),
    DocumentType.SALES_INVOICE: (
        "hoa don ban hang", "hóa đơn bán hàng", "sales invoice",
    ),
    DocumentType.TAX_INVOICE: (
        "hoa don gia tri gia tang", "hóa đơn giá trị gia tăng",
        "hoa don gtgt", "hóa đơn gtgt", "vat invoice",
    ),
}

_GENERIC_INVOICE_KEYWORDS = ("hoa don", "hóa đơn", "invoice", "ky hieu hoa don", "ký hiệu hóa đơn")


def normalize_classification_text(raw_text: str | None) -> str:
    """Fold Vietnamese marks and OCR line breaks without mutating evidence."""
    text = unicodedata.normalize("NFD", (raw_text or "").lower())
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("đ", "d")
    return re.sub(r"\s+", " ", text).strip()


def classify_text(raw_text: str | None, min_confidence: float = 0.6) -> ClassificationResult:
    """Classify a tax document into the same eight-type taxonomy as the OCR parser.

    Specific document headings take precedence over the generic invoice fallback.
    UNKNOWN / MIXED and low-confidence results never authorize extraction.
    """
    text = normalize_classification_text(raw_text)
    if not text:
        return ClassificationResult(
            document_type=DocumentType.UNKNOWN,
            classification_status=ClassificationStatus.NEEDS_REVIEW,
            confidence=0.0,
            reason="Empty or unreadable text content",
            target_state=State.NEEDS_REVIEW,
            allow_extraction=False,
        )

    # A heading like "hoa don gtgt dieu chinh" is one subtype, not two types.
    # Remove matched subtype phrases only for the generic invoice-specific matches.
    base_invoice_text = text
    for subtype in (DocumentType.ADJUSTMENT_INVOICE, DocumentType.REPLACEMENT_INVOICE):
        for phrase in sorted({normalize_classification_text(k) for k in _KEYWORDS[subtype]}, key=len, reverse=True):
            base_invoice_text = base_invoice_text.replace(phrase, " ")
    matched_types: list[tuple[DocumentType, int]] = []
    for doc_type, keywords in _KEYWORDS.items():
        haystack = base_invoice_text if doc_type in {DocumentType.TAX_INVOICE, DocumentType.SALES_INVOICE} else text
        hits = sum(1 for keyword in {normalize_classification_text(k) for k in keywords} if keyword in haystack)
        if hits:
            matched_types.append((doc_type, hits))

    if not matched_types and any(normalize_classification_text(keyword) in text for keyword in _GENERIC_INVOICE_KEYWORDS):
        matched_types = [(DocumentType.TAX_INVOICE, 1)]

    if not matched_types:
        return ClassificationResult(
            document_type=DocumentType.UNKNOWN,
            classification_status=ClassificationStatus.NEEDS_REVIEW,
            confidence=0.0,
            reason="No supported tax document keywords matched",
            target_state=State.NEEDS_REVIEW,
            allow_extraction=False,
        )

    if len(matched_types) > 1:
        names = ", ".join(doc_type.value for doc_type, _ in matched_types)
        return ClassificationResult(
            document_type=DocumentType.MIXED,
            classification_status=ClassificationStatus.NEEDS_REVIEW,
            confidence=0.3,
            reason=f"Multiple document types detected: {names}",
            target_state=State.NEEDS_REVIEW,
            allow_extraction=False,
        )

    doc_type, hits = matched_types[0]
    confidence = min(0.5 + 0.2 * hits, 0.95)
    if confidence < min_confidence:
        return ClassificationResult(
            document_type=doc_type,
            classification_status=ClassificationStatus.NEEDS_REVIEW,
            confidence=confidence,
            reason=f"Low confidence match for {doc_type.value} ({hits} keyword hit)",
            target_state=State.NEEDS_REVIEW,
            allow_extraction=False,
        )

    return ClassificationResult(
        document_type=doc_type,
        classification_status=ClassificationStatus.CLASSIFIED,
        confidence=confidence,
        reason=f"Matched {hits} keyword(s) for {doc_type.value}",
        target_state=State.NEEDS_REVIEW,  # Never auto-approve (ST11)
        allow_extraction=True,
    )
