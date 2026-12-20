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

Chạy trong container api (database đã chạy):

    docker compose exec api python -m scripts.seed_demo_accounts

Hai chế độ, tự chọn theo cấu hình backend (đổi được bằng --mode):
- password (mặc định của docker-compose, AUTH_JWKS_URL rỗng): lưu mật khẩu đã băm argon2 vào bảng user_credentials,
  đăng nhập bằng POST /auth/login.
- keycloak (AUTH_JWKS_URL có giá trị): tạo tài khoản trên Keycloak, bắt cài MFA (TOTP) ở lần đăng nhập đầu;
  `--skip-mfa` chỉ dùng để test giao diện cục bộ.

Script đồng bộ Client/TaxEntity theo tên pháp lý và MST chuẩn của Dataset Generator, cập nhật Client demo cũ theo legacy MST,
giữ nguyên ID/lịch sử; requester demo được thu hồi grant công ty cũ theo revoked_at trước khi cấp đúng công ty.
"""
import argparse
import getpass
from datetime import datetime, timezone
import os
import sys

from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import TaxEntity
from app.models import Client, Engagement, UserCredential, UserEngagementRole, UserSystemRole
from app.passwords import hash_password
from scripts.keycloak_create_user import UserExists, _admin_token, create_user

ENGAGEMENT = "DEMO-2026"
# Tên pháp lý và MST chuẩn đồng bộ với DEFAULT_COMPANIES của Dataset Generator.
# legacy_tax_id chỉ dùng để nhận diện và cập nhật đúng Client demo cũ, giữ nguyên ID và lịch sử.
COMPANIES = [
    {
        "legal_name": "CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP)",
        "tax_id": "9901111222",
        "address": "Địa chỉ giả lập, TP. Hồ Chí Minh",
        "legacy_tax_id": "0108877665",
    },
    {
        "legal_name": "CÔNG TY CỔ PHẦN DỊCH VỤ MẪU B (DỮ LIỆU GIẢ LẬP)",
        "tax_id": "9902222333",
        "address": "Địa chỉ giả lập, TP. Hà Nội",
        "legacy_tax_id": "0317665544",
    },
    {
        "legal_name": "CÔNG TY TNHH SẢN XUẤT MẪU C (DỮ LIỆU GIẢ LẬP)",
        "tax_id": "9903333444",
        "address": "Địa chỉ giả lập, TP. Đà Nẵng",
        "legacy_tax_id": "0201889900",
    },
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


def _client(db, company: dict[str, str]) -> Client:
    """Đồng bộ Client và tạo TaxEntity chuẩn, không sửa MST của entity lịch sử."""
    name = company["legal_name"]
    tax_id = company["tax_id"]
    legacy_tax_id = company["legacy_tax_id"]

    client = db.scalar(select(Client).where(Client.tax_id == tax_id))
    if client is None:
        # Chuyển Client demo cũ sang bộ dữ liệu A/B/C mới mà không tạo tenant thứ hai.
        client = db.scalar(select(Client).where(Client.tax_id == legacy_tax_id))
    if client is None:
        client = Client(name=name, tax_id=tax_id)
        db.add(client)
        db.flush()
    else:
        client.name = name
        client.tax_id = tax_id

    # Không sửa MST của TaxEntity cũ vì các chứng từ lịch sử đang tham chiếu entity_id đó.
    # Tạo/tìm entity mới theo MST chuẩn; entity cũ giữ nguyên và chuyển inactive.
    entity = db.scalar(
        select(TaxEntity).where(
            TaxEntity.client_id == client.id,
            TaxEntity.tax_id == tax_id,
        )
    )
    if entity is None:
        entity = TaxEntity(
            client_id=client.id,
            tax_id=tax_id,
            legal_name=name,
            address=company["address"],
            is_active=True,
        )
        db.add(entity)
    else:
        entity.legal_name = name
        entity.address = company["address"]
        entity.is_active = True

    db.query(TaxEntity).filter(
        TaxEntity.client_id == client.id,
        TaxEntity.tax_id == legacy_tax_id,
        TaxEntity.tax_id != tax_id,
    ).update({TaxEntity.is_active: False}, synchronize_session=False)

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
        clients = [_client(db, company) for company in COMPANIES]
        for username, _, role, idx in ACCOUNTS:
            if role == "administrator":
                if db.scalar(select(UserSystemRole.id).where(UserSystemRole.user_id == username,
                                                             UserSystemRole.revoked_at.is_(None))) is None:
                    db.add(UserSystemRole(user_id=username, role="administrator", granted_by=GRANTED_BY))
                summary.append((username, "administrator (toàn hệ thống)"))
                continue
            targets = clients if idx is None else [clients[idx]]
            if role == "requester":
                # Demo requester chỉ có một engagement công ty; thu hồi grant demo cũ,
                # giữ nguyên lịch sử bằng revoked_at thay vì xóa bản ghi.
                target_ids = [client.id for client in targets]
                db.query(UserEngagementRole).filter(
                    UserEngagementRole.user_id == username,
                    UserEngagementRole.role == role,
                    UserEngagementRole.engagement_id == ENGAGEMENT,
                    UserEngagementRole.revoked_at.is_(None),
                    UserEngagementRole.client_id.notin_(target_ids),
                ).update({UserEngagementRole.revoked_at: datetime.now(timezone.utc)},
                         synchronize_session=False)
            for client in targets:
                _grant(db, username, client.id, role)
            scope = "cả 3 công ty" if idx is None else COMPANIES[idx]["legal_name"]
            summary.append((username, f"{role} – {scope}"))
        db.commit()
    return summary


def set_local_passwords(password: str) -> None:
    """Chế độ password: lưu hash argon2 cho các tài khoản demo (sau khi đã gán role)."""
    password_hash = hash_password(password)
    with SessionLocal() as db:
        for username, *_ in ACCOUNTS:
            credential = db.get(UserCredential, username)
            if credential is None:
                db.add(UserCredential(user_id=username, password_hash=password_hash))
            else:
                credential.password_hash = password_hash
                credential.is_active = True
                credential.failed_attempts = 0
                credential.locked_until = None
        db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Tạo bộ tài khoản demo THTAX (dev/demo).")
    parser.add_argument("--keycloak-url", default=os.getenv("KEYCLOAK_URL", "http://keycloak:8080"))
    parser.add_argument("--realm", default="thtax")
    parser.add_argument("--admin-user", default=os.getenv("KEYCLOAK_ADMIN", "admin"))
    parser.add_argument("--password-stdin", action="store_true",
                        help="đọc mật khẩu chung của tài khoản demo từ stdin (dòng đầu)")
    parser.add_argument("--skip-mfa", action="store_true", help="KHÔNG bắt cài MFA. Chỉ dùng test giao diện cục bộ")
    parser.add_argument("--db-only", action="store_true", help="chỉ tạo công ty và role trong database")
    parser.add_argument("--mode", choices=["auto", "password", "keycloak"], default="auto",
                        help="auto: keycloak nếu AUTH_JWKS_URL có giá trị, ngược lại password")
    args = parser.parse_args()
    mode = args.mode if args.mode != "auto" else ("keycloak" if os.getenv("AUTH_JWKS_URL") else "password")

    if mode == "password" and not args.db_only:
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("Mật khẩu chung cho các tài khoản demo (>= 12 ký tự): ")
            if getpass.getpass("Nhập lại: ") != password:
                sys.exit("Hai lần nhập mật khẩu không khớp.")
        try:
            hash_password(password)
        except ValueError as exc:
            sys.exit(str(exc))
        print("Role trong backend:")
        for username, scope in seed_database():
            print(f"  {username:<17} {scope}")
        set_local_passwords(password)
        print("\nĐã đặt mật khẩu đăng nhập (POST /auth/login) cho các tài khoản demo.")
        return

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
