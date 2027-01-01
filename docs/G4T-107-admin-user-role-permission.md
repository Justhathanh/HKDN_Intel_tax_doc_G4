# G4T-107 — Admin User, Role & Permission Management

## Phạm vi

Được xây dựng trên main f5aec22 (PR #58). Kế thừa RBAC G4T-94,
tenant isolation G4T-65 và Audit Log G4T-95/G4T-37. Không thay đổi quyền nghiệp vụ
của Requester, Reviewer hoặc Engagement Manager.

| Yêu cầu Jira | Triển khai |
| --- | --- |
| Tạo người dùng Requester, Reviewer, EM và Admin | Admin tạo tài khoản và phân công role theo Client/Engagement; tài khoản Administrator được cấp quyền bằng CLI vận hành theo policy hiện hữu. |
| Cập nhật, khóa/mở | Tên hiển thị, trạng thái tài khoản; khóa chặn login và token đã cấp. Mở khóa yêu cầu token mới; xóa bộ đếm lỗi đăng nhập nội bộ. |
| Gán/thu hồi role và permission | Dùng API engagement role đã có; permissions suy ra từ ma trận role, không cấp permission tùy ý. Thu hồi có hiệu lực ở request tiếp theo. |
| Gán phạm vi | Kiểm tra cặp Client/Engagement có thật; kiểm tra phạm vi ở API nghiệp vụ vẫn dựa trên tài nguyên trong DB. |
| Chống tự nâng quyền / audit | Chặn tự gán role nghiệp vụ qua HTTP, chặn cấp Administrator qua HTTP, chặn tự khóa; ghi audit khi tạo/sửa/khóa/mở và các thay đổi role. |
| Administrator superuser | Administrator có đầy đủ quyền nghiệp vụ và quyền truy cập mọi trang/khách hàng, gồm đọc/sửa chứng từ, upload, duyệt, retry và export; thay thế chính sách ban đầu của G4T-107 theo yêu cầu mới. |

## API

Tất cả yêu cầu Bearer token và quyền `user.manage` (chỉ Administrator).

| Method | Endpoint | Nội dung |
| --- | --- | --- |
| GET | /admin/users?limit=50&offset=0 | Danh sách tài khoản, role/scope/permissions, trạng thái; không trả hash/mật khẩu |
| POST | /admin/users | user_id, display_name, password (local), role, client_id, engagement_id |
| PATCH | /admin/users/{user_id} | display_name |
| PATCH | /admin/users/{user_id}/status | is_active (boolean) |
| GET | /admin/system-audit?limit=100&offset=0 | Nhật ký quản trị cấp hệ thống |
| POST | /admin/engagement-roles | API có sẵn để gán role/scope |
| DELETE | /admin/engagement-roles/{grant_id} | API có sẵn để thu hồi |

`POST /admin/users` nhận role requester, reviewer, engagement_manager hoặc null.
Nếu role là null thì bỏ client_id/engagement_id. Tên đăng nhập là định danh ổn định,
không hỗ trợ đổi user_id. Mật khẩu local 12–128 ký tự, hash Argon2, không ghi log.
Tài khoản OIDC phải được provision ở Keycloak trước, chỉ đăng ký định danh/phân quyền
ứng dụng từ đây; không nhận mật khẩu OIDC qua API. Việc khóa chặn truy cập THTAX,
không thay đổi trạng thái tài khoản ở hệ thống IdP. Với OIDC, token mới phải có iat
sau mốc khóa/mở (độ phân giải giây). Không thay đổi policy quản lý IdP.

Tạo Administrator: tạo tài khoản với role null trước. Người vận hành có quyền
chạy lệnh sau trên môi trường triển khai, không cấp quyền Administrator qua HTTP:

```bash
python -m scripts.grant_system_admin admin-new --granted-by authorized-operator
python -m scripts.grant_system_admin admin-new --revoke --granted-by authorized-operator
```

Thu hồi quyền hệ thống trước nếu cần khóa một Administrator khác. Tài khoản chưa
cấp role không được login qua local password flow cho đến khi có role. Không dùng
tài khoản Administrator để tự gán quyền nghiệp vụ. Những quy trình phê duyệt
quyền Administrator và kiểm soát cấp quyền cho danh tính khác vẫn thuộc vận hành.

## Dữ liệu và Audit

- Migration `0016_admin_accounts.py` nối tiếp `g4t55_entity_scoped_hash`.
- `user_accounts` lưu profile/trạng thái và phiên bản token; không thay thế
  `user_credentials` hay các bảng role. Tài khoản cũ không có profile vẫn hoạt động,
  profile được khởi tạo khi quản trị.
- `system_audit_logs` ghi actor, target, action, outcome, UTC, correlation ID và
  metadata đã chọn lọc. Các event user_created, user_updated, user_locked,
  user_unlocked, system_role_granted/system_role_revoked. Audit cấp Client/Engagement
  tiếp tục dùng `audit_logs`. Cấp role lúc tạo account dùng cùng correlation ID.
- Trigger append-only PostgreSQL cấm UPDATE/DELETE/TRUNCATE; SQLite test hỗ trợ
  guard UPDATE/DELETE. Không coi trigger là cơ chế chống DBA có quyền thay đổi schema.
- Audit không ghi mật khẩu, token, hash mật khẩu hay nội dung hồ sơ. API không trả lại
  payload lỗi validation chứa password. Các hành vi bị từ chối có xác thực được ghi
  khi có thể; không ghi toàn bộ request thô.

## Giao diện

Đăng nhập bằng Administrator; mở menu Phân quyền / Quản trị tài khoản.
Tab Tài khoản: tạo, danh sách, chỉnh tên, khóa/mở, cấp/thu hồi role theo Client/Engagement.
Tab Nhật ký quản trị: sự kiện quản trị hệ thống và lịch sử cấp/thu hồi role;
tab Chính sách quyền: ma trận quyền thực tế trả từ Backend. Không dùng mock data.

## Kiểm thử trên Windows (VS Code Terminal)

Từ thư mục backend của worktree G4T-107, dùng Python của venv đã cài requirements:

```powershell
Remove-Item Env:TEST_DATABASE_URL -ErrorAction SilentlyContinue
$env:ORIGINALS_BACKEND = "local"
python -m pytest -v -rs tests/test_admin_users_g4t107.py
python -m pytest -q -rs tests/test_admin_users_g4t107.py tests/test_auth_oidc.py tests/test_password_login.py tests/test_role_permissions.py tests/test_tenant_isolation.py
```

Test riêng G4T-107 gồm tạo từng role, login, chỉnh sửa, khóa/mở, token cũ,
legacy user, chặn user thường, self-escalation, sai scope, revoke, không rò mật khẩu,
Administrator truy cập chứng từ toàn cục, OIDC token, CLI cấp/thu hồi Admin, migration append-only.

Trên PostgreSQL, chỉ sử dụng database test riêng có thể xóa: fixture pytest drop/create
schema. Không trỏ TEST_DATABASE_URL tới DB thật hoặc DB của nhóm. Chạy Alembic trên
một DB migration riêng, sau đó chạy nhóm test với TEST_DATABASE_URL riêng. Giao diện:
`cd frontend`, `npm ci`, `npm run build`. Chạy stack dev theo README của dự án,
dùng volume/database riêng và migration trước khi vào UI.

## Hạng mục cần nghiệm thu

- Migration PostgreSQL tại máy có Docker; kiểm tra trigger DDL và test G4T-107 trên PG.
- Thử giao diện trên stack thực tế, đăng nhập Keycloak thật nếu nhóm dùng OIDC.
- Xác nhận với PO quy trình cấp Administrator bằng công cụ vận hành (giữ nguyên
  policy của main) và phạm vi tạo user bên Keycloak.

## Sprint 6 conflict resolution (2027-01-01)

- Administrator retains global business permissions. Local account creation may include an initial temporary password and an initial scoped role. First sign-in requires changing the password before any business API call; the old token and temporary password are invalid after change. OIDC credentials remain IdP-managed.
- Usernames are normalized to lowercase for new accounts; legacy case-only aliases are rejected. Temporarily locked or disabled accounts cannot receive new or updated engagement roles. Admin can view lock expiry and unlock accounts.
- Account list uses bounded bulk queries without loading password hashes. Email, account trash, notifications, audit and initial scoped role assignment remain supported.
- Migration history is unchanged; verify Alembic head and regenerate OpenAPI from code.

### Browser regression and generated-data acceptance

The browser suite starts its own API, Vite, worker and temporary SQLite database; use synthetic data only. With Playwright installed in the backend virtualenv, run from backend:

```powershell
$env:THTAX_SHOW_WEB = "1"
python -m pytest tests/test_e2e_frontend_playwright.py -v -s
$env:THTAX_ACCEPTANCE_ROOT = "$env:USERPROFILE\Downloads"
python -m pytest tests/test_dataset_web_acceptance.py -v -s
```

The optional dataset test verifies a manifest hash, creates three matching client tax IDs and scoped Requesters, processes one XML per company, and rejects all other-client document, batch and upload access. It is not the full dataset acceptance benchmark. Manager approval/export in the existing end-to-end scenario is verified through real API requests, not an automated click-through of the Manager UI.
