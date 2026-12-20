"""Fail-closed ownership verification for invoice extraction.

No extracted content is persisted until a reliable seller/buyer tax ID proves
that the invoice belongs to the Client or assigned TaxEntity.
"""
import re
from dataclasses import dataclass

from sqlalchemy.orm import Session

from .domain_models import TaxEntity
from .models import Client, Document
from .ocr_invoice_parser import threshold_for_field

TAX_ID_RE = re.compile(r"^(?:\d{10}(?:-\d{3})?|\d{12})$")


@dataclass(frozen=True)
class OwnershipVerdict:
    status: str
    reason: str


class OwnershipCheckError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def normalize_tax_id(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = re.sub(r"[\s.]", "", str(value)).strip()
    return normalized if TAX_ID_RE.fullmatch(normalized) else None


def expected_tax_id(db: Session, document: Document) -> str:
    """Resolve the assigned legal entity; never silently fall back from a broken entity link."""
    entity_id = getattr(document, "entity_id", None)
    if entity_id:
        entity = db.get(TaxEntity, entity_id)
        if entity is None or entity.client_id != document.client_id or not entity.is_active:
            raise OwnershipCheckError("client_tax_id_unverified")
        expected = normalize_tax_id(entity.tax_id)
    else:
        client = db.get(Client, document.client_id)
        expected = normalize_tax_id(client.tax_id if client else None)
    if expected is None:
        raise OwnershipCheckError("client_tax_id_unverified")
    return expected


def verify_invoice_ownership(db: Session, document: Document, fields) -> OwnershipVerdict:
    """Verify a party match using structured, role-labelled tax IDs only.

    Two valid, confidently extracted non-matching party IDs mean MISMATCH.
    Missing, malformed, conflicting, ambiguous or low-confidence evidence is
    UNVERIFIED. A positive match is sufficient even if the opposite party is absent.
    """
    expected = expected_tax_id(db, document)
    by_name: dict[str, list] = {}
    for field in fields or ():
        by_name.setdefault(getattr(field, "field_name", None), []).append(field)
    party_values: dict[str, str | None] = {}
    reliable: dict[str, bool] = {}

    for name in ("seller_tax_id", "buyer_tax_id", "recipient_tax_id"):
        candidates = by_name.get(name, [])
        values: set[str] = set()
        has_conflict = any(getattr(field, "field_status", None) == "conflict" for field in candidates)
        for field in candidates:
            if getattr(field, "field_status", None) != "present":
                continue
            value = normalize_tax_id(getattr(field, "normalized_value", None))
            method = getattr(field, "extraction_method", None)
            confidence = getattr(field, "confidence", None)
            # OCR must provide a confidence score at the critical-field threshold.
            confidence_ok = method != "ocr" or (
                confidence is not None and float(confidence) >= threshold_for_field(name)
            )
            if value is not None and confidence_ok:
                values.add(value)
        # Different sources disagreeing about the same party is ambiguous, not a match.
        if len(values) == 1 and not has_conflict:
            party_values[name] = next(iter(values))
            reliable[name] = True
        else:
            party_values[name] = None
            reliable[name] = False

    # Dataset Generator có biến thể issuer/recipient thay cho seller/buyer.
    # Chỉ dùng Recipient làm buyer khi KHÔNG có Buyer đáng tin cậy; nếu có cả hai,
    # MST người nhận không được thay thế MST pháp nhân mua hàng.
    buyer_observed_value = any(
        getattr(field, "raw_value", None)
        for field in by_name.get("buyer_tax_id", [])
    )
    if (
        not reliable.get("buyer_tax_id")
        and not buyer_observed_value
        and reliable.get("recipient_tax_id")
    ):
        party_values["buyer_tax_id"] = party_values["recipient_tax_id"]
        reliable["buyer_tax_id"] = True

    if any(reliable[name] and party_values[name] == expected for name in ("seller_tax_id", "buyer_tax_id")):
        return OwnershipVerdict("VERIFIED", "assigned_tax_id_match")

    both_proven = all(reliable[name] for name in ("seller_tax_id", "buyer_tax_id"))
    if both_proven:
        return OwnershipVerdict("MISMATCH", "invoice_parties_do_not_match_assigned_tax_id")

    raise OwnershipCheckError("client_tax_id_unverified")
