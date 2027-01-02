"""Phiên bản dữ liệu đã review và xung đột định danh hóa đơn (G4T-112).

- `data_version`: SHA-256 của đúng dữ liệu Reviewer nhìn thấy (bản gốc, lần trích xuất, giá trị hiệu lực của từng
  trường). Reviewer gửi Manager thì phiên bản lúc đó được ghi vào `review_changes` (dòng `__submitted_version__`,
  chỉ chứa mã băm). Manager chỉ duyệt được khi dữ liệu hiện tại vẫn đúng phiên bản đó.
- Xung đột định danh: hai chứng từ KHÁC nhau của cùng khách hàng và pháp nhân có cùng MST người bán + ký hiệu +
  số hóa đơn. Hệ thống chỉ báo và chặn duyệt, không tự chọn hay ghi đè; Manager muốn duyệt phải ghi lý do.

Không thêm bảng hay cột: mọi thứ nằm trong `review_changes` và `audit_logs` sẵn có.
"""
import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import review
from .domain_models import ExtractedField, ExtractionRun, ReviewCase, ReviewChange
from .models import Document

SUBMITTED_VERSION = "__submitted_version__"
IDENTITY_OVERRIDE = "__identity_override__"

IDENTITY_FIELDS = ("seller_tax_id", "invoice_series", "invoice_number")


def lock_document(db: Session, doc: Document) -> None:
    """Khóa dòng và đọc lại trạng thái mới nhất, để hai người thao tác cùng lúc không ghi đè nhau."""
    db.refresh(doc, with_for_update={"key_share": True})


# ---------------------------------------------------------------- phiên bản dữ liệu

def data_version(db: Session, doc: Document, run: ExtractionRun | None = None) -> str | None:
    run = run or review.latest_run(db, doc.id)
    if run is None:
        return None
    payload = {
        "document_id": doc.id,
        "original_sha256": doc.sha256,
        "extraction_run_id": run.id,
        "document_type": (run.metadata_json or {}).get("document_type"),
        "fields": sorted([f.id, f.field_name, review.effective_value(f)] for f in review.run_fields(db, run)),
    }
    text = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def record_submitted_version(db: Session, doc: Document, case: ReviewCase, run: ExtractionRun, actor: str) -> str:
    version = data_version(db, doc, run)
    db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name=SUBMITTED_VERSION,
                        old_value=None, new_value=version, reason="Phiên bản dữ liệu gửi Manager", actor=actor))
    return version


def submitted_version(db: Session, document_id: str) -> str | None:
    """Phiên bản của lần gửi Manager gần nhất; None với hồ sơ gửi trước khi có G4T-112."""
    return db.scalar(select(ReviewChange.new_value).join(ReviewCase, ReviewCase.id == ReviewChange.review_case_id)
                     .where(ReviewCase.document_id == document_id, ReviewChange.field_name == SUBMITTED_VERSION)
                     .order_by(ReviewChange.created_at.desc(), ReviewChange.id.desc()).limit(1))


# ---------------------------------------------------------------- xung đột định danh

@dataclass(frozen=True)
class Collision:
    document: Document
    same_amount: bool | None  # None: thiếu tổng tiền ở một trong hai bên


def _key_part(name: str, value: str | None) -> str | None:
    value = "".join((value or "").split()).upper()
    if name == "invoice_number":  # 0000045 và 45 là một số hóa đơn
        value = value.lstrip("0")
    return value or None


def _identity(values: dict[str, str | None]) -> tuple | None:
    key = tuple(_key_part(name, values.get(name)) for name in IDENTITY_FIELDS)
    seller, _, number = key
    return key if seller and number else None  # ký hiệu có thể không đọc được; khi đó chỉ khớp hồ sơ cũng thiếu


def _values(db: Session, run: ExtractionRun) -> dict[str, str | None]:
    return {f.field_name: review.effective_value(f) for f in review.run_fields(db, run)}


def identity_collisions(db: Session, doc: Document) -> list[Collision]:
    """Các chứng từ khác đang đi trong luồng duyệt mang cùng định danh hóa đơn với `doc`."""
    run = review.latest_run(db, doc.id)
    if run is None:
        return []
    mine = _values(db, run)
    identity = _identity(mine)
    if identity is None:
        return []
    value = func.coalesce(ExtractedField.corrected_value, ExtractedField.normalized_value)
    number = func.ltrim(func.upper(func.replace(value, " ", "")), "0")
    candidates = db.scalars(
        select(Document).where(
            Document.client_id == doc.client_id,
            # NULL = NULL không đúng trong SQL nên phải tách trường hợp chưa gắn pháp nhân
            Document.entity_id.is_(None) if doc.entity_id is None else Document.entity_id == doc.entity_id,
            Document.id != doc.id,
            Document.triage_decision.in_((review.ACCEPT, review.INVALID)),
            Document.review_status.is_(None)
            | Document.review_status.not_in((review.SUPERSEDED, review.NEEDS_RESUBMISSION)),
            Document.id.in_(select(ExtractionRun.document_id)
                            .join(ExtractedField, ExtractedField.extraction_run_id == ExtractionRun.id)
                            .where(ExtractedField.field_name == "invoice_number", number == identity[2])),
        ).order_by(Document.received_at, Document.id))
    found = []
    for other in candidates:
        other_run = review.latest_run(db, other.id)
        theirs = _values(db, other_run) if other_run else {}
        if _identity(theirs) != identity:
            continue
        a, b = mine.get("gross_total"), theirs.get("gross_total")
        found.append(Collision(other, None if a is None or b is None else a == b))
    return found
