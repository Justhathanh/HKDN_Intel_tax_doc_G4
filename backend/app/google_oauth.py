"""User-bound OAuth authorization code flow and encrypted refresh credentials."""
import base64
import hashlib
import json
import logging
import os
import secrets
from urllib.parse import urlencode, urlparse

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import User, current_user
from .authz import EXPORT_CREATE, engagement_permissions
from .db import get_db
from .errors import ApiError
from .models import GoogleSheetsConnection, UserAccount
from .system_audit import add_system_audit

router = APIRouter(prefix="/google-sheets", tags=["Google Sheets"])
logger = logging.getLogger(__name__)
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def _config():
    client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    redirect = os.getenv("GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:5173/exports")
    try:
        parsed = urlparse(redirect)
        if not client_id or not secret or parsed.path != "/exports" or parsed.query or parsed.fragment:
            return None
        if not parsed.hostname or (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"})):
            return None
        cipher = Fernet(os.getenv("GOOGLE_OAUTH_ENCRYPTION_KEY", "").encode())
    except (ValueError, TypeError):
        return None
    return client_id, secret, redirect, cipher


def configured():
    return _config() is not None


def _require_config():
    config = _config()
    if not config:
        raise ApiError("google_sheets_not_configured")
    return config


def _require_export(user):
    if not user.is_admin and not any(EXPORT_CREATE in engagement_permissions(user, *pair) for pair in user.engagement_roles):
        raise ApiError("forbidden")


def connection_subject(db, user):
    db.scalar(select(UserAccount).where(UserAccount.user_id == user.name).with_for_update())
    record = db.get(GoogleSheetsConnection, user.name)
    if not record:
        raise ApiError("google_oauth_not_linked")
    return record.google_sub


def credentials_for(db, user):
    client_id, secret, _, cipher = _require_config()
    record = db.get(GoogleSheetsConnection, user.name)
    if not record:
        raise ApiError("google_oauth_not_linked")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        payload = json.loads(cipher.decrypt(record.encrypted_refresh.encode()))
        if payload["user"] != user.name or payload["sub"] != record.google_sub:
            raise ValueError("grant mismatch")
        creds = Credentials(None, refresh_token=payload["refresh"], token_uri=TOKEN_URL,
                            client_id=client_id, client_secret=secret, scopes=[DRIVE_SCOPE])
        creds.refresh(Request())
    except Exception:
        raise ApiError("google_oauth_reconnect_required") from None
    return creds


@router.get("/connection")
def status(db: Session = Depends(get_db), user: User = Depends(current_user)):
    _require_export(user)
    record = db.get(GoogleSheetsConnection, user.name)
    mock = os.getenv("GOOGLE_SHEETS_MOCK", "").strip() == "1"
    legacy = bool(os.getenv("GOOGLE_SHEETS_CREDENTIALS_JSON") or os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE"))
    mode = "mock" if mock else "oauth" if configured() else "service_account" if legacy else "unconfigured"
    return {"mode": mode, "linked": bool(record), "email": record.email if record else None}


@router.post("/connect")
def connect(db: Session = Depends(get_db), user: User = Depends(current_user)):
    _require_export(user)
    client_id, _, redirect, cipher = _require_config()
    account = db.get(UserAccount, user.name)
    if account is None or not account.is_active:
        raise ApiError("forbidden")
    verifier, nonce = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
    state = cipher.encrypt(json.dumps({"purpose": "google_sheets_connect", "user": user.name,
        "version": account.token_version, "verifier": verifier, "nonce": nonce}).encode()).decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": "openid email " + DRIVE_SCOPE, "access_type": "offline", "prompt": "consent select_account",
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    return {"authorization_url": url, "state": state}


class ConnectCallback(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=4096)


def _exchange(code, verifier, client_id, secret, redirect):
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token
    response = httpx.post(TOKEN_URL, data={"code": code, "code_verifier": verifier,
        "client_id": client_id, "client_secret": secret, "redirect_uri": redirect,
        "grant_type": "authorization_code"}, timeout=20)
    if response.is_error:
        try:
            code = response.json().get("error")
        except ValueError:
            code = None
        allowed = {"invalid_grant", "invalid_client", "invalid_request", "unauthorized_client", "invalid_scope", "access_denied"}
        logger.warning("google_oauth token_exchange status=%s error=%s", response.status_code, code if code in allowed else "other")
        raise ApiError("google_oauth_failed")
    tokens = response.json()
    try:
        identity = id_token.verify_oauth2_token(tokens["id_token"], Request(), audience=client_id, clock_skew_in_seconds=10)
    except Exception as exc:
        logger.warning("google_oauth id_token_verify error_type=%s", type(exc).__name__)
        raise ApiError("google_oauth_failed") from None
    return tokens, identity


@router.post("/callback")
def callback(body: ConnectCallback, db: Session = Depends(get_db), user: User = Depends(current_user)):
    _require_export(user)
    client_id, secret, redirect, cipher = _require_config()
    account = db.scalar(select(UserAccount).where(UserAccount.user_id == user.name).with_for_update())
    try:
        state = json.loads(cipher.decrypt(body.state.encode(), ttl=600))
        if (not account or not account.is_active or state["purpose"] != "google_sheets_connect"
                or state["user"] != user.name or state["version"] != account.token_version):
            raise ValueError("state mismatch")
        verifier, nonce = state["verifier"], state["nonce"]
    except (InvalidToken, KeyError, ValueError, TypeError):
        raise ApiError("google_oauth_invalid_state") from None
    try:
        tokens, identity = _exchange(body.code, verifier, client_id, secret, redirect)
        subject, email = identity["sub"], identity["email"]
        reasons = []
        if identity.get("nonce") != nonce:
            reasons.append("nonce_mismatch")
        if identity.get("email_verified") is not True or not subject or not email:
            reasons.append("unverified_identity")
        if DRIVE_SCOPE not in tokens.get("scope", "").split():
            reasons.append("drive_scope_missing")
        if not tokens.get("refresh_token"):
            reasons.append("refresh_token_missing")
        if reasons:
            logger.warning("google_oauth grant_rejected reasons=%s", ",".join(reasons))
            if "drive_scope_missing" in reasons:
                raise ApiError("google_oauth_scope_missing")
            raise ApiError("google_oauth_failed")
    except ApiError:
        raise
    except Exception as exc:
        logger.warning("google_oauth callback_failed error_type=%s", type(exc).__name__)
        raise ApiError("google_oauth_failed") from None
    record = db.get(GoogleSheetsConnection, user.name)
    if record and record.google_sub != subject:
        raise ApiError("google_oauth_account_mismatch")
    if db.scalar(select(GoogleSheetsConnection.user_id).where(
            GoogleSheetsConnection.google_sub == subject, GoogleSheetsConnection.user_id != user.name)):
        raise ApiError("google_oauth_account_mismatch")
    encrypted = cipher.encrypt(json.dumps({"user": user.name, "sub": subject, "refresh": tokens["refresh_token"]}).encode()).decode()
    if record:
        record.email, record.encrypted_refresh = email, encrypted
    else:
        db.add(GoogleSheetsConnection(user_id=user.name, google_sub=subject, email=email, encrypted_refresh=encrypted))
    add_system_audit(db, actor=user.name, target=user.name, action="google_sheets_linked")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError("google_oauth_account_mismatch") from None
    return {"mode": "oauth", "linked": True, "email": email}


@router.delete("/connection", status_code=204)
def disconnect(db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.scalar(select(UserAccount).where(UserAccount.user_id == user.name).with_for_update())
    record = db.get(GoogleSheetsConnection, user.name)
    if record:
        db.delete(record)
        add_system_audit(db, actor=user.name, target=user.name, action="google_sheets_unlinked")
        db.commit()
    return Response(status_code=204)
