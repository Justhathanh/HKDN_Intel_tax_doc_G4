import hashlib
import os
import unicodedata
from datetime import datetime, timezone
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, File, Header, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, integrity, jobs, safety
from .audit import add_audit, log_audit, reject_unrecorded, reject_with_audit
from .auth import User, current_user
from .admin_users_api import router as admin_users_router
from .access_api import router as access_router
from .password_reset_api import router as password_reset_router
from .ai_api import router as ai_router
from .admin_api import router as admin_router
from .settings_api import router as settings_router
from .system_audit import notify_active_admins
from .review_api import router as review_router
from .approval_api import router as approval_router
from .google_oauth import router as google_oauth_router
from .export_api import router as export_router
from .tax_intelligence_api import router as tax_intelligence_router
from .trash_api import router as trash_router
from .engagement_api import router as engagement_router, require_open as require_open_engagement
from .authz import (
    BATCH_CREATE,
    CLIENT_CREATE,
    DOCUMENT_UPLOAD,
    DOCUMENT_REVIEW,
    DOCUMENT_APPROVE,
    ENTITY_MANAGE,
    JOB_RETRY,
    batch_for,
    can_read_all,
    client_for,
    document_for,
    engagement_permissions,
    engagement_scopes,
    job_for,
    visible_documents_condition,
    require_engagement,
    require_system,
    visible_document_ids,
)
from .db import get_db
from .errors import ApiError, api_error_handler, ERRORS
from .models import Batch, Client, Document, Engagement, ProcessingJob, StateEvent, Submission
from .domain_models import (
    ApprovalRecord,
    AuditLog,
    BatchApproval,
    TaxEntity,
    ExtractionRun,
    ExtractedField,
    FieldValidation,
    DocumentValidation,
)
from .schemas import (
    BatchIn,
    BatchOut,
    ClientIn,
    ClientOut,
    DeadLetterListOut,
    DocumentOut,
    DocumentReceipt,
    DocumentStatusOut,
    ErrorBody,
    JobErrorOut,
    JobList,
    JobOut,
    IntegrityOut,
    Manifest,
    RetryPolicyOut,
    StateEventOut,
    TaxEntityIn,
    TaxEntityOut,
    SubmissionHistory,
    DocumentExtractionOut,
)
from .states import State
from .storage import create_store, OriginalExists, LocalWriteOnceStore, StorageIntegrityError

_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]
_cors_origin_regex = os.getenv("CORS_ORIGIN_REGEX") or None

app = FastAPI(title="THTax Intelligent Tax Document Ingestion", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=_cors_origin_regex,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Correlation-ID"],
)
app.add_exception_handler(ApiError, api_error_handler)
app.include_router(access_router)
app.include_router(password_reset_router)
app.include_router(ai_router)
app.include_router(admin_router)
app.include_router(admin_users_router)
app.include_router(settings_router)
app.include_router(review_router)  # G4T-98
app.include_router(approval_router)  # G4T-33
app.include_router(export_router)  # G4T-60
app.include_router(google_oauth_router)
app.include_router(tax_intelligence_router)
app.include_router(trash_router)
app.include_router(engagement_router)  # G4T-106
store = create_store()

# Mô tả viết tường minh để đặc tả không đổi theo phiên bản Python
_ERROR_DESCRIPTIONS = {
    400: "Yêu cầu không hợp lệ", 401: "Chưa xác thực", 403: "Không có quyền thực hiện thao tác", 404: "Không tìm thấy hoặc không có quyền",
    409: "Idempotency-Key đã dùng cho file khác", 413: "File quá lớn", 415: "Định dạng không được hỗ trợ",
    422: "File không xử lý được", 503: "Kho lưu trữ tạm thời không khả dụng", 500: "Lỗi kho lưu trữ",
}


def _errors(*codes: int, overrides: dict[int, str] | None = None) -> dict:
    overrides = overrides or {}
    return {
        c: {
            "model": ErrorBody,
            "description": overrides.get(c, _ERROR_DESCRIPTIONS[c]),
        }
        for c in codes
    }


UPLOAD_ERRORS = _errors(400, 401, 403, 404, 409, 413, 415, 422, 500, 503)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:  # SQLite trả về thời gian không có múi giờ
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def clean_name(name: str | None) -> str:
    """Bỏ đường dẫn và ký tự điều khiển; chuẩn NFC để giữ đúng dấu tiếng Việt."""
    base = unicodedata.normalize("NFC", (name or "").replace("\\", "/").rsplit("/", 1)[-1])
    base = "".join(ch for ch in base if unicodedata.category(ch) != "Cc").strip()
    return base[-255:] or "unnamed"


def _batch_or_404(db: Session, user: User, batch_id: str, permission: str | None = None) -> Batch:
    return batch_for(db, user, batch_id, permission)[0]


def _receipt(sub: Submission, doc: Document, duplicate: bool, status_code: int) -> JSONResponse:
    body = DocumentReceipt(
        document_id=doc.id, submission_id=sub.id, batch_id=sub.batch_id, file_name=sub.file_name,
        size=doc.size, sha256=doc.sha256, mime_type=doc.mime_type, page_count=doc.page_count,
        channel=sub.channel, uploaded_by=sub.actor, status=doc.status, duplicate=duplicate,
        received_at=_iso(sub.received_at))
    return JSONResponse(status_code=status_code, content=body.model_dump())


