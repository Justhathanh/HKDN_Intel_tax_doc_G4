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
    DocumentType.INVOICE: (
        "hoa don",
        "hóa đơn",
        "invoice",
        "hoa don gtgt",
        "hóa đơn gtgt",
        "hoa don gia tri gia tang",
        "hóa đơn giá trị gia tăng",
        "vat invoice",
        "ky hieu hoa don",
        "ký hiệu hóa đơn",
    ),
    DocumentType.TAX_NOTICE: (
        "thong bao thue",
        "thông báo thuế",
        "tax notice",
        "quyet dinh xu phat",
        "quyết định xử phạt",
        "thong bao nop thue",
        "thông báo nộp thuế",
    ),
    DocumentType.TAX_PAYMENT_RECEIPT: (
        "giay nop tien",
        "giấy nộp tiền",
        "bien lai",
        "biên lai",
        "tax payment receipt",
        "nop tien vao ngan sach",
        "nộp tiền vào ngân sách",
    ),
}


def classify_text(raw_text: str | None, min_confidence: float = 0.6) -> ClassificationResult:
    """Classify extracted/OCR text using deterministic keyword rules.

    Designed as a swappable adapter so G4T-53 can later plug in ML/LLM logic.
    """
    text = unicodedata.normalize("NFC", raw_text or "").strip().lower()
    if not text:
        return ClassificationResult(
            document_type=DocumentType.UNKNOWN,
            classification_status=ClassificationStatus.NEEDS_REVIEW,
            confidence=0.0,
            reason="Empty or unreadable text content",
            target_state=State.NEEDS_REVIEW,
            allow_extraction=False,
        )

    matched_types: list[tuple[DocumentType, int]] = []
    for doc_type, keywords in _KEYWORDS.items():
        hits = sum(1 for kw in keywords if kw in text)
        if hits > 0:
            matched_types.append((doc_type, hits))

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
        names = ", ".join(dt.value for dt, _ in matched_types)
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
