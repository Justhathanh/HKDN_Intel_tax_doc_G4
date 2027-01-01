from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)

_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

# Hash giả để giảm chênh lệch thời gian khi username không tồn tại.
_DUMMY_HASH = _hasher.hash("thtax-dummy-password-never-use")


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Mật khẩu phải có ít nhất 12 ký tự.")
    if len(password) > 128:
        raise ValueError("Mật khẩu không được vượt quá 128 ký tự.")
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy_password(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


def active_lock_until(value: datetime | None) -> datetime | None:
    """Return an unexpired local password throttle deadline in UTC (SQLite may omit tzinfo)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    return value if value > datetime.now(timezone.utc) else None
