"""API export hồ sơ đã được Manager duyệt (epic G4T-60, phần backend của Sprint 4).

- Chỉ người có `export.create` trong đúng engagement của lô mới export được. Không có role trong engagement -> 404;
  có role nhưng thiếu quyền -> 403 (ghi audit `denied`). Phạm vi lấy từ lô trong database, không từ request.
- Cổng duyệt: chỉ hồ sơ `APPROVED` (G4T-33) được đưa vào file. Không có bước tự export sau khi Reviewer gửi.
  * Chỉ định `document_ids`: mọi hồ sơ phải thuộc lô (không thì 404) và đã APPROVED (không thì 409
    `export_not_allowed`, kèm danh sách lý do trong audit).
  * Không chỉ định: lấy mọi hồ sơ APPROVED của lô, hồ sơ còn lại ghi vào `excluded` kèm lý do.
- Định dạng: `csv` và `json`. CSV chống CSV injection (ô bắt đầu bằng = + - @ tab, CR được thêm dấu `'`); MST và số
  hóa đơn luôn là chuỗi, không mất số 0 đầu. JSON kèm provenance (sha256 file gốc, lần trích xuất, người duyệt).
  PDF report để ticket sau.
- Mỗi lần export lưu manifest (engagement, lô, hồ sơ, hồ sơ bị loại, người export, thời gian, định dạng, checksum)
  vào `export_jobs`. Audit: `export_requested`, `export_completed`, `export_failed`, `export_downloaded`.
- Giá trị xuất là giá trị hiệu lực: giá trị Reviewer sửa nếu có, không thì giá trị đã chuẩn hóa.
"""
import csv
import hashlib
import io
import json
import logging
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from . import review
from .approval_api import _batch_documents, _exception_reason
from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import DOCUMENT_READ, EXPORT_CREATE, batch_for, engagement_permissions
from .db import get_db
from .domain_models import ApprovalRecord, ExportJob
from .errors import ApiError
from .models import Batch, Document, Submission
from .review_api import _iso
from .storage import OriginalExists

router = APIRouter(tags=["export"])
logger = logging.getLogger(__name__)

MANIFEST_VERSION = 1
META_COLUMNS = ("document_id", "file_name", "file_sha256", "batch_id", "engagement_id", "approved_by",
                "approved_at", "extraction_run_id")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MEDIA_TYPES = {"csv": "text/csv; charset=utf-8", "json": "application/json"}


class ExportIn(BaseModel):
    batch_id: str = Field(min_length=1, max_length=36)
    document_ids: list[str] | None = Field(default=None, max_length=500,
                                           description="null = mọi hồ sơ APPROVED trong lô")
    format: Literal["csv", "json"] = "csv"


class ExcludedOut(BaseModel):
    document_id: str
    reason: str


class ExportOut(BaseModel):
    id: str
    client_id: str
    engagement_id: str | None
    batch_id: str | None
    format: str
    status: str
    requested_by: str
    document_ids: list[str]
    excluded: list[ExcludedOut]
    checksum: str | None
    created_at: str | None
    finished_at: str | None
    error_message: str | None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def safe_cell(value: str | None) -> str:
    """Chống CSV injection: ô bắt đầu như công thức thì thêm dấu nháy đơn. Luôn trả chuỗi."""
    if value is None:
        return ""
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def _approval(db: Session, doc: Document) -> ApprovalRecord | None:
    return db.scalars(select(ApprovalRecord).where(ApprovalRecord.document_id == doc.id,
                                                   ApprovalRecord.decision == "approved")
                      .order_by(ApprovalRecord.decided_at.desc(), ApprovalRecord.id.desc()).limit(1)).first()


def _rows(db: Session, batch: Batch, docs: list[Document]) -> tuple[list[str], list[dict]]:
    """Một dòng cho mỗi hồ sơ: cột metadata + một cột cho mỗi field (tên field sắp xếp theo ABC)."""
    rows, names = [], set()
    for doc in docs:
        run = review.latest_run(db, doc.id)
        fields = review.run_fields(db, run) if run else []
        approval = _approval(db, doc)
        values = {f.field_name: review.effective_value(f) for f in fields}
        names |= values.keys()
        rows.append({
            "meta": {"document_id": doc.id, "file_name": doc.original_name, "file_sha256": doc.sha256,
                     "batch_id": batch.id, "engagement_id": batch.engagement_id,
                     "approved_by": approval.actor if approval else None,
                     "approved_at": _iso(approval.decided_at) if approval else None,
                     "extraction_run_id": run.id if run else None},
            "fields": values,
            "corrected": sorted(f.field_name for f in fields if f.corrected_value is not None),
        })
    return sorted(names), rows


