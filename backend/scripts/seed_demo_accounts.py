"""Tạo bộ tài khoản demo theo phân công của Thành (09/12) cho môi trường dev/demo (G4T-94).

| Tên đăng nhập     | Role (backend)                                    | Phạm vi                                  |
|-------------------|---------------------------------------------------|------------------------------------------|
| demo.requester1   | requester – người gửi chứng từ                    | chỉ công ty 1                            |
| demo.requester2   | requester                                         | chỉ công ty 2                            |
| demo.requester3   | requester                                         | chỉ công ty 3                            |
| demo.reviewer     | reviewer – kiểm tra và xác nhận dữ liệu           | cả 3 công ty                             |
| demo.manager      | engagement_manager – quản lý engagement, ngoại lệ | cả 3 công ty                             |
| demo.admin        | administrator – quản trị hệ thống                 | xem tổng quát mọi công ty, cấp quyền,    |
|                   |                                                   | thêm requester cho công ty mới           |

Mỗi requester chỉ thấy hồ sơ của công ty mình (và chỉ hồ sơ do chính mình gửi). Ba công ty là bên mua trong dataset
tổng hợp G4T-42 (tên và MST giả lập), nên mỗi requester upload được hóa đơn của chính công ty mình để demo.

Chạy trong container api (Keycloak và database đã chạy):

    docker compose exec api python -m scripts.seed_demo_accounts

Script hỏi mật khẩu quản trị Keycloak và một mật khẩu chung cho các tài khoản demo; không lưu mật khẩu ở đâu cả.
Chạy lại nhiều lần được: phần nào đã có thì bỏ qua. Tài khoản mới bắt buộc cài MFA (TOTP) ở lần đăng nhập đầu;
`--skip-mfa` chỉ dùng để test giao diện cục bộ.
"""
import argparse
import getpass
import os
import sys

from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import TaxEntity
from app.models import Client, Engagement, UserEngagementRole, UserSystemRole
from scripts.keycloak_create_user import UserExists, _admin_token, create_user

ENGAGEMENT = "DEMO-2026"
# Bên mua trong dataset G4T-42 (tests/fixtures/ground_truth.json): hóa đơn 01, 02, 05.
COMPANIES = [
    ("CÔNG TY TNHH PHẦN MỀM MẪU THỬ THĂNG LONG", "0108877665"),
    ("CÔNG TY CỔ PHẦN XÂY DỰNG MẪU THỬ KHANG ĐIỀN", "0317665544"),
    ("CÔNG TY CỔ PHẦN LOGISTICS MẪU THỬ HẢI PHÒNG", "0201889900"),
]
ACCOUNTS = [  # (tên đăng nhập, tên hiển thị, role, chỉ số công ty hoặc None = cả 3)
    ("demo.requester1", "Requester Cong ty 1", "requester", 0),
    ("demo.requester2", "Requester Cong ty 2", "requester", 1),
    ("demo.requester3", "Requester Cong ty 3", "requester", 2),
    ("demo.reviewer", "Reviewer", "reviewer", None),
    ("demo.manager", "Engagement Manager", "engagement_manager", None),
    ("demo.admin", "Administrator", "administrator", None),
]
GRANTED_BY = "seed_demo_accounts"


def _client(db, name: str, tax_id: str) -> Client:
    client = db.scalar(select(Client).where(Client.tax_id == tax_id, Client.name == name))
    if client is None:
        client = Client(name=name, tax_id=tax_id)
        db.add(client)
        db.flush()
        db.add(TaxEntity(client_id=client.id, tax_id=tax_id, legal_name=name))
    if db.get(Engagement, (client.id, ENGAGEMENT)) is None:
        db.add(Engagement(client_id=client.id, code=ENGAGEMENT))
        db.flush()
    return client


def _grant(db, user_id: str, client_id: str, role: str) -> None:
    exists = db.scalar(select(UserEngagementRole.id).where(
        UserEngagementRole.user_id == user_id, UserEngagementRole.client_id == client_id,
        UserEngagementRole.engagement_id == ENGAGEMENT, UserEngagementRole.role == role,
        UserEngagementRole.revoked_at.is_(None)))
    if exists is None:
        db.add(UserEngagementRole(user_id=user_id, client_id=client_id, engagement_id=ENGAGEMENT, role=role,
                                  granted_by=GRANTED_BY))


def seed_database() -> list[tuple[str, str]]:
    """Tạo 3 công ty, engagement DEMO-2026 và gán role. Trả (tên đăng nhập, mô tả phạm vi)."""
    summary = []
    with SessionLocal() as db:
        clients = [_client(db, name, tax_id) for name, tax_id in COMPANIES]
        for username, _, role, idx in ACCOUNTS:
            if role == "administrator":
                if db.scalar(select(UserSystemRole.id).where(UserSystemRole.user_id == username,
                                                             UserSystemRole.revoked_at.is_(None))) is None:
                    db.add(UserSystemRole(user_id=username, role="administrator", granted_by=GRANTED_BY))
                summary.append((username, "administrator (toàn hệ thống)"))
                continue
            targets = clients if idx is None else [clients[idx]]
            for client in targets:
                _grant(db, username, client.id, role)
            scope = "cả 3 công ty" if idx is None else COMPANIES[idx][0]
            summary.append((username, f"{role} – {scope}"))
        db.commit()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Tạo bộ tài khoản demo THTAX (dev/demo).")
    parser.add_argument("--keycloak-url", default=os.getenv("KEYCLOAK_URL", "http://keycloak:8080"))
    parser.add_argument("--realm", default="thtax")
    parser.add_argument("--admin-user", default=os.getenv("KEYCLOAK_ADMIN", "admin"))
    parser.add_argument("--password-stdin", action="store_true",
                        help="đọc mật khẩu chung của tài khoản demo từ stdin (dòng đầu)")
    parser.add_argument("--skip-mfa", action="store_true", help="KHÔNG bắt cài MFA. Chỉ dùng test giao diện cục bộ")
    parser.add_argument("--db-only", action="store_true", help="chỉ tạo công ty và role trong database")
    args = parser.parse_args()

    if not args.db_only:
        base = args.keycloak_url.rstrip("/")
        admin_password = os.getenv("KEYCLOAK_ADMIN_PASSWORD") or getpass.getpass("Mật khẩu quản trị Keycloak: ")
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("Mật khẩu chung cho các tài khoản demo: ")
            if getpass.getpass("Nhập lại: ") != password:
                sys.exit("Hai lần nhập mật khẩu không khớp.")
        token = _admin_token(base, args.admin_user, admin_password)
        for username, display, _, _ in ACCOUNTS:
            try:
                create_user(base, token, args.realm, username, password, first_name=display,
                            last_name="DEMO", skip_mfa=args.skip_mfa)
                print(f"Keycloak: đã tạo {username}")
            except UserExists:
                print(f"Keycloak: {username} đã có, giữ nguyên mật khẩu cũ")

    print("\nRole trong backend:")
    for username, scope in seed_database():
        print(f"  {username:<17} {scope}")
    if not args.skip_mfa and not args.db_only:
        print("\nLần đăng nhập đầu, mỗi tài khoản phải quét mã QR bằng app OTP (Google/Microsoft Authenticator).")


if __name__ == "__main__":
    main()
