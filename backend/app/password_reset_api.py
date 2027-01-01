import hashlib
import hmac
import logging
import os
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import local_signing_configured
from .authz import USER_MANAGE, require_system
from .db import get_db
from .email_service import email_sender_configured, send_email
from .errors import ApiError
from .models import (
    PasswordResetRequest,
    SystemNotification,
    UserAccount,
    UserCredential,
    UserEngagementRole,
    UserSystemRole,
)
from .passwords import hash_password
from .system_audit import commit_system_audit

logger = logging.getLogger(__name__)
ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\Z")
RESET_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,64}\Z")
EMAIL_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+\Z")
REQUEST_COOLDOWN = timedelta(minutes=5)
REQUEST_IP_WINDOW = timedelta(minutes=15)
REQUEST_IP_LIMIT = 10
RESET_TOKEN_TTL = timedelta(minutes=20)
RESET_TOKEN_ATTEMPTS = 5
GENERIC_REQUEST_MESSAGE = (
    "Nếu tài khoản phù hợp, mã đặt lại mật khẩu sẽ được gửi đến email đã đăng ký."
)


class ResetRequestRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError:
                return JSONResponse(
                    status_code=422,
                    content={
                        "error_code": "invalid_reset_request",
                        "message": "Thông tin đặt lại mật khẩu không hợp lệ.",
                    },
                )

        return handler


router = APIRouter(prefix="/auth", tags=["auth"], route_class=ResetRequestRoute)


class ResetRequestIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)


class ResetConfirmIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    token: str = Field(min_length=32, max_length=64)
    new_password: SecretStr


class ResetMessage(BaseModel):
    message: str


class ResetCompleteMessage(BaseModel):
    message: str
    email_notification_sent: bool


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _reset_secret() -> bytes:
    if not local_signing_configured() or os.getenv("AUTH_JWKS_URL"):
        raise ApiError("email_service_unavailable")
    return os.environ["AUTH_JWT_SECRET"].encode()


def _request_ip_hash(request: Request) -> str:
    address = request.client.host if request.client else "unknown"
    return hmac.new(_reset_secret(), address.encode(), hashlib.sha256).hexdigest()


def _token_digest(reset_id: str, token: str) -> str:
    return hmac.new(_reset_secret(), f"{reset_id}:{token}".encode(), hashlib.sha256).hexdigest()


def _send_reset_code(reset: PasswordResetRequest, token: str) -> None:
    body = (
        f"Mã đặt lại mật khẩu cho tài khoản {reset.user_id}:\n\n"
        f"{token}\n\n"
        "Nhập mã này trong trang đăng nhập THTAX để tự tạo mật khẩu mới. "
        "Mã chỉ dùng một lần và hết hạn sau 20 phút. Nếu bạn không yêu cầu, "
        "hãy bỏ qua email này."
    )
    send_email(reset.email, "THTAX - Mã đặt lại mật khẩu", body)


def _send_reset_complete(reset: PasswordResetRequest) -> None:
    body = (
        f"Mật khẩu của tài khoản {reset.user_id} vừa được đặt lại thành công.\n\n"
        "Nếu bạn không thực hiện thao tác này, hãy liên hệ quản trị viên ngay."
    )
    send_email(reset.email, "THTAX - Đã đặt lại mật khẩu", body)


def _is_employee(db: Session, user_id: str) -> bool:
    has_engagement_role = db.scalar(
        select(UserEngagementRole.id).where(
            UserEngagementRole.user_id == user_id,
            UserEngagementRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None
    is_admin = db.scalar(
        select(UserSystemRole.id).where(
            UserSystemRole.user_id == user_id,
            UserSystemRole.role == "administrator",
            UserSystemRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None
    return has_engagement_role and not is_admin


def _eligible_account(db: Session, username: str):
    account = db.scalar(
        select(UserAccount).where(UserAccount.user_id == username).with_for_update()
    )
    credential = db.get(UserCredential, username, with_for_update=True)
    if (
        account is None
        or credential is None
        or not account.is_active
        or not credential.is_active
        or not account.email
        or not EMAIL_ADDRESS.fullmatch(account.email)
        or not _is_employee(db, username)
    ):
        return None, None
    return account, credential


def _require_email() -> None:
    if not email_sender_configured():
        raise ApiError("email_service_unavailable")
    _reset_secret()


@router.post("/password-reset/requests", status_code=202, response_model=ResetMessage)
def request_password_reset(
    body: ResetRequestIn,
    request: Request,
    db: Session = Depends(get_db),
) -> ResetMessage:
    _require_email()
    now = datetime.now(timezone.utc)
    ip_hash = _request_ip_hash(request)
    recent_ip_requests = db.scalar(
        select(func.count()).select_from(PasswordResetRequest).where(
            PasswordResetRequest.request_ip_hash == ip_hash,
            PasswordResetRequest.requested_at >= now - REQUEST_IP_WINDOW,
        )
    ) or 0
    if recent_ip_requests >= REQUEST_IP_LIMIT:
        return ResetMessage(message=GENERIC_REQUEST_MESSAGE)

    username = body.username.strip()
    if not ACCOUNT_ID.fullmatch(username):
        return ResetMessage(message=GENERIC_REQUEST_MESSAGE)

    account, _ = _eligible_account(db, username)
    if account is None:
        return ResetMessage(message=GENERIC_REQUEST_MESSAGE)

    previous = db.scalar(
        select(PasswordResetRequest)
        .where(PasswordResetRequest.user_id == username)
        .order_by(PasswordResetRequest.requested_at.desc())
        .limit(1)
    )
    if previous and now - _utc(previous.requested_at) < REQUEST_COOLDOWN:
        return ResetMessage(message=GENERIC_REQUEST_MESSAGE)

    active_requests = db.scalars(
        select(PasswordResetRequest)
        .where(
            PasswordResetRequest.user_id == username,
            PasswordResetRequest.status.in_(("pending", "approved")),
        )
        .with_for_update()
    ).all()
    for item in active_requests:
        item.status = "expired"
        item.token_hash = None
        item.token_expires_at = None

    reset = PasswordResetRequest(
        user_id=username,
        email=account.email.lower(),
        status="pending",
        request_ip_hash=ip_hash,
    )
    db.add(reset)
    db.flush()
    token = secrets.token_urlsafe(32)
    reset.token_hash = _token_digest(reset.id, token)
    reset.token_expires_at = now + RESET_TOKEN_TTL
    reset.token_attempts = 0
    reset.status = "pending"
    db.commit()
    db.refresh(reset)

    try:
        _send_reset_code(reset, token)
    except (OSError, RuntimeError, smtplib.SMTPException):
        logger.exception("password_reset_code_delivery_failed")
        reset.status = "notification_failed"
        reset.token_hash = None
        reset.token_expires_at = None
        db.commit()

    return ResetMessage(message=GENERIC_REQUEST_MESSAGE)


@router.post(
    "/password-reset/confirm",
    response_model=ResetCompleteMessage,
)
def confirm_password_reset(
    body: ResetConfirmIn,
    response: Response,
    db: Session = Depends(get_db),
) -> ResetCompleteMessage:
    _require_email()
    username = body.username.strip()
    token = body.token.strip()
    password = body.new_password.get_secret_value()
    if not ACCOUNT_ID.fullmatch(username) or not RESET_TOKEN.fullmatch(token):
        raise ApiError("invalid_reset_token")
    if not 12 <= len(password) <= 128:
        raise ApiError("invalid_reset_password")

    reset = db.scalar(
        select(PasswordResetRequest)
        .where(
            PasswordResetRequest.user_id == username,
            PasswordResetRequest.status == "pending",
            PasswordResetRequest.token_hash.is_not(None),
        )
        .order_by(PasswordResetRequest.requested_at.desc())
        .with_for_update()
    )
    now = datetime.now(timezone.utc)
    if (
        reset is None
        or reset.token_expires_at is None
        or _utc(reset.token_expires_at) <= now
        or reset.token_attempts >= RESET_TOKEN_ATTEMPTS
    ):
        if reset is not None:
            reset.status = "expired"
            reset.token_hash = None
            db.commit()
        raise ApiError("invalid_reset_token")

    if not hmac.compare_digest(reset.token_hash, _token_digest(reset.id, token)):
        reset.token_attempts += 1
        if reset.token_attempts >= RESET_TOKEN_ATTEMPTS:
            reset.status = "expired"
            reset.token_hash = None
        db.commit()
        raise ApiError("invalid_reset_token")

    account, credential = _eligible_account(db, username)
    if (
        account is None
        or credential is None
        or account.email.lower() != reset.email.lower()
    ):
        reset.status = "expired"
        reset.token_hash = None
        db.commit()
        raise ApiError("invalid_reset_token")

    credential.password_hash = hash_password(password)
    credential.must_change_password = False
    credential.failed_attempts = 0
    credential.locked_until = None
    credential.password_changed_at = now
    account.token_version += 1
    reset.status = "completed"
    reset.token_used_at = now
    reset.token_hash = None

    admin_ids = db.scalars(
        select(UserAccount.user_id)
        .join(UserSystemRole, UserSystemRole.user_id == UserAccount.user_id)
        .where(
            UserSystemRole.role == "administrator",
            UserSystemRole.revoked_at.is_(None),
            UserAccount.is_active.is_(True),
        )
        .distinct()
    ).all()
    for admin_id in admin_ids:
        db.add(SystemNotification(
            recipient_user_id=admin_id,
            notification_type="password_reset_completed",
            title="Đặt lại mật khẩu thành công",
            message=f"Tài khoản {username} đã tự đặt lại mật khẩu.",
        ))

    correlation_id = commit_system_audit(
        db,
        actor=username,
        target=username,
        action="password_reset_completed",
        request_id=reset.id,
    )
    response.headers["X-Correlation-ID"] = correlation_id

    try:
        _send_reset_complete(reset)
        email_sent = True
    except (OSError, RuntimeError, smtplib.SMTPException):
        logger.exception("password_reset_completion_email_failed")
        email_sent = False

    message = (
        "Đặt lại mật khẩu thành công."
        if email_sent
        else "Đặt lại mật khẩu thành công nhưng chưa gửi được email xác nhận."
    )
    return ResetCompleteMessage(message=message, email_notification_sent=email_sent)