def _read_limited(file: UploadFile) -> bytes | None:
    """Trả None nếu vượt giới hạn; không đọc file quá lớn vào bộ nhớ."""
    if file.size is not None and file.size > safety.MAX_BYTES:
        return None
    data = file.file.read(safety.MAX_BYTES + 1)
    return None if len(data) > safety.MAX_BYTES else data


def _save_original(client_id: str, digest: str, data: bytes) -> str:
    try:
        return store.put(client_id, digest, data)
    except OriginalExists as exc:
        key = str(exc)
        if not store.matches(key, client_id, digest) or hashlib.sha256(store.get(key)).hexdigest() != digest:
            raise StorageIntegrityError("original_tampered") from None
        return key


def _upload_event(db, batch, user, cid, outcome, sub=None, code=None, replay=False):
    if sub is not None:
        db.add(sub)
        db.flush()
    metadata = {"batch_id": batch.id, "replay": replay}
    if code:
        metadata["error_code"] = code if code in ERRORS else "invalid_input"
    if sub is not None:
        metadata.update(submission_id=sub.id, document_id=sub.document_id)
    audit.record(db, client_id=batch.client_id, actor=user.name, cid=cid,
                 action="document_uploaded", entity_type="submission" if sub else "batch",
                 entity_id=sub.id if sub else batch.id, outcome=outcome, **metadata)


def _read_verified(db, doc, actor, cid, action):
    try:
        return integrity.verified_read(store, doc)
    except integrity.IntegrityFailure as exc:
        integrity.record_failure(db, doc, actor, cid, exc.code)
        audit.record(db, client_id=doc.client_id, actor=actor, cid=cid,
                     action=action, entity_type="document", entity_id=doc.id,
                     outcome="failure", error_code=exc.code)
        db.commit()
        raise ApiError(exc.code) from None


def _accept(db: Session, batch: Batch, user: User, key: str, name: str, data: bytes | None,
            digest: str | None, size: int, verdict: safety.Verdict, cid=None) -> JSONResponse:
    cid = cid or audit.correlation()
    db.info["audit_correlation_id"] = cid
    prior = db.scalar(select(Submission).where(
        Submission.client_id == batch.client_id, Submission.idempotency_key == key))
    if prior is not None:
        # Never return another actor's or engagement's receipt for a reused key.
        if prior.batch_id != batch.id or prior.actor != user.name or prior.sha256 != digest:
            _upload_event(db, batch, user, cid, "conflict", code="idempotency_key_conflict", replay=True)
            db.commit()
            raise ApiError("idempotency_key_conflict")
        if prior.deleted_at is not None:
            _upload_event(db, batch, user, cid, "conflict", prior, "idempotency_key_conflict", replay=True)
            db.commit()
            raise ApiError("idempotency_key_conflict")
        if prior.outcome in ("rejected", "quarantined"):
            _upload_event(db, batch, user, cid, prior.outcome, prior, prior.reason, replay=True)
            db.commit()
            raise ApiError(prior.reason or "quarantined", prior.id, prior.document_id)
        doc = db.get(Document, prior.document_id)
        if doc.status == State.QUARANTINED:
            _upload_event(db, batch, user, cid, "quarantined", prior, "quarantined", replay=True)
            db.commit()
            raise ApiError("quarantined", prior.id, doc.id)
        _read_verified(db, doc, user.name, cid, "document_uploaded")
        _upload_event(db, batch, user, cid, "duplicate", prior, replay=True)
        db.commit()
        return _receipt(prior, doc, True, 200)

    sub = Submission(client_id=batch.client_id, entity_id=batch.entity_id, batch_id=batch.id, idempotency_key=key, file_name=name,
                     sha256=digest, size=size, actor=user.name, outcome="accepted")
    if not verdict.ok and not verdict.quarantine:
        sub.outcome, sub.reason = "rejected", verdict.reason
        _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
        db.commit()
        raise ApiError(verdict.reason, sub.id)

    existing = db.scalar(select(Document).where(
        Document.client_id == batch.client_id, Document.sha256 == digest))
    if existing is not None:
        # The composite FK requires the same tax entity. Do not disclose an ID outside it.
        if existing.entity_id != batch.entity_id:
            sub.outcome, sub.reason = "rejected", "duplicate_entity_conflict"
            _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
            db.commit()
            raise ApiError(sub.reason, sub.id)
        sub.document_id = existing.id
        if verdict.quarantine or existing.status == State.QUARANTINED:
            sub.outcome, sub.reason = "quarantined", verdict.reason or "quarantined"
            _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
            db.commit()
            raise ApiError(sub.reason, sub.id, existing.id)
        try:
            _read_verified(db, existing, user.name, cid, "document_uploaded")
        except ApiError as exc:
            sub.outcome, sub.reason = "rejected", exc.code
            _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
            db.commit()
            raise
        sub.outcome, sub.reason = "duplicate", "same_hash_in_client"
        _upload_event(db, batch, user, cid, sub.outcome, sub)
        db.commit()
        return _receipt(sub, existing, True, 200)

    try:
        storage_key = _save_original(batch.client_id, digest, data)
    except (StorageIntegrityError, FileNotFoundError):
        sub.outcome, sub.reason = "rejected", "original_storage_conflict"
        _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
        audit.record(db, client_id=batch.client_id, actor=user.name, cid=cid,
                     action="integrity_failure", entity_type="submission", entity_id=sub.id,
                     outcome="failure", error_code="original_storage_conflict")
        db.commit()
        raise ApiError(sub.reason, sub.id) from None
    except (OSError, BotoCoreError, ClientError):
        sub.outcome, sub.reason = "rejected", "original_storage_unavailable"
        _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
        db.commit()
        raise ApiError(sub.reason, sub.id) from None
    doc = Document(client_id=batch.client_id, entity_id=batch.entity_id, batch_id=batch.id, original_name=name,
                   mime_type=safety.MIME.get(verdict.kind or "", "application/octet-stream"),
                   size=size, page_count=verdict.page_count, sha256=digest,
                   storage_key=storage_key,
                   status=State.QUARANTINED if verdict.quarantine else State.RECEIVED,
                   uploaded_by=user.name)
    db.add(doc)
    db.flush()
    db.add(StateEvent(document_id=doc.id, from_state=None, to_state=doc.status, actor=user.name,
                      reason=verdict.reason or "upload"))
    sub.document_id = doc.id
    audit.record(db, client_id=doc.client_id, actor=user.name, cid=cid,
                 action="original_preserved", entity_type="document", entity_id=doc.id,
                 sha256=doc.sha256, size=doc.size, signature_status="not_verified")
    if verdict.quarantine:
        sub.outcome, sub.reason = "quarantined", verdict.reason
    else:
        jobs.enqueue(db, doc, correlation_id=cid)
    _upload_event(db, batch, user, cid, sub.outcome, sub, sub.reason)
    db.commit()
    if verdict.quarantine:
        raise ApiError(verdict.reason, sub.id, doc.id)
    return _receipt(sub, doc, False, 201)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/retry-policy", response_model=RetryPolicyOut, responses=_errors(401))
