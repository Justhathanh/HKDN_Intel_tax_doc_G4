import argparse
import getpass

from sqlalchemy import select

from app.db import SessionLocal
from app.models import UserCredential, UserEngagementRole, UserSystemRole
from app.passwords import hash_password


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("username")
    args = parser.parse_args()

    username = args.username.strip()
    if not username:
        raise SystemExit("Username không hợp lệ.")

    password = getpass.getpass("Nhập mật khẩu mới: ")
    confirm = getpass.getpass("Xác nhận mật khẩu: ")

    if password != confirm:
        raise SystemExit("Hai mật khẩu không khớp.")

    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        raise SystemExit(str(exc))

    with SessionLocal() as db:
        has_system_role = db.scalar(
            select(UserSystemRole.id).where(
                UserSystemRole.user_id == username,
                UserSystemRole.revoked_at.is_(None),
            ).limit(1)
        )

        has_engagement_role = db.scalar(
            select(UserEngagementRole.id).where(
                UserEngagementRole.user_id == username,
                UserEngagementRole.revoked_at.is_(None),
            ).limit(1)
        )

        if not (has_system_role or has_engagement_role):
            raise SystemExit(
                "Tài khoản chưa có role đang hiệu lực. "
                "Hãy cấp quyền trước khi tạo thông tin đăng nhập."
            )

        credential = db.get(UserCredential, username)

        if credential is None:
            credential = UserCredential(
                user_id=username,
                password_hash=password_hash,
            )
            db.add(credential)
        else:
            credential.password_hash = password_hash
            credential.is_active = True
            credential.failed_attempts = 0
            credential.locked_until = None

        db.commit()

    print(f"Đã cập nhật thông tin đăng nhập cho: {username}")


if __name__ == "__main__":
    main()