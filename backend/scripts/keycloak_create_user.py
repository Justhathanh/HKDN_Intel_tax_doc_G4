"""Tạo tài khoản đăng nhập trên Keycloak (realm `thtax`) cho môi trường dev/demo (G4T-94).

Mật khẩu không ghi vào repo: script hỏi mật khẩu khi chạy (hoặc đọc từ stdin với --password-stdin).
Mặc định tài khoản mới BẮT BUỘC cài MFA (TOTP) ở lần đăng nhập đầu, theo quyết định PO 07/12.
Chỉ dùng thư viện chuẩn của Python, chạy được trên máy (không cần venv):

    python backend/scripts/keycloak_create_user.py an.reviewer --first-name An --last-name Luong

Sau khi tạo, cấp quyền trong backend bằng ĐÚNG tên đăng nhập này:
    - administrator:  docker compose exec api python -m scripts.grant_system_admin <tên> --granted-by <bạn>
    - role engagement: POST /admin/engagement-roles (tài khoản administrator gọi)
"""
import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def _request(method: str, url: str, token: str | None = None, data: dict | None = None,
             form: dict | None = None) -> tuple[int, dict, bytes]:
    headers = {}
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


def _admin_token(base: str, admin_user: str, admin_password: str) -> str:
    status, _, body = _request("POST", f"{base}/realms/master/protocol/openid-connect/token", form={
        "grant_type": "password", "client_id": "admin-cli", "username": admin_user, "password": admin_password})
    if status != 200:
        sys.exit("Không đăng nhập được tài khoản quản trị Keycloak (kiểm tra KEYCLOAK_ADMIN / mật khẩu).")
    return json.loads(body)["access_token"]


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Mật khẩu cho tài khoản mới: ")
    if getpass.getpass("Nhập lại mật khẩu: ") != first:
        sys.exit("Hai lần nhập mật khẩu không khớp.")
    return first


def main() -> None:
    parser = argparse.ArgumentParser(description="Tạo tài khoản Keycloak cho THTAX (dev/demo).")
    parser.add_argument("username")
    parser.add_argument("--first-name", default=None)
    parser.add_argument("--last-name", default="THTAX")
    parser.add_argument("--email", default=None)
    parser.add_argument("--keycloak-url", default=os.getenv("KEYCLOAK_URL", "http://localhost:8080"))
    parser.add_argument("--realm", default="thtax")
    parser.add_argument("--admin-user", default=os.getenv("KEYCLOAK_ADMIN", "admin"))
    parser.add_argument("--password-stdin", action="store_true", help="đọc mật khẩu tài khoản mới từ stdin")
    parser.add_argument("--temporary", action="store_true", help="bắt đổi mật khẩu ở lần đăng nhập đầu")
    parser.add_argument("--skip-mfa", action="store_true",
                        help="KHÔNG bắt cài MFA. Chỉ dùng để test cục bộ, không dùng cho tài khoản demo/khách hàng")
    args = parser.parse_args()

    base = args.keycloak_url.rstrip("/")
    admin_password = os.getenv("KEYCLOAK_ADMIN_PASSWORD") or getpass.getpass("Mật khẩu quản trị Keycloak: ")
    password = _read_password(args.password_stdin)
    token = _admin_token(base, args.admin_user, admin_password)
    try:
        print(create_user(base, token, args.realm, args.username, password, first_name=args.first_name,
                          last_name=args.last_name, email=args.email, temporary=args.temporary,
                          skip_mfa=args.skip_mfa))
    except UserExists:
        sys.exit(f"Tài khoản '{args.username}' đã tồn tại.")


class UserExists(Exception):
    pass


def create_user(base: str, token: str, realm: str, username: str, password: str, *, first_name: str | None = None,
                last_name: str = "THTAX", email: str | None = None, temporary: bool = False,
                skip_mfa: bool = False) -> str:
    """Tạo tài khoản và đặt mật khẩu; lỗi thì dừng chương trình. Tài khoản đã có → UserExists."""
    required = [] if skip_mfa else ["CONFIGURE_TOTP"]
    user = {"username": username, "enabled": True, "firstName": first_name or username,
            "lastName": last_name, "requiredActions": required}
    if email:
        user.update(email=email, emailVerified=True)
    status, headers, body = _request("POST", f"{base}/admin/realms/{realm}/users", token, data=user)
    if status == 409:
        raise UserExists(username)
    if status != 201:
        sys.exit(f"Tạo tài khoản thất bại (HTTP {status}): {body.decode(errors='replace')[:300]}")
    user_id = (headers.get("Location") or headers.get("location") or "").rstrip("/").rsplit("/", 1)[-1]

    status, _, body = _request("PUT", f"{base}/admin/realms/{realm}/users/{user_id}/reset-password", token,
                               data={"type": "password", "value": password, "temporary": temporary})
    if status != 204:
        _request("DELETE", f"{base}/admin/realms/{realm}/users/{user_id}", token)
        sys.exit("Mật khẩu không đạt chính sách (tối thiểu 12 ký tự, có chữ hoa, chữ thường, chữ số, khác tên "
                 f"đăng nhập). Đã hủy tạo tài khoản. Chi tiết: {body.decode(errors='replace')[:300]}")
    if skip_mfa:  # realm tự gắn CONFIGURE_TOTP cho mọi tài khoản mới (defaultAction), phải gỡ riêng
        _request("PUT", f"{base}/admin/realms/{realm}/users/{user_id}", token, data={"requiredActions": []})
    note = " (KHÔNG bắt MFA: chỉ dùng test cục bộ)" if skip_mfa else ""
    return f"Đã tạo tài khoản '{username}'{note}. Cấp role trong backend bằng đúng tên đăng nhập này."


if __name__ == "__main__":
    main()
