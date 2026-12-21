"""Strict invoice ownership gate against the TaxEntity assigned to the upload batch.

Only exact tax-ID evidence is accepted. Party names/addresses never establish ownership.
If both seller and buyer IDs are confidently available and neither matches the assigned
entity, the document is rejected before any extracted field or page text is persisted.
"""
import re

from sqlalchemy.orm import Session

from .domain_models import TaxEntity
from .models import Document


class OwnershipMismatch(Exception):
    """Safe, non-content-bearing signal for a cross-tenant invoice."""


def _tax_id(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"[\s.]", "", value).strip()
    return cleaned or None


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
        raise OwnershipMismatch()

    expected = _tax_id(entity.tax_id)
    observed: list[str] = []
    for field in (seller_field, buyer_field):
        if field is None or getattr(field, "field_status", None) != "present":
            continue
        confidence = getattr(field, "confidence", None)
        if confidence is not None and confidence < ocr_min_confidence:
            continue
        value = _tax_id(getattr(field, "normalized_value", None))
        if value:
            observed.append(value)

    # One exact seller OR buyer MST is sufficient. Names and recipient text are ignored.
    if expected in observed:
        return
    # Reject only when both invoice parties are identified and neither belongs to this entity.
    # A single foreign party can be a legitimate supplier; the other party may be unreadable.
    if len(set(observed)) >= 2:
        raise OwnershipMismatch()