def get_retry_policy(_: User = Depends(current_user)) -> RetryPolicyOut:
    return RetryPolicyOut(**jobs.retry_policy())


@app.post("/clients", status_code=201, response_model=ClientOut, responses=_errors(401, 403))
def create_client(
    body: ClientIn,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Chỉ administrator được tạo khách hàng (quyết định PO)."""
    try:
        require_system(user, CLIENT_CREATE)
    except ApiError as exc:
        # Chưa có client nên không có client_id để gắn vào audit_logs; chỉ ghi log vận hành và trả correlation ID.
        reject_unrecorded(exc, action="client_created", entity_type="client")

    client = Client(name=body.name, tax_id=body.tax_id)
    db.add(client)
    db.flush()

    db.add(TaxEntity(client_id=client.id, tax_id=body.tax_id, legal_name=body.name))

    client_id = client.id
    correlation_id = add_audit(db, client_id=client_id, entity_type="client", entity_id=client_id,
                               action="client_created", actor=user.name)
    notify_active_admins(
        db,
        notification_type="client_created",
        title="Đã thêm khách hàng",
        message=f"Đã thêm khách hàng {client.name}.",
    )
    db.commit()
    log_audit(action="client_created", outcome="success", entity_type="client", entity_id=client_id,
              correlation_id=correlation_id)

    response.headers["X-Correlation-ID"] = correlation_id
    return ClientOut(id=client.id, name=client.name, tax_id=client.tax_id)


@app.post("/clients/{client_id}/entities", status_code=201, response_model=TaxEntityOut,
          responses=_errors(401, 403, 404, 409, overrides={409: "Mã số thuế đã tồn tại trong khách hàng."},))
def create_tax_entity(client_id: str, body: TaxEntityIn, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    client_for(db, user, client_id, ENTITY_MANAGE)
    client = db.get(Client, client_id)
    entity = TaxEntity(client_id=client_id, tax_id=body.tax_id, legal_name=body.legal_name,
                       address=body.address, representative_name=body.representative_name)
    db.add(entity)
    notify_active_admins(
        db,
        notification_type="tax_entity_created",
        title="Đã thêm pháp nhân",
        message=f"Đã thêm pháp nhân {entity.legal_name} cho khách hàng {client.name}.",
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()

        diagnostic = getattr(
            getattr(exc.orig, "diag", None),
            "constraint_name",
            None,
        )

        sqlite_duplicate = (
            getattr(exc.orig, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
            and str(exc.orig)
            == "UNIQUE constraint failed: tax_entities.client_id, tax_entities.tax_id"
        )

        if diagnostic == "uq_tax_entities_client_tax_id" or sqlite_duplicate:
            raise ApiError("duplicate_tax_id") from exc

        raise

    db.refresh(entity)

    return TaxEntityOut(id=entity.id, client_id=entity.client_id, tax_id=entity.tax_id,
                        legal_name=entity.legal_name, address=entity.address,
                        representative_name=entity.representative_name, is_active=entity.is_active)


@app.post(
    "/batches",
    status_code=201,
    response_model=BatchOut,
    responses=_errors(
        400, 401, 403, 404, 409,
        overrides={
            400: "Khách hàng có nhiều pháp nhân; cần chỉ định entity_id khi tạo batch.",
            409: "Khách hàng chưa có pháp nhân đang hoạt động để tạo batch.",
        },
    ),
)
def create_batch(
    body: BatchIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    # Phải có role được tạo lô trong đúng engagement này (engagement do administrator tạo và phân quyền).
    require_engagement(user, body.client_id, body.engagement_id, BATCH_CREATE)
    require_open_engagement(db, body.client_id, body.engagement_id)  # G4T-106: engagement đóng không nhận lô mới

    if body.entity_id:
        entity = db.get(TaxEntity, body.entity_id)

        if entity is None or entity.client_id != body.client_id or not entity.is_active:
            raise ApiError("not_found")

    else:
        entities = db.scalars(
            select(TaxEntity)
            .where(
                TaxEntity.client_id == body.client_id,
                TaxEntity.is_active.is_(True),
            )
            .order_by(TaxEntity.created_at)
        ).all()

        if not entities:
            raise ApiError("no_tax_entity")

        if len(entities) > 1:
            raise ApiError("entity_selection_required")

        entity = entities[0]

    batch = Batch(
        client_id=body.client_id,
        entity_id=entity.id,
        engagement_id=body.engagement_id,
        created_by=user.name,
    )

    db.add(batch)
    db.commit()

    return BatchOut(
        id=batch.id,
        client_id=batch.client_id,
        engagement_id=batch.engagement_id,
        entity_id=batch.entity_id,
    )


@app.post("/batches/{batch_id}/documents", status_code=201, response_model=DocumentReceipt,
          responses={200: {"model": DocumentReceipt, "description": "File đã có; trả Document ID cũ"}, **UPLOAD_ERRORS})
def upload_document(
    batch_id: str,
    file: Annotated[UploadFile | None, File(description="Một file PDF, JPG, PNG hoặc XML, tối đa 20 MiB")] = None,
    idempotency_key: Annotated[str | None, Header(description="Bắt buộc; UUID sinh cho mỗi lần chọn file")] = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    cid = audit.correlation()
    try:
        batch = _batch_or_404(db, user, batch_id, DOCUMENT_UPLOAD)
    except ApiError as exc:
        audit.denied("document_uploaded", cid, exc.code)
        exc.correlation_id = cid
        raise
    engagement = db.get(Engagement, (batch.client_id, batch.engagement_id))
    if engagement is not None and engagement.status == "closed":  # G4T-106
        _upload_event(db, batch, user, cid, "rejected", code="engagement_closed")
        db.commit()
        exc = ApiError("engagement_closed")
        exc.correlation_id = cid
        raise exc
    code = ("missing_idempotency_key" if not idempotency_key else
            "invalid_idempotency_key" if len(idempotency_key) > 128 else
            "empty_file" if file is None else None)
    if code:
        _upload_event(db, batch, user, cid, "rejected", code=code)
        db.commit()
        exc = ApiError(code)
        exc.correlation_id = cid
        raise exc

    name = clean_name(file.filename)
    data = _read_limited(file)
    if data is None:
        size, digest = file.size or safety.MAX_BYTES + 1, None
        verdict = safety.Verdict(False, reason="file_too_large")
    else:
        size, digest = len(data), hashlib.sha256(data).hexdigest()
        verdict = safety.inspect(name, data)

    for attempt in (1, 2):
        try:
            response = _accept(db, batch, user, idempotency_key, name, data, digest, size, verdict, cid)
            response.headers["X-Correlation-ID"] = cid
            return response
        except ApiError as exc:
            exc.correlation_id = cid
            raise
        except IntegrityError:  # hai request cùng file chạy đồng thời: lần sau đọc lại kết quả đã có
            db.rollback()
            if attempt == 2:
                raise


@app.get(
    "/submissions",
    response_model=SubmissionHistory,
    responses=_errors(401),
)
def list_submissions(
    response: Response,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Lịch sử các lần gửi do chính người dùng thực hiện trong phạm vi được cấp quyền."""

    cid = audit.correlation()
    # Submission history belongs to its uploader; document.read must not expose other users' uploads.
    scope = and_(
        visible_documents_condition(user),
        Submission.deleted_at.is_(None),
        *([] if user.is_admin else [Submission.actor == user.name]),
    )

    total = db.scalar(
        select(func.count())
        .select_from(Submission)
        .join(Batch, Batch.id == Submission.batch_id)
        .where(scope)
    ) or 0

    rows = db.execute(
        select(Submission, Document.status, Document.review_status)
        .join(Batch, Batch.id == Submission.batch_id)
        .outerjoin(Document, Submission.document_id == Document.id)
        .where(scope)
        .order_by(Submission.received_at.desc(), Submission.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = [
        {
            "submission_id": submission.id,
            "batch_id": submission.batch_id,
            "file_name": submission.file_name,
            "size": submission.size,
            "sha256": submission.sha256,
            "outcome": submission.outcome,
            "reason": submission.reason,
            "document_id": submission.document_id,
            "status": status,
            "review_status": review_status,
            "uploaded_by": submission.actor,
            "received_at": _iso(submission.received_at),
        }
        for submission, status, review_status in rows
    ]

    for sub, _, _ in rows:
        audit.record(db, client_id=sub.client_id, actor=user.name, cid=cid,
                     action="submission_accessed", entity_type="submission", entity_id=sub.id,
                     document_id=sub.document_id, batch_id=sub.batch_id)
    db.commit()
    response.headers["X-Correlation-ID"] = cid
    return SubmissionHistory(
        total=total,
        limit=limit,
        offset=offset,
        items=items,
    )


@app.get("/workflow-history")
def list_workflow_history(
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Lịch sử nghiệp vụ theo người thực hiện; không thay thế audit trail toàn hệ thống."""
    reviewer_scopes = []
    manager_scopes = []
    for client_id, engagement_id in engagement_scopes(db, user):
        permissions = engagement_permissions(user, client_id, engagement_id)
        scope = and_(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
        if DOCUMENT_REVIEW in permissions:
            reviewer_scopes.append(scope)
        if DOCUMENT_APPROVE in permissions:
            manager_scopes.append(scope)

    items = []
    if reviewer_scopes:
        rows = db.execute(
            select(AuditLog, Document, Submission, Batch)
            .join(Document, Document.id == AuditLog.entity_id)
            .join(Submission, Submission.document_id == Document.id)
            .join(Batch, Batch.id == Submission.batch_id)
            .where(
                AuditLog.entity_type == "document",
                AuditLog.client_id == Batch.client_id,
                Document.client_id == Batch.client_id,
                AuditLog.actor == user.name,
                AuditLog.action.in_(("field_corrected", "review_marked_ready", "review_submitted")),
                AuditLog.after_data["outcome"].as_string() == "success",
                or_(*reviewer_scopes),
            )
            .order_by(AuditLog.created_at.desc(), Submission.received_at.desc(), AuditLog.id.desc())
        ).all()
        seen = set()
        for event, document, submission, batch in rows:
            if event.id in seen:
                continue
            seen.add(event.id)
            data = event.after_data or {}
            items.append({
                "event_id": event.id,
                "role": "reviewer",
                "event": event.action,
                "event_at": _iso(event.created_at),
                "document_id": document.id,
                "batch_id": batch.id,
                "file_name": submission.file_name,
                "uploaded_by": submission.actor,
                "received_at": _iso(submission.received_at),
                "status": document.status,
                "review_status": document.review_status,
                "reason": data.get("reason") or data.get("field_name"),
                "returned_to": None,
                "actor": event.actor,
            })

    if manager_scopes:
        approvals = db.scalars(
            select(BatchApproval)
            .join(Batch, Batch.id == BatchApproval.batch_id)
            .where(BatchApproval.actor == user.name, or_(*manager_scopes))
            .order_by(BatchApproval.created_at.desc(), BatchApproval.id.desc())
        ).all()
        for approval in approvals:
            for document_id in approval.document_ids or []:
                row = db.execute(
                    select(Document, Submission)
                    .join(Submission, Submission.document_id == Document.id)
                    .where(Document.id == document_id, Submission.batch_id == approval.batch_id)
                    .order_by(Submission.received_at.desc(), Submission.id.desc())
                    .limit(1)
                ).first()
                if row is None:
                    continue
                document, submission = row
                record = db.scalar(
                    select(ApprovalRecord)
                    .where(
                        ApprovalRecord.document_id == document_id,
                        ApprovalRecord.client_id == approval.client_id,
                        ApprovalRecord.actor == user.name,
                        ApprovalRecord.decision == approval.decision,
                    )
                    .order_by(ApprovalRecord.decided_at.desc(), ApprovalRecord.id.desc())
                    .limit(1)
                )
                items.append({
                    "event_id": f"{approval.id}:{document_id}",
                    "role": "engagement_manager",
                    "event": approval.decision,
                    "event_at": _iso(approval.created_at),
                    "document_id": document.id,
                    "batch_id": approval.batch_id,
                    "file_name": submission.file_name,
                    "uploaded_by": submission.actor,
                    "received_at": _iso(submission.received_at),
                    "status": document.status,
                    "review_status": document.review_status,
                    "reason": approval.note or (record.reason if record else None),
                    "returned_to": approval.returned_to,
                    "actor": approval.actor,
                })

    items.sort(key=lambda item: item["event_at"] or "", reverse=True)
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset:offset + limit]}


@app.delete("/submissions/{submission_id}", status_code=204, responses=_errors(401, 403, 404, 409))
def delete_rejected_submission(submission_id: str, db: Session = Depends(get_db),
                               user: User = Depends(current_user)):
    """Chuyển upload bị từ chối kỹ thuật vào thùng rác; không xóa Document đã được tạo/tiếp nhận."""
    sub = db.get(Submission, submission_id)
    if sub is None:
        raise ApiError("not_found")
    try:
        batch, _ = batch_for(db, user, sub.batch_id, DOCUMENT_UPLOAD)
    except ApiError:
        raise ApiError("not_found") from None
    if batch.client_id != sub.client_id or sub.actor != user.name:
        raise ApiError("not_found")
    if sub.outcome != "rejected" or sub.document_id is not None:
        reject_with_audit(
            db, ApiError("submission_not_deletable"), client_id=sub.client_id,
            entity_type="submission", entity_id=sub.id, action="submission_trashed", actor=user.name,
        )
    if sub.deleted_at is not None:
        return Response(status_code=204)
    cid = add_audit(
        db, client_id=sub.client_id, entity_type="submission", entity_id=sub.id,
        action="submission_trashed", actor=user.name,
        data={"batch_id": sub.batch_id, "reason_code": sub.reason or "technical_rejection"},
    )
    sub.deleted_at = datetime.now(timezone.utc)
    sub.deleted_by = user.name
    db.commit()
    log_audit(action="submission_trashed", outcome="success", entity_type="submission",
              entity_id=submission_id, correlation_id=cid)
    return Response(status_code=204)


def _access_document(db, user, document_id, cid, action):
    try:
        return document_for(db, user, document_id)
    except ApiError as exc:
        audit.denied(action, cid, exc.code)
        exc.correlation_id = cid
        raise


def _document_access_event(db, doc, user, cid, action, outcome="success", **metadata):
    audit.record(db, client_id=doc.client_id, actor=user.name, cid=cid,
                 action=action, entity_type="document", entity_id=doc.id,
                 outcome=outcome, **metadata)
    db.commit()


def _visible_doc_out(db, user, doc):
    sub = db.scalar(select(Submission).join(Batch, Batch.id == Submission.batch_id)
                    .where(Submission.document_id == doc.id, visible_documents_condition(user))
                    .order_by(Submission.received_at, Submission.id).limit(1))
    if sub is None:
        raise ApiError("not_found")
    return DocumentOut(document_id=doc.id, batch_id=sub.batch_id, file_name=sub.file_name,
                       size=doc.size, sha256=doc.sha256, mime_type=doc.mime_type,
                       page_count=doc.page_count, status=doc.status, uploaded_by=sub.actor,
                       received_at=_iso(sub.received_at))


@app.get("/documents", response_model=list[DocumentOut])
def search_documents(response: Response, q: Annotated[str | None, Query(max_length=255)] = None,
                     limit: Annotated[int, Query(ge=1, le=100)] = 50,
                     offset: Annotated[int, Query(ge=0)] = 0,
                     db: Session = Depends(get_db), user: User = Depends(current_user)):
    # Scope first, then filter and paginate; no unscoped total or filename leaks.
    cid = audit.correlation()
    visible = visible_document_ids(user)
    if q:
        visible = visible.where(Submission.file_name.icontains(q, autoescape=True))
    stmt = select(Document).where(Document.id.in_(visible))
    docs = db.scalars(stmt.order_by(Document.received_at.desc(), Document.id).limit(limit).offset(offset)).all()
    for doc in docs:
        audit.record(db, client_id=doc.client_id, actor=user.name, cid=cid,
                     action="document_accessed", entity_type="document", entity_id=doc.id)
    db.commit()
    response.headers["X-Correlation-ID"] = cid
    return [_visible_doc_out(db, user, doc) for doc in docs]


@app.get("/documents/{document_id}/integrity", response_model=IntegrityOut, responses=_errors(401, 404, 409, 503))
def verify_document(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    cid = audit.correlation()
    doc = _access_document(db, user, document_id, cid, "integrity_verified")
    try:
        _read_verified(db, doc, user.name, cid, "integrity_verified")
    except ApiError as exc:
        exc.correlation_id = cid
        raise
    _document_access_event(db, doc, user, cid, "integrity_verified")
    return JSONResponse({"document_id": doc.id, "sha256": doc.sha256, "integrity": "verified",
                         "signature_status": "not_verified"}, headers={"X-Correlation-ID": cid})


@app.get("/documents/{document_id}/original", response_class=Response,
         responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
                    **_errors(401, 404, 409, 422, 503)})
def download_original(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    cid = audit.correlation()
    doc = _access_document(db, user, document_id, cid, "original_downloaded")
    if doc.status == State.QUARANTINED:
        _document_access_event(db, doc, user, cid, "original_downloaded", "denied", error_code="quarantined")
        exc = ApiError("quarantined")
        exc.correlation_id = cid
        raise exc
    try:
        data = _read_verified(db, doc, user.name, cid, "original_downloaded")
    except ApiError as exc:
        exc.correlation_id = cid
        raise
    _document_access_event(db, doc, user, cid, "original_downloaded")
    # Always force attachment; do not render untrusted active documents inline.
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename=original",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "X-Correlation-ID": cid})


@app.get("/documents/{document_id}", response_model=DocumentOut, responses=_errors(401, 404))
def get_document(document_id: str, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    cid = audit.correlation()
    doc = _access_document(db, user, document_id, cid, "document_accessed")
    _document_access_event(db, doc, user, cid, "document_accessed")
    response.headers["X-Correlation-ID"] = cid
    return _visible_doc_out(db, user, doc)


@app.get("/documents/{document_id}/status", response_model=DocumentStatusOut, responses=_errors(401, 404))
def get_document_status(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Trạng thái xử lý hiện tại, lỗi gần nhất (nếu có) và lịch sử chuyển trạng thái của tài liệu (G4T-5)."""
    doc = document_for(db, user, document_id)
    events = db.scalars(
        select(StateEvent)
        .where(StateEvent.document_id == doc.id)
        .order_by(StateEvent.at.asc(), StateEvent.id.asc())
    ).all()
    latest_job = db.scalar(
        select(ProcessingJob)
        .where(ProcessingJob.document_id == doc.id)
        .order_by(ProcessingJob.attempt_no.desc(), ProcessingJob.created_at.desc())
        .limit(1)
    )
    latest_error = None
    if latest_job is not None and latest_job.error_code:
        latest_error = JobErrorOut(
            code=latest_job.error_code,
            message=latest_job.error_message or "",
            retryable=bool(latest_job.error_retryable),
        )
    return DocumentStatusOut(
        document_id=doc.id,
        status=doc.status,
        latest_job_status=latest_job.status if latest_job else None,
        latest_error=latest_error,
        events=[
            StateEventOut(
                id=ev.id,
                from_state=ev.from_state,
                to_state=ev.to_state,
                actor=ev.actor,
                reason=ev.reason,
                at=_iso(ev.at),
            )
            for ev in events
        ],
    )


@app.get("/batches/{batch_id}/manifest", response_model=Manifest, responses=_errors(401, 404))
def manifest(batch_id: str, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    cid = audit.correlation()
    try:
        batch, perms = batch_for(db, user, batch_id)
    except ApiError as exc:
        audit.denied("manifest_accessed", cid, exc.code)
        exc.correlation_id = cid
        raise
    in_scope = [Submission.batch_id == batch.id, Submission.deleted_at.is_(None)]
    if not can_read_all(perms):  # requester: chỉ các file do chính mình gửi
        in_scope.append(Submission.actor == user.name)
    rows = db.execute(select(Submission, Document.status).outerjoin(Document, Submission.document_id == Document.id)
                      .where(*in_scope).order_by(Submission.received_at)).all()
    counts = dict(db.execute(select(Submission.outcome, func.count()).where(*in_scope)
                             .group_by(Submission.outcome)).all())
    audit.record(db, client_id=batch.client_id, actor=user.name, cid=cid,
                 action="manifest_accessed", entity_type="batch", entity_id=batch.id)
    db.commit()
    response.headers["X-Correlation-ID"] = cid
    return Manifest(batch_id=batch.id, submissions=len(rows), by_outcome=counts, items=[{
        "submission_id": s.id, "file_name": s.file_name, "size": s.size, "sha256": s.sha256, "outcome": s.outcome,
        "reason": s.reason, "document_id": s.document_id, "status": status, "uploaded_by": s.actor,
        "received_at": _iso(s.received_at)} for s, status in rows])


@app.get(
    "/documents/{document_id}/extraction",
    response_model=DocumentExtractionOut,
    responses=_errors(401, 404),
)
def get_document_extraction(
    document_id: str,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Trả kết quả trích xuất mới nhất và lịch sử validation của chứng từ."""

    cid = audit.correlation()
    doc = _access_document(db, user, document_id, cid, "extraction_accessed")
    _document_access_event(db, doc, user, cid, "extraction_accessed")
    response.headers["X-Correlation-ID"] = cid

    run = db.scalar(
        select(ExtractionRun)
        .where(ExtractionRun.document_id == doc.id)
        .order_by(
            ExtractionRun.started_at.desc(),
            ExtractionRun.id.desc(),
        )
        .limit(1)
    )

    if run is None:
        return DocumentExtractionOut(
            document_id=doc.id,
            run=None,
            fields=[],
            field_validations=[],
            document_validations=[],
        )

    field_rows = db.scalars(
        select(ExtractedField)
        .where(ExtractedField.extraction_run_id == run.id)
        .order_by(ExtractedField.created_at, ExtractedField.id)
    ).all()

    field_ids = [field.id for field in field_rows]

    validation_rows = []
    if field_ids:
        validation_rows = db.scalars(
            select(FieldValidation)
            .where(FieldValidation.extracted_field_id.in_(field_ids))
            .order_by(FieldValidation.created_at, FieldValidation.id)
        ).all()

    document_validation_rows = db.scalars(
        select(DocumentValidation)
        .where(DocumentValidation.document_id == doc.id)
        .order_by(DocumentValidation.created_at, DocumentValidation.id)
    ).all()

    return DocumentExtractionOut(
        document_id=doc.id,
        run={
            "id": run.id,
            "job_id": run.job_id,
            "extractor_name": run.extractor_name,
            "extractor_version": run.extractor_version,
            "status": run.status,
            "started_at": _iso(run.started_at),
            "finished_at": _iso_or_none(run.finished_at),
            "error_code": run.error_code,
            "metadata": run.metadata_json,
        },
        fields=[
            {
                "id": field.id,
                "field_name": field.field_name,
                "raw_value": field.raw_value,
                "normalized_value": field.normalized_value,
                "confidence": (
                    float(field.confidence)
                    if field.confidence is not None
                    else None
                ),
                "source_anchor": field.source_anchor,
                "field_status": field.field_status,
                "extraction_method": field.extraction_method,
            }
            for field in field_rows
        ],
        field_validations=[
            {
                "id": item.id,
                "extracted_field_id": item.extracted_field_id,
                "rule_code": item.rule_code,
                "status": item.status,
                "message": item.message,
                "expected_value": item.expected_value,
                "actual_value": item.actual_value,
                "created_at": _iso(item.created_at),
            }
            for item in validation_rows
        ],
        document_validations=[
            {
                "id": item.id,
                "validation_scope": item.validation_scope,
                "rule_code": item.rule_code,
                "status": item.status,
                "message": item.message,
                "details": item.details,
                "created_at": _iso(item.created_at),
            }
            for item in document_validation_rows
        ],
    )


def _iso_or_none(value: datetime | None) -> str | None:
    return _iso(value) if value is not None else None


def _duration_ms(job: ProcessingJob) -> int | None:
    """Thời lượng một lần thử, tính từ started_at đến finished_at (dùng cho lịch sử chạy, G4T-76)."""
    if job.started_at is None or job.finished_at is None:
        return None
    started = job.started_at if job.started_at.tzinfo else job.started_at.replace(tzinfo=timezone.utc)
    finished = job.finished_at if job.finished_at.tzinfo else job.finished_at.replace(tzinfo=timezone.utc)
    return max(0, int((finished - started).total_seconds() * 1000))


def _job_out(job: ProcessingJob) -> JobOut:
    status = jobs.JobStatus(job.status)
    error = None
    if job.error_code:
        error = JobErrorOut(code=job.error_code, message=job.error_message or "", retryable=bool(job.error_retryable))
    return JobOut(
        job_id=job.id, document_id=job.document_id, job_type=job.job_type, status=status,
        display_status=jobs.DISPLAY_STATUS[status], will_retry=status == jobs.JobStatus.FAILED,
        attempt_no=job.attempt_no, max_attempts=job.max_attempts, retry_of_job_id=job.retry_of_job_id,
        correlation_id=job.correlation_id, processor_version=job.processor_version,
        created_at=_iso(job.created_at), next_attempt_at=_iso(job.next_attempt_at),
        started_at=_iso_or_none(job.started_at), finished_at=_iso_or_none(job.finished_at),
        duration_ms=_duration_ms(job), error=error)


@app.get("/jobs/dead-letter", response_model=DeadLetterListOut, responses=_errors(401))
def list_dead_letter(
    response: Response,
    unresolved_only: bool = True,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows, total = jobs.list_dead_letter_jobs(
        db, visible_document_ids(user), unresolved_only=unresolved_only, limit=limit, offset=offset
    )
    cid = audit.correlation()
    for job in rows:
        audit.record(db, client_id=job.client_id, actor=user.name, cid=cid,
                     action="job_accessed", entity_type="processing_job", entity_id=job.id,
                     document_id=job.document_id)
    db.commit()
    response.headers["X-Correlation-ID"] = cid
    return DeadLetterListOut(total=total, items=[_job_out(j) for j in rows])


@app.get("/jobs/{job_id}", response_model=JobOut, responses=_errors(401, 404))
def get_job(job_id: str, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Trạng thái một lần thử xử lý. Job của khách hàng khác trả 404 như không tồn tại."""
    cid = audit.correlation()
    try:
        job = job_for(db, user, job_id)
    except ApiError as exc:
        audit.denied("job_accessed", cid, exc.code)
        exc.correlation_id = cid
        raise
    audit.record(db, client_id=job.client_id, actor=user.name, cid=cid,
                 action="job_accessed", entity_type="processing_job", entity_id=job.id,
                 document_id=job.document_id)
    db.commit()
    response.headers["X-Correlation-ID"] = cid
    return _job_out(job)


@app.post(
    "/jobs/{job_id}/retry",
    status_code=201,
    response_model=JobOut,
    responses={
        200: {"model": JobOut, "description": "Job đang chờ hoặc đang chạy"},
        **_errors(401, 403, 404),
        409: {"model": ErrorBody, "description": "Job không ở trạng thái có thể thử lại"},
        **_errors(422),
    },
)
def retry_job(job_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Retry thủ công: chỉ engagement_manager của engagement chứa hồ sơ (ma trận quyền PO 06/12).

    Người xem được hồ sơ nhưng không có quyền retry (requester, reviewer) nhận 403.
    """
    try:
        job = job_for(db, user, job_id, JOB_RETRY)
    except ApiError as exc:
        if exc.code == "forbidden":  # có quyền xem nhưng không có quyền retry: ghi nhận lần bị từ chối
            target = db.get(ProcessingJob, job_id)
            reject_with_audit(db, exc, client_id=target.client_id, entity_type="processing_job",
                              entity_id=target.id, action="job_retried", actor=user.name)
        # Do not expose IDs for resources outside visibility.
        cid = audit.correlation()
        audit.denied("job_retry_requested", cid, exc.code)
        exc.correlation_id = cid
        raise
    client_id, original_id, document_id = job.client_id, job.id, job.document_id
    try:
        retried, created = jobs.retry_dead_letter(db, job)
        audit_cid = None
        if created:
            audit_cid = add_audit(
                db, client_id=retried.client_id, entity_type="processing_job", entity_id=retried.id,
                action="job_retried", actor=user.name, correlation_id=retried.correlation_id,
                data={"retry_of_job_id": original_id},
            )
            audit_entity_id = retried.id
        else:
            audit.record(db, client_id=client_id, actor=user.name, cid=retried.correlation_id,
                         action="job_retry_requested", entity_type="processing_job", entity_id=original_id,
                         outcome="duplicate", job_id=retried.id)
        db.commit()
        if audit_cid:
            log_audit(action="job_retried", outcome="success", entity_type="processing_job",
                      entity_id=audit_entity_id, correlation_id=audit_cid)
    except IntegrityError:
        db.rollback()
        existing = jobs.active_job(db, job.document_id, job.job_type)
        if existing is None:
            raise
        retried, created = existing, False
        audit.record(db, client_id=client_id, actor=user.name, cid=retried.correlation_id,
                     action="job_retry_requested", entity_type="processing_job", entity_id=original_id,
                     outcome="duplicate", job_id=retried.id)
        db.commit()
    except jobs.IllegalJobTransition as exc:
        api_exc = ApiError("job_not_retryable", document_id=document_id)
        api_exc.__cause__ = exc
        reject_with_audit(db, api_exc, client_id=client_id, entity_type="processing_job",
                          entity_id=original_id, action="job_retried", actor=user.name)
    except jobs.NotProcessable:
        cid = audit.correlation()
        audit.record(db, client_id=client_id, actor=user.name, cid=cid,
                     action="job_retry_requested", entity_type="processing_job", entity_id=original_id,
                     outcome="failure", error_code="quarantined")
        db.commit()
        exc = ApiError("quarantined", document_id=document_id)
        exc.correlation_id = cid
        raise exc from None

    out = _job_out(retried)
    headers = {"X-Correlation-ID": out.correlation_id} if out.correlation_id else None
    return JSONResponse(status_code=201 if created else 200, content=out.model_dump(), headers=headers)


@app.get("/documents/{document_id}/jobs", response_model=JobList, responses=_errors(401, 404))
def list_document_jobs(document_id: str, response: Response, job_type: str = "extract", db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    """Lịch sử các lần thử của một tài liệu, cũ trước mới sau; latest là lần thử mới nhất."""
    cid = audit.correlation()
    doc = _access_document(db, user, document_id, cid, "job_history_accessed")
    _document_access_event(db, doc, user, cid, "job_history_accessed")
    response.headers["X-Correlation-ID"] = cid
    rows = db.scalars(select(ProcessingJob).where(
        ProcessingJob.document_id == doc.id, ProcessingJob.job_type == job_type)
        .order_by(ProcessingJob.attempt_no)).all()
    items = [_job_out(job) for job in rows]
    return JobList(document_id=doc.id, latest=items[-1] if items else None, items=items)
