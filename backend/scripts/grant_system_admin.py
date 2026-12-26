"""Cấp hoặc thu hồi role administrator cấp hệ thống (G4T-94).

Không có API cho việc này để không ai tự nâng quyền qua HTTP; người vận hành chạy trực tiếp trên server:

    python -m scripts.grant_system_admin <user_id> --granted-by <người_thực_hiện>
    python -m scripts.grant_system_admin <user_id> --revoke --granted-by <người_thực_hiện>
"""
import argparse
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import UserSystemRole
from app.system_audit import commit_system_audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("user_id")
    parser.add_argument("--granted-by", required=True)
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as db:
        active = db.scalar(select(UserSystemRole).where(
            UserSystemRole.user_id == args.user_id, UserSystemRole.role == "administrator",
            UserSystemRole.revoked_at.is_(None)))
        if args.revoke:
            if active is None:
                print("Người dùng không có role administrator đang hiệu lực.")
                return
            active.revoked_at = datetime.now(timezone.utc)
            print(f"Đã thu hồi administrator của {args.user_id}.")
        elif active is not None:
            print(f"{args.user_id} đã là administrator.")
            return
        else:
            db.add(UserSystemRole(user_id=args.user_id, role="administrator", granted_by=args.granted_by))
            print(f"Đã cấp administrator cho {args.user_id}.")
        commit_system_audit(db, actor=args.granted_by, target=args.user_id,
                            action="system_role_revoked" if args.revoke else "system_role_granted",
                            role="administrator")


if __name__ == "__main__":
    main()
