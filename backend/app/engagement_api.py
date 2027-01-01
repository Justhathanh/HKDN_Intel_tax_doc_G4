"""Vòng đời engagement do Engagement Manager quản lý (G4T-106).

Phạm vi:
- EM "được phân công cho khách hàng" = có role engagement_manager ở ít nhất một engagement của khách hàng đó.
  EM tạo engagement mới cho khách hàng này và tự được giao role engagement_manager ở engagement vừa tạo.
- EM chỉ sửa / đóng engagement mà chính mình là engagement_manager. Administrator (quyền hệ thống
  `engagement.manage`) làm được ở mọi engagement nhưng vẫn KHÔNG xem nội dung chứng từ.
- Engagement đã đóng không nhận batch hay chứng từ mới (kiểm ở `POST /batches` và upload); hồ sơ đang có
  vẫn review / duyệt / export bình thường. Không mở lại qua API.
- Không thấy engagement (khác khách hàng, đoán ID) → 404 giống hệt không tồn tại; thấy nhưng thiếu quyền → 403.
- Không thay đổi quyền duyệt / trả chứng từ của EM (G4T-33).
"""
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import (
    ENGAGEMENT_LIFECYCLE,
    ENGAGEMENT_MANAGE,
    engagement_permissions,
    system_permissions,
)
from .db import get_db
from .errors import ApiError
from .models import Client, Engagement, UserEngagementRole
from .system_audit import notify_active_admins

router = APIRouter(tags=["engagements"])

ACTIVE, CLOSED = "active", "closed"


class EngagementCreateIn(BaseModel):
    code: str = Field(min_length=1, max_length=64, description="Mã engagement, duy nhất trong khách hàng")
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    fiscal_year: int | None = Field(default=None, ge=2000, le=2100)


class EngagementUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    fiscal_year: int | None = Field(default=None, ge=2000, le=2100)


class EngagementCloseIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


class EngagementDetailOut(BaseModel):
    client_id: str
    engagement_id: str
    name: str | None
    description: str | None
    fiscal_year: int | None
    status: str
    created_by: str | None
    created_at: str | None
    updated_by: str | None
    updated_at: str | None
    closed_by: str | None
    closed_at: str | None
    close_reason: str | None
    my_roles: list[str]
    can_manage: bool


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def entity_id(client_id: str, code: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"engagement/{client_id}/{code}"))


def _is_admin(user: User) -> bool:
    return ENGAGEMENT_MANAGE in system_permissions(user)


def _can_manage(user: User, client_id: str, code: str) -> bool:
    return _is_admin(user) or ENGAGEMENT_LIFECYCLE in engagement_permissions(user, client_id, code)


def detail_out(user: User, e: Engagement) -> EngagementDetailOut:
    return EngagementDetailOut(
        client_id=e.client_id, engagement_id=e.code, name=e.name, description=e.description,
        fiscal_year=e.fiscal_year, status=e.status, created_by=e.created_by, created_at=_iso(e.created_at),
        updated_by=e.updated_by, updated_at=_iso(e.updated_at), closed_by=e.closed_by,
        closed_at=_iso(e.closed_at), close_reason=e.close_reason,
        my_roles=sorted(user.engagement_roles.get((e.client_id, e.code), ())),
        can_manage=_can_manage(user, e.client_id, e.code))


def require_open(db: Session, client_id: str, code: str) -> Engagement:
    """Dùng ở tạo batch / upload: engagement đã đóng thì không nhận dữ liệu mới."""
    engagement = db.get(Engagement, (client_id, code))
    if engagement is None:
        raise ApiError("not_found")
    if engagement.status == CLOSED:
        raise ApiError("engagement_closed")
    return engagement


def _client_roles(user: User, client_id: str) -> set[str]:
    perms: set[str] = set()
    for (cid, code) in user.engagement_roles:
        if cid == client_id:
            perms |= engagement_permissions(user, cid, code)
    return perms


def _engagement_for(db: Session, user: User, client_id: str, code: str, action: str,
                    manage: bool) -> Engagement:
    """Engagement người dùng thấy được; `manage=True` đòi thêm quyền sửa / đóng."""
    engagement = db.get(Engagement, (client_id, code))
    visible = _is_admin(user) or bool(engagement_permissions(user, client_id, code))
    if engagement is None or not visible:
        raise ApiError("not_found")
    if manage and not _can_manage(user, client_id, code):
        reject_with_audit(db, ApiError("forbidden"), client_id=client_id, entity_type="engagement",
                          entity_id=entity_id(client_id, code), action=action, actor=user.name,
                          data={"engagement_id": code})
    return engagement


