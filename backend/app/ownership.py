"""Strict invoice ownership gate against the TaxEntity assigned to the upload batch.

Only exact tax-ID evidence is accepted. Party names/addresses never establish ownership.
A confirmed mismatch is rejected. Conflicting or multi-valued parser evidence is
ambiguous, not proof of a cross-entity invoice; callers persist it for human review.
"""
import re

from sqlalchemy.orm import Session

from .domain_models import TaxEntity
from .models import Document
from .jobs import JobError


def _tax_id(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"[\s.]", "", value).strip()
    return cleaned or None


def _fields(value):
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _trusted_values(fields, minimum_confidence):
    values = set()
    conflicted = False
    for field in _fields(fields):
        if field is None:
            continue
        status = getattr(field, "field_status", None)
        if status == "conflict":
            conflicted = True
            continue
        if status != "present":
            continue
        confidence = getattr(field, "confidence", None)
        if confidence is not None and confidence < minimum_confidence:
            continue
        value = _tax_id(getattr(field, "normalized_value", None))
        if value:
            values.add(value)
    return values, conflicted


def assert_invoice_ownership(
    db: Session,
    document: Document,
    seller_field,
    buyer_field,
    *,
    ocr_min_confidence: float = 0.90,
) -> None:
    entity = db.get(TaxEntity, document.entity_id) if document.entity_id else None
    if entity is None or not entity.is_active:
        raise JobError("ownership_mismatch")

    expected = _tax_id(entity.tax_id)
    seller_values, seller_conflict = _trusted_values(seller_field, ocr_min_confidence)
    buyer_values, buyer_conflict = _trusted_values(buyer_field, ocr_min_confidence)

    # Parser disagreement is not proof of cross-entity ownership. Preserve the document
    # and let its conflict/needs_review validations block downstream approval/export.
    if seller_conflict or buyer_conflict or len(seller_values) > 1 or len(buyer_values) > 1:
        return
    if expected in seller_values or expected in buyer_values:
        return
    # Reject only a confirmed mismatch: both parties have one unambiguous ID and neither
    # belongs to the TaxEntity assigned to this document. Missing/one-sided evidence is
    # insufficient to reject and remains subject to normal review/validation.
    if seller_values and buyer_values:
        raise JobError("ownership_mismatch")


def assert_party_ownership(
    db: Session,
    document: Document,
    party_field,
    *,
    ocr_min_confidence: float = 0.90,
) -> None:
    """Validate the party that must belong to the assigned TaxEntity (payer/taxpayer/employer)."""
    entity = db.get(TaxEntity, document.entity_id) if document.entity_id else None
    if entity is None or not entity.is_active:
        raise JobError("ownership_mismatch")

    expected = _tax_id(entity.tax_id)
    values, conflicted = _trusted_values(party_field, ocr_min_confidence)
    # Missing, conflicting, or low-confidence evidence is inconclusive; never reject on a guess.
    if conflicted or len(values) != 1:
        return
    if expected not in values:
        raise JobError("ownership_mismatch")


def assert_document_ownership(
    db: Session,
    document: Document,
    document_type: str | None,
    seller_field,
    buyer_field,
    *,
    ocr_min_confidence: float = 0.90,
) -> None:
    """Apply ownership semantics by document type; issuer IDs are not payer IDs."""
    if document_type in {
        "tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice",
    }:
        assert_invoice_ownership(
            db, document, seller_field, buyer_field,
            ocr_min_confidence=ocr_min_confidence,
        )
    elif document_type in {"fee_receipt", "state_budget_payment", "tax_notice"}:
        # These documents concern the payer/taxpayer, not the government issuer.
        assert_party_ownership(
            db, document, buyer_field, ocr_min_confidence=ocr_min_confidence,
        )
    elif document_type == "pit_withholding":
        # The assigned company is the employer/issuer of the withholding certificate.
        assert_party_ownership(
            db, document, seller_field, ocr_min_confidence=ocr_min_confidence,
        )

