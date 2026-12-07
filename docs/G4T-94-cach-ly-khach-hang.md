# G4T-94 – Xác thực và phân quyền theo khách hàng, engagement, role

RFP: SEC 01 (phân quyền theo khách hàng/engagement), mục 5 (bảo mật dữ liệu). Ma trận quyền: PO Mạnh Hùng, 06/12.
Schema phân quyền: G4T-65 (PR #27, Đô).

- Phần 1 (PR #28): một chỗ kiểm tra phạm vi dùng chung cho mọi API, test chống đổi ID.
- Phần 2 (PR này): danh tính đã xác thực, quyền đọc từ `user_engagement_roles` / `user_system_roles`, kiểm theo
  client + engagement + role; API cho frontend (đăng nhập dev, `/me`, `/clients`) và API quản trị phân quyền.

## 1. Xác thực

Mọi API trừ `/health` cần header:

```
Authorization: Bearer <access_token>
```

Backend kiểm chữ ký, `iss`, `aud`, `exp`; danh tính là claim `sub`. Header `X-User` / `X-Client-Ids` **không còn tác
dụng**. Quyền không nằm trong token: mỗi request đọc lại database, nên thu hồi quyền có hiệu lực ngay.

| Biến môi trường | Ý nghĩa |
|---|---|
| `AUTH_JWKS_URL` | Khi có Keycloak: URL JWKS, token ký RS256. Có biến này thì không dùng khóa HS256. |
| `AUTH_JWT_SECRET` | Môi trường dev/test: khóa HS256, tối thiểu 32 ký tự. |
| `AUTH_ISSUER` / `AUTH_AUDIENCE` | Mặc định `thtax-dev` / `thtax-api`; đặt theo realm/client của Keycloak. |
| `AUTH_DEV_LOGIN` | `1` thì bật `POST /auth/dev-token`. Chỉ bật ở dev (docker-compose đang bật). |

Không cấu hình khóa nào thì mọi request bị 401 (không có chế độ mở mặc định).

## 2. Ma trận quyền

| Quyền | requester | reviewer | engagement_manager | administrator (hệ thống) |
|---|:-:|:-:|:-:|:-:|
| Tạo lô, upload trong engagement được giao | ✔ | | ✔ | |
| Xem hồ sơ / job / manifest | chỉ hồ sơ **mình gửi** | cả engagement | cả engagement | **không** (phải được cấp role engagement) |
| Retry thủ công job dead letter | 403 | 403 | ✔ | |
| Tạo khách hàng, thêm pháp nhân | | | | ✔ |
| Tạo engagement, cấp/thu hồi role engagement | | | | ✔ |
| Xem danh sách mọi khách hàng | chỉ khách hàng được giao | chỉ khách hàng được giao | chỉ khách hàng được giao | ✔ |

Quy tắc kiểm tra (`backend/app/authz.py`):
- Phạm vi lấy từ tài nguyên trong DB. Tài liệu dùng chung theo `client_id + sha256`, nên engagement của tài liệu đi qua
  `submissions → batches.engagement_id`, người gửi là `submissions.actor`. File trùng giữa hai engagement: dùng chung
  bản lưu, mỗi engagement chỉ thấy lô và hồ sơ của mình.
- Danh sách (`/jobs/dead-letter`, manifest) lọc theo quyền **trước** khi đếm `total` và phân trang.

| Tình huống | Mã |
|---|---|
| Thiếu token, token sai chữ ký / hết hạn / sai `iss`, `aud` | 401 `unauthenticated` |
| Không có quyền đọc tài nguyên (khác khách hàng, khác engagement, hồ sơ của requester khác), hoặc không tồn tại | 404 `not_found` (giống hệt nhau) |
| Đọc được nhưng thiếu quyền thao tác (vd. reviewer retry), hoặc không phải administrator gọi API quản trị | 403 `forbidden` |

## 3. Hợp đồng cho frontend (Tâm, G4T-64)

**Đăng nhập (dev).** Thay ô chọn role bằng ô nhập tài khoản:

```
POST /auth/dev-token        {"user_id": "<tài khoản>"}
→ 200 {"access_token": "...", "token_type": "Bearer", "expires_in": 3600}
```

Khi có Keycloak, frontend lấy token bằng OIDC Authorization Code + PKCE; các API bên dưới không đổi.

**Thông tin người dùng** để chọn menu/giao diện (frontend chỉ ẩn/hiện, backend vẫn kiểm lại ở từng API):

```
GET /me
→ {"user_id": "...", "system_roles": ["administrator"], "system_permissions": ["client.create", ...],
   "engagements": [{"client_id": "...", "client_name": "...", "engagement_id": "E1",
                    "roles": ["requester"], "permissions": ["batch.create", "document.read_own", "document.upload"]}]}
```

Gợi ý chọn giao diện: có `administrator` → giao diện Quản trị; có `engagement_manager` → Quản lý dịch vụ; có
`reviewer` → Kiểm duyệt; chỉ `requester` → Gửi chứng từ. Một người có thể có nhiều role ở nhiều engagement.

**Danh sách khách hàng** (thay dữ liệu mẫu trong `Clients.jsx`):

```
GET /clients
→ [{"id": "...", "name": "...", "tax_id": "...", "engagements": [{"engagement_id": "E1", "my_roles": ["reviewer"]}]}]
```

**Quản trị** (màn hình Phân quyền của administrator):

| API | Mô tả |
|---|---|
| `POST /clients` | Tạo khách hàng (đã có, giờ chỉ administrator) |
| `POST /admin/engagements` `{"client_id","code"}` | Tạo engagement; 409 `engagement_exists` |
| `GET /admin/engagement-roles?client_id=&include_revoked=` | Danh sách phân công |
| `POST /admin/engagement-roles` `{"user_id","client_id","engagement_id","role"}` | Cấp role; 400 `invalid_role`, 409 `role_already_granted` |
| `DELETE /admin/engagement-roles/{id}` | Thu hồi (giữ lịch sử, ghi `revoked_at`) |

Role administrator không cấp qua API (tránh tự nâng quyền); người vận hành chạy trên server:

```bash
python -m scripts.grant_system_admin <user_id> --granted-by <người_thực_hiện>
```

## 4. Chạy thử với docker-compose

```bash
docker compose up --build
docker compose exec api python -m scripts.grant_system_admin admin.dev --granted-by setup
# Lấy token, tạo khách hàng, engagement, cấp role qua Swagger http://localhost:8000/docs (nút Authorize)
```

## 5. Test

- `tests/test_tenant_isolation.py`: khác khách hàng ở mọi API có ID → 404 giống hệt ID không tồn tại; header cũ không
  còn tác dụng; test phủ route (API mới chưa xếp nhóm thì CI đỏ).
- `tests/test_role_permissions.py`: từng role trong cùng khách hàng (requester chỉ thấy hồ sơ mình gửi, reviewer không
  retry, engagement khác cùng khách hàng không thấy, file trùng giữa engagement, administrator không xem nội dung,
  cấp/thu hồi có hiệu lực ngay), token sai/hết hạn/không ký.
- Các test viết trước G4T-94 vẫn gửi `X-User` / `X-Client-Ids`; `tests/conftest.py` (`LegacyHeaderClient`) đổi chúng
  thành token thật + role engagement_manager. Lớp này chỉ có trong test.
- Dữ liệu: dataset chính thức G4T-42 và XML trung tính `<kiem-tra/>`.

## 6. Quyết định PO (Mạnh Hùng, 07/12) và việc còn lại

1. **Keycloak / MFA:** môi trường dev dùng `POST /auth/dev-token`. **Production bắt buộc tích hợp Keycloak và bật MFA
   trước khi dùng dữ liệu khách hàng thật.** Backend đã nhận token RS256 qua `AUTH_JWKS_URL`; khi lên production phải
   tắt `AUTH_DEV_LOGIN` và bỏ `AUTH_JWT_SECRET`. Cần task riêng để dựng Keycloak + MFA.
2. **Reviewer yêu cầu retry:** reviewer gửi yêu cầu retry kèm lý do, **không tự retry**; engagement_manager quyết định và
   retry trong engagement được giao. Hiện reviewer gọi retry nhận 403 (đúng). Cần thêm API yêu cầu retry (lưu lý do,
   người yêu cầu, trạng thái chờ duyệt) ở task sau.
3. **Administrator:** không mặc định xem hồ sơ (đã làm). **Chưa làm** truy cập khẩn cấp; nếu cần thì phải giới hạn thời
   gian, có lý do và ghi audit.
4. **Thêm pháp nhân:** chỉ administrator (đã làm); engagement_manager chưa có quyền.
5. **Audit log** cho cấp/thu hồi quyền, tạo khách hàng, engagement, retry: thuộc G4T-95 (Đô).
6. `tests/test_e2e_frontend_playwright.py` điều khiển giao diện cũ (`LegacyApp`) đã thay ở PR #30 và gửi header cũ;
   cần cập nhật khi frontend dùng `/auth` + `/me` (bị skip trên CI).