@router.get("/clients/{client_id}/engagements", response_model=list[EngagementDetailOut])
def list_engagements(client_id: str, status: str | None = None, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """Administrator thấy mọi engagement của khách hàng; người khác chỉ thấy engagement mình có role."""
    if db.get(Client, client_id) is None or (not _is_admin(user) and not _client_roles(user, client_id)):
        raise ApiError("not_found")
    stmt = select(Engagement).where(Engagement.client_id == client_id).order_by(Engagement.code)
    if status in (ACTIVE, CLOSED):
        stmt = stmt.where(Engagement.status == status)
    rows = db.scalars(stmt).all()
    return [detail_out(user, e) for e in rows
            if _is_admin(user) or engagement_permissions(user, e.client_id, e.code)]


@router.post("/clients/{client_id}/engagements", status_code=201, response_model=EngagementDetailOut)
def create_engagement(client_id: str, body: EngagementCreateIn, response: Response,
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    code = body.code.strip()
    if not code:
        raise ApiError("invalid_engagement_code")
    audit = dict(client_id=client_id, entity_type="engagement", entity_id=entity_id(client_id, code),
                 action="engagement_created", actor=user.name, data={"engagement_id": code})
    admin = _is_admin(user)
    client_perms = _client_roles(user, client_id)
    if db.get(Client, client_id) is None or (not admin and not client_perms):
        raise ApiError("not_found")
    if not admin and ENGAGEMENT_LIFECYCLE not in client_perms:
        reject_with_audit(db, ApiError("forbidden"), **audit)
    if db.get(Engagement, (client_id, code)) is not None:
        reject_with_audit(db, ApiError("engagement_exists"), **audit)
    engagement = Engagement(client_id=client_id, code=code, name=_clean(body.name),
                            description=_clean(body.description), fiscal_year=body.fiscal_year,
                            status=ACTIVE, created_by=user.name, created_at=_now())
    db.add(engagement)
    db.flush()
    correlation_id = add_audit(db, **{**audit, "data": {**audit["data"], "by_role": "administrator" if admin
                                                         else "engagement_manager"}})
    if not admin:
        # EM tạo engagement thì quản lý luôn engagement đó; không cấp role nào khác.
        grant = UserEngagementRole(user_id=user.name, client_id=client_id, engagement_id=code,
                                   role="engagement_manager", granted_by=user.name)
        db.add(grant)
        db.flush()
        add_audit(db, client_id=client_id, entity_type="user_engagement_role", entity_id=str(grant.id),
                  action="role_granted", actor=user.name, correlation_id=correlation_id,
                  data={"user_id": user.name, "engagement_id": code, "role": "engagement_manager",
                        "active": True, "reason": "engagement_creator"})
        user.engagement_roles.setdefault((client_id, code), set()).add("engagement_manager")
    client = db.get(Client, client_id)
    notify_active_admins(
        db,
        notification_type="engagement_created",
        title="Đã tạo hồ sơ dịch vụ",
        message=f"Đã tạo Engagement {code} cho khách hàng {client.name}.",
    )
    db.commit()
    log_audit(action="engagement_created", outcome="success", entity_type="engagement",
              entity_id=audit["entity_id"], correlation_id=correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    db.refresh(engagement)
    return detail_out(user, engagement)


@router.get("/clients/{client_id}/engagements/{engagement_id}", response_model=EngagementDetailOut)
def get_engagement(client_id: str, engagement_id: str, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    return detail_out(user, _engagement_for(db, user, client_id, engagement_id, "engagement_viewed",
                                            manage=False))


@router.patch("/clients/{client_id}/engagements/{engagement_id}", response_model=EngagementDetailOut)
def update_engagement(client_id: str, engagement_id: str, body: EngagementUpdateIn, response: Response,
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Chỉ đổi các trường gửi lên; mã engagement và khách hàng không đổi được."""
    action = "engagement_updated"
    engagement = _engagement_for(db, user, client_id, engagement_id, action, manage=True)
    audit = dict(client_id=client_id, entity_type="engagement", entity_id=entity_id(client_id, engagement_id),
                 action=action, actor=user.name)
    if engagement.status == CLOSED:
        reject_with_audit(db, ApiError("engagement_closed"), **audit, data={"engagement_id": engagement_id})
    changes = body.model_dump(exclude_unset=True)
    before, after = {}, {}
    for key, value in changes.items():
        value = _clean(value) if isinstance(value, str) or value is None else value
        if getattr(engagement, key) != value:
            before[key], after[key] = getattr(engagement, key), value
            setattr(engagement, key, value)
    if not after:
        return detail_out(user, engagement)
    engagement.updated_by, engagement.updated_at = user.name, _now()
    # Chỉ ghi tên trường đã đổi, không ghi nội dung (mô tả có thể chứa thông tin khách hàng).
    correlation_id = add_audit(db, **audit, data={"engagement_id": engagement_id, "fields": sorted(after)})
    notify_active_admins(
        db,
        notification_type="engagement_updated",
        title="Đã cập nhật hồ sơ dịch vụ",
        message=f"Đã cập nhật Engagement {engagement_id}.",
    )
    db.commit()
    log_audit(action=action, outcome="success", entity_type="engagement", entity_id=audit["entity_id"],
              correlation_id=correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    db.refresh(engagement)
    return detail_out(user, engagement)


@router.post("/clients/{client_id}/engagements/{engagement_id}/close", response_model=EngagementDetailOut)
def close_engagement(client_id: str, engagement_id: str, body: EngagementCloseIn, response: Response,
                     db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = "engagement_closed"
    engagement = _engagement_for(db, user, client_id, engagement_id, action, manage=True)
    audit = dict(client_id=client_id, entity_type="engagement", entity_id=entity_id(client_id, engagement_id),
                 action=action, actor=user.name)
    if engagement.status == CLOSED:
        reject_with_audit(db, ApiError("engagement_closed"), **audit, data={"engagement_id": engagement_id})
    now = _now()
    engagement.status = CLOSED
    engagement.closed_by, engagement.closed_at = user.name, now
    engagement.close_reason = body.reason.strip()
    engagement.updated_by, engagement.updated_at = user.name, now
    correlation_id = add_audit(db, **audit, data={"engagement_id": engagement_id, "from": ACTIVE, "to": CLOSED})
    notify_active_admins(
        db,
        notification_type="engagement_closed",
        title="Đã đóng hồ sơ dịch vụ",
        message=f"Đã đóng Engagement {engagement_id}.",
    )
    db.commit()
    log_audit(action=action, outcome="success", entity_type="engagement", entity_id=audit["entity_id"],
              correlation_id=correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    db.refresh(engagement)
    return detail_out(user, engagement)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None