def render_csv(field_names: list[str], rows: list[dict]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(list(META_COLUMNS) + field_names)
    for row in rows:
        writer.writerow([safe_cell(row["meta"][c]) for c in META_COLUMNS]
                        + [safe_cell(row["fields"].get(n)) for n in field_names])
    return ("\ufeff" + out.getvalue()).encode("utf-8")  # BOM để Excel đọc đúng tiếng Việt


def render_json(manifest: dict, rows: list[dict]) -> bytes:
    documents = [{**row["meta"], "approval_status": review.APPROVED,
                  "fields": {k: (None if v is None else str(v)) for k, v in sorted(row["fields"].items())},
                  "corrected_fields": row["corrected"]} for row in rows]
    return json.dumps({"manifest": manifest, "documents": documents}, ensure_ascii=False, indent=2).encode("utf-8")


def _store_export(client_id: str, data: bytes) -> tuple[str, str]:
    from .main import store  # tránh import vòng; dùng chung kho ghi một lần

    digest = hashlib.sha256(data).hexdigest()
    try:
        # Kho ghi một lần chỉ nhận khóa <client_id>/<sha256> (G4T-36/37): file export cũng định danh theo mã băm nội dung.
        key = store.put(client_id, digest, data)
    except OriginalExists as exc:  # cùng nội dung -> cùng file, dùng lại
        key = str(exc)
    return key, digest


def _out(job: ExportJob) -> ExportOut:
    manifest = job.manifest or {}
    return ExportOut(id=job.id, client_id=job.client_id, engagement_id=job.engagement_id, batch_id=job.batch_id,
                     format=job.export_format, status=job.status, requested_by=job.requested_by,
                     document_ids=manifest.get("document_ids", []),
                     excluded=[ExcludedOut(**e) for e in manifest.get("excluded", [])], checksum=job.checksum,
                     created_at=_iso(job.created_at), finished_at=_iso(job.finished_at),
                     error_message=job.error_message)


def _deny(db: Session, exc: ApiError, batch: Batch, user: User, data: dict | None = None):
    reject_with_audit(db, exc, client_id=batch.client_id, entity_type="batch", entity_id=batch.id,
                      action="export_requested", actor=user.name,
                      data={"engagement_id": batch.engagement_id, **(data or {})})


def _select_documents(db: Session, batch: Batch, user: User, body: ExportIn) -> tuple[list[Document], list[dict]]:
    docs = _batch_documents(db, batch)
    # Requester chỉ được export các hồ sơ do chính mình gửi trong batch; Manager có thể export toàn engagement.
    perms = engagement_permissions(user, batch.client_id, batch.engagement_id)
    if DOCUMENT_READ not in perms:
        own_ids = set(db.scalars(
            select(Submission.document_id).where(
                Submission.batch_id == batch.id,
                Submission.actor == user.name,
                Submission.document_id.is_not(None),
            )
        ))
        docs = {document_id: doc for document_id, doc in docs.items() if document_id in own_ids}
    if body.document_ids is None:
        included = [d for d in docs.values() if d.review_status == review.APPROVED]
        excluded = [{"document_id": d.id, "reason": _exception_reason(d) or (d.review_status or "not_reviewed").lower()}
                    for d in docs.values() if d.review_status != review.APPROVED]
        if not included:
            _deny(db, ApiError("nothing_to_export"), batch, user, {"excluded": excluded})
    else:
        ids = list(dict.fromkeys(body.document_ids))
        for doc_id in ids:
            if doc_id not in docs:
                raise ApiError("not_found", document_id=doc_id)
        blocked = [{"document_id": i, "reason": (docs[i].review_status or "not_reviewed").lower()}
                   for i in ids if docs[i].review_status != review.APPROVED]
        if blocked:
            _deny(db, ApiError("export_not_allowed", document_id=blocked[0]["document_id"]), batch, user,
                  {"rejected": blocked})
        included, excluded = [docs[i] for i in ids], []
    included.sort(key=lambda d: (d.received_at, d.id))
    return included, excluded


@router.get("/exports", response_model=list[ExportOut])
def list_exports(batch_id: str | None = None, limit: int = 50, offset: int = 0,
                 db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Lịch sử Export Job theo đúng Engagement; Requester chỉ xem job do mình tạo."""
    if limit < 1 or limit > 200 or offset < 0:
        raise ApiError("invalid_request")
    clauses = []
    for (client_id, engagement_id), _roles in user.engagement_roles.items():
        perms = engagement_permissions(user, client_id, engagement_id)
        if EXPORT_CREATE not in perms:
            continue
        scope = [ExportJob.client_id == client_id, ExportJob.engagement_id == engagement_id]
        if DOCUMENT_READ not in perms:
            scope.append(ExportJob.requested_by == user.name)
        clauses.append(and_(*scope))
    if not clauses:
        return []
    stmt = select(ExportJob).where(or_(*clauses))
    if batch_id:
        batch, perms = batch_for(db, user, batch_id)
        if EXPORT_CREATE not in perms:
            raise ApiError("forbidden")
        stmt = stmt.where(ExportJob.batch_id == batch.id)
    rows = db.scalars(stmt.order_by(ExportJob.created_at.desc(), ExportJob.id.desc())
                      .offset(offset).limit(limit)).all()
    return [_out(job) for job in rows]


@router.post("/exports", response_model=ExportOut, status_code=201)
def create_export(body: ExportIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Tạo export cho một lô (cả lô hoặc tập hồ sơ đã duyệt). File được tạo ngay và tải qua /exports/{id}/download."""
    batch, perms = batch_for(db, user, body.batch_id)
    if EXPORT_CREATE not in perms:
        _deny(db, ApiError("forbidden"), batch, user)
    if batch.entity_id is None:
        raise ApiError("no_tax_entity")
    included, excluded = _select_documents(db, batch, user, body)

    job = ExportJob(client_id=batch.client_id, entity_id=batch.entity_id, export_format=body.format,
                    status="processing", requested_by=user.name, engagement_id=batch.engagement_id,
                    batch_id=batch.id)
    db.add(job)
    db.flush()
    cid = add_audit(db, client_id=batch.client_id, entity_type="export_job", entity_id=job.id,
                    action="export_requested", actor=user.name,
                    data={"batch_id": batch.id, "engagement_id": batch.engagement_id, "format": body.format,
                          "document_ids": [d.id for d in included], "excluded": excluded})
    manifest = {"manifest_version": MANIFEST_VERSION, "export_id": job.id, "client_id": batch.client_id,
                "engagement_id": batch.engagement_id, "batch_id": batch.id, "format": body.format,
                "requested_by": user.name, "requested_at": _iso(_now()),
                "document_ids": [d.id for d in included], "excluded": excluded,
                "documents": [{"document_id": d.id, "file_sha256": d.sha256} for d in included]}
    try:
        names, rows = _rows(db, batch, included)
        data = render_csv(names, rows) if body.format == "csv" else render_json(manifest, rows)
        job.storage_key, job.checksum = _store_export(batch.client_id, data)
        job.status, action = "completed", "export_completed"
    except Exception as exc:  # noqa: BLE001 - ghi nhận thất bại thay vì trả 500 không dấu vết
        logger.warning("export_failed export_id=%s error=%s", job.id, type(exc).__name__)
        job.status, job.error_message, action = "failed", "export_render_failed", "export_failed"
    job.finished_at = _now()
    job.manifest = {**manifest, "checksum_sha256": job.checksum}
    add_audit(db, client_id=batch.client_id, entity_type="export_job", entity_id=job.id, action=action,
              actor=user.name, outcome="success" if job.status == "completed" else "failure", correlation_id=cid,
              data={"checksum": job.checksum, "documents": len(included)})
    db.commit()
    log_audit(action=action, outcome="success" if job.status == "completed" else "failure",
              entity_type="export_job", entity_id=job.id, correlation_id=cid)
    return _out(job)


def _export_for(db: Session, user: User, export_id: str) -> ExportJob:
    job = db.get(ExportJob, export_id)
    if job is None or job.engagement_id is None:
        raise ApiError("not_found")
    perms = engagement_permissions(user, job.client_id, job.engagement_id)
    if not perms:
        raise ApiError("not_found")
    if EXPORT_CREATE not in perms:
        reject_with_audit(db, ApiError("forbidden"), client_id=job.client_id, entity_type="export_job",
                          entity_id=job.id, action="export_downloaded", actor=user.name)
    # Requester chỉ được xem/tải Export Job do chính mình tạo; Manager được xem toàn engagement.
    if DOCUMENT_READ not in perms and job.requested_by != user.name:
        raise ApiError("not_found")
    return job


@router.get("/exports/{export_id}", response_model=ExportOut)
def get_export(export_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _out(_export_for(db, user, export_id))


@router.get("/exports/{export_id}/download", responses={200: {"content": {"text/csv": {}, "application/json": {}}}})
def download_export(export_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from .main import store

    job = _export_for(db, user, export_id)
    if job.status != "completed" or job.storage_key is None:
        raise ApiError("not_found")
    data = store.get(job.storage_key)
    if hashlib.sha256(data).hexdigest() != job.checksum:  # file bị đổi sau khi export
        raise ApiError("not_found")
    cid = add_audit(db, client_id=job.client_id, entity_type="export_job", entity_id=job.id,
                    action="export_downloaded", actor=user.name, data={"checksum": job.checksum})
    db.commit()
    log_audit(action="export_downloaded", outcome="success", entity_type="export_job", entity_id=job.id,
              correlation_id=cid)
    name = f"thtax-export-{job.batch_id}-{job.id[:8]}.{job.export_format}"
    return Response(content=data, media_type=_MEDIA_TYPES[job.export_format],
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-Type-Options": "nosniff", "X-Checksum-SHA256": job.checksum})
