# G4T-107 — Admin User, Role & Permission Management

## Phạm vi

Được xây dựng trên main f5aec22 (PR #58). Kế thừa RBAC G4T-94,
tenant isolation G4T-65 và Audit Log G4T-95/G4T-37. Không thay đổi quyền nghiệp vụ
của Requester, Reviewer hoặc Engagement Manager.

| Yêu cầu Jira | Triển khai |
| --- | --- |
| Tạo người dùng Requester, Reviewer, EM và Admin | Admin tạo hồ sơ và phân công role theo Client/Engagement; credential do operator/IdP độc lập cấp; tài khoản Administrator được cấp quyền bằng CLI vận hành theo policy hiện hữu. |
| Cập nhật, khóa/mở | Tên hiển thị, trạng thái tài khoản; khóa chặn login và token đã cấp. Mở khóa yêu cầu token mới; xóa bộ đếm lỗi đăng nhập nội bộ. |
| Gán/thu hồi role và permission | Dùng API engagement role đã có; permissions suy ra từ ma trận role, không cấp permission tùy ý. Thu hồi có hiệu lực ở request tiếp theo. |
| Gán phạm vi | Kiểm tra cặp Client/Engagement có thật; kiểm tra phạm vi ở API nghiệp vụ vẫn dựa trên tài nguyên trong DB. |
| Chống tự nâng quyền / audit | Chặn tự gán role nghiệp vụ qua HTTP, chặn cấp Administrator qua HTTP, chặn tự khóa; ghi audit khi tạo/sửa/khóa/mở và các thay đổi role. |
| Admin không mặc nhiên đọc chứng từ | Không thêm bất cứ permission đọc file/OCR/nội dung nào cho Administrator. |

## API

Tất cả yêu cầu Bearer token và quyền `user.manage` (chỉ Administrator).

| Method | Endpoint | Nội dung |
| --- | --- | --- |
| GET | /admin/users?limit=50&offset=0 | Danh sách tài khoản, role/scope/permissions, trạng thái; không trả hash/mật khẩu |
| POST | /admin/users | user_id, display_name; không nhận mật khẩu hoặc role |
| PATCH | /admin/users/{user_id} | display_name |
| PATCH | /admin/users/{user_id}/status | is_active (boolean) |
| GET | /admin/system-audit?limit=100&offset=0 | Nhật ký quản trị cấp hệ thống |
| POST | /admin/engagement-roles | API có sẵn để gán role/scope |
| DELETE | /admin/engagement-roles/{grant_id} | API có sẵn để thu hồi |

`POST /admin/users` chỉ tạo hồ sơ, chuẩn hóa username mới về chữ thường và
không cho tạo alias trùng tên (kể cả tài khoản cũ viết hoa). Không thay đổi định danh cũ
hoặc liên kết role; đăng nhập cũ vẫn dùng đúng định danh đang lưu. Quyền được cấp riêng
qua `POST /admin/engagement-roles`, một role còn hiệu lực trên mỗi engagement.
Admin không được cung cấp mật khẩu qua API, kể cả chế độ password; yêu cầu cũ có
mật khẩu bị từ chối 403 `credential_operator_only`, ghi audit và correlation ID.
Tài khoản chưa có credential không thể đăng nhập bằng password ngay cả khi đã có role.

**Ranh giới vận hành:** hệ thống thật ưu tiên OIDC/Keycloak, tắt `AUTH_DEV_LOGIN`.
Người vận hành IdP phải độc lập với Admin THTAX, không cho Admin tự tạo danh tính
Keycloak với mật khẩu mà họ kiểm soát hoặc tự đăng ký danh tính giả. Nếu chạy local
password, người vận hành có quyền server (khác Admin THTAX) cấp mật khẩu trực tiếp
cho người dùng qua lệnh tương tác, sau khi xác minh danh tính/phạm vi và có role:

```bash
python -m scripts.set_user_password <username>
```

Không chia sẻ mật khẩu với Admin THTAX. Trước khi triển khai, rà soát những credential
đã được tạo bằng HTTP trước đây; nếu không xác minh được nguồn, người vận hành
phải thu hồi/đổi mật khẩu và vô hiệu token cũ theo quy trình. Cơ chế duyệt hai người
cho grant rộng hơn chưa được triển khai; cần PO xác nhận mô hình quyền và vai trò
vận hành. Keycloak đơn thuần không đủ nếu Admin THTAX cũng kiểm soát IdP.

Việc khóa chặn truy cập THTAX, không thay đổi trạng thái IdP. Với OIDC token mới
phải có iat sau mốc khóa/mở. Với local password, `locked_until` là mốc UTC của khóa
tạm (null nếu không còn hiệu lực); khóa tạm không đồng nghĩa vô hiệu mọi token hiện có.
Admin có thể mở khóa từ UI, xóa bộ đếm và vô hiệu token cũ. Không cấp role cho
tài khoản bị vô hiệu hoặc đang khóa tạm. Danh sách tài khoản tải theo page với
số query cố định, không nạp password hash.

Tạo Administrator: tạo hồ sơ tài khoản trước. Người vận hành có quyền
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

- Migration 0016 giữ nguyên vì đã merge. `0019_merge_heads.py` hợp nhất 3 nhánh; chuỗi tiếp tục đến `g4t112_one_role_per_engagement` (0023). Không đổi lịch sử migration đã triển khai.
- `user_accounts` lưu profile/trạng thái và phiên bản token; không thay thế
  `user_credentials` hay các bảng role. Tài khoản cũ không có profile vẫn hoạt động,
  profile được khởi tạo khi quản trị.
- `system_audit_logs` ghi actor, target, action, outcome, UTC, correlation ID và
  metadata đã chọn lọc. Các event user_created, user_updated, user_locked,
  user_unlocked, system_role_granted/system_role_revoked. Audit cấp Client/Engagement
  tiếp tục dùng `audit_logs`. Cấp role và tạo hồ sơ là các thao tác độc lập.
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

Test G4T-107 kiểm tra role theo engagement, chặn Admin đặt mật khẩu và đăng nhập giả,
operator CLI, OIDC, khóa/deny audit, username, thời hạn khóa tạm và số query theo page.
Các bộ auth, password, role, tenant và security là regression liên quan.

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
