"""Strict invoice ownership gate against the TaxEntity assigned to the upload batch.

Only exact tax-ID evidence is accepted. Party names/addresses never establish ownership.
If both seller and buyer IDs are confidently available and neither matches the assigned
entity, the document is rejected before any extracted field or page text is persisted.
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

    # Conflicting IDs for the same party across pages/sources are ambiguous: fail closed.
    if seller_conflict or buyer_conflict or len(seller_values) > 1 or len(buyer_values) > 1:
        raise JobError("ownership_mismatch")
    if expected in seller_values or expected in buyer_values:
        return
    # Reject only when both seller and buyer IDs are available and neither belongs to this entity.
    if seller_values and buyer_values:
        raise JobError("ownership_mismatch")
