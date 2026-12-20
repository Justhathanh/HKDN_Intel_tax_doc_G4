# G4T-94 – Xác thực và phân quyền theo khách hàng, engagement, role

RFP: SEC 01 (phân quyền theo khách hàng/engagement), mục 5 (bảo mật dữ liệu). Ma trận quyền: PO Mạnh Hùng, 06/12.
Schema phân quyền: G4T-65 (PR #27, Đô).

- Phần 1 (PR #28): một chỗ kiểm tra phạm vi dùng chung cho mọi API, test chống đổi ID.
- Phần 2 (PR này): danh tính đã xác thực, quyền đọc từ `user_engagement_roles` / `user_system_roles`, kiểm theo
  client + engagement + role; API cho frontend (đăng nhập dev, `/me`, `/clients`) và API quản trị phân quyền.

## 0. Cách đăng nhập đang dùng (cập nhật 11/12)

Theo quyết định của Thành (10/12), docker-compose **mặc định đăng nhập bằng tài khoản + mật khẩu**:
`POST /auth/login {"username", "password"}` → access token (HS256, ký bằng `AUTH_JWT_SECRET`, sống 60 phút).
Mật khẩu băm argon2id trong bảng `user_credentials`; sai 5 lần khóa 15 phút; tài khoản phải có role còn hiệu lực
mới đăng nhập được. Keycloak + MFA (mục 1) vẫn giữ, bật bằng `docker compose --profile keycloak up` và `AUTH_JWKS_URL`;
khi bật Keycloak thì `/auth/login` tự tắt. **Production vẫn phải dùng Keycloak + MFA** (quyết định PO 07/12).

`AUTH_JWT_SECRET` bắt buộc đặt trong file `.env` ở thư mục gốc (xem `.env.example`), tối thiểu 32 ký tự, mỗi máy tự
tạo. Khóa trống, quá ngắn hoặc là giá trị mẫu từng nằm trong repo thì backend không cấp token (`/auth/config` trả
`mode: "none"`).

```bash
cp .env.example .env    # rồi điền AUTH_JWT_SECRET
docker compose up --build
docker compose exec api python -m scripts.seed_demo_accounts      # tạo 6 tài khoản demo + mật khẩu chung
docker compose exec api python -m scripts.set_user_password <tên>  # đặt/đổi mật khẩu một tài khoản đã có role
```

## 1. Xác thực

Người dùng **đăng nhập bằng tên đăng nhập + mật khẩu + MFA (TOTP) trên Keycloak** (phân công của Thành và quyết định
PO 07/12). Không còn ô chọn role: role và quyền lấy từ backend qua `GET /me`.

Mọi API trừ `/health` và `/auth/config` cần header:

```
Authorization: Bearer <access_token>
```

Backend kiểm chữ ký, `iss`, `aud`, `exp`; danh tính là tên đăng nhập (claim `preferred_username`, cấu hình bằng
`AUTH_USER_CLAIM`). Header `X-User` / `X-Client-Ids` **không còn tác dụng**. Quyền không nằm trong token: mỗi request
đọc lại database, nên thu hồi quyền có hiệu lực ngay.

**Keycloak** (`keycloak/realm-thtax.json`, service `keycloak` trong docker-compose, http://localhost:8080):

| Cấu hình | Giá trị |
|---|---|
| Realm / client | `thtax` / `thtax-web` (client công khai, Authorization Code + PKCE S256, không cho grant mật khẩu trực tiếp) |
| Audience | access token có `aud` chứa `thtax-api` |
| MFA | mọi tài khoản mới **bắt buộc cài TOTP** ở lần đăng nhập đầu (Google Authenticator, Microsoft Authenticator...) |
| Mật khẩu | tối thiểu 12 ký tự, có chữ hoa, chữ thường, chữ số, khác tên đăng nhập, không dùng lại 3 mật khẩu gần nhất |
| Chống dò mật khẩu | sai 5 lần thì khóa tạm, tăng dần tới 15 phút |
| Token | access token sống 15 phút; phiên đăng nhập hết sau 30 phút không hoạt động |
| Tự đăng ký | tắt; tài khoản do người quản trị tạo |

| Biến môi trường (backend) | Ý nghĩa |
|---|---|
| `AUTH_JWKS_URL` | URL JWKS của Keycloak (RS256). Có biến này thì API token dev tự tắt. |
| `AUTH_ISSUER` / `AUTH_AUDIENCE` | `http://localhost:8080/realms/thtax` / `thtax-api` |
| `AUTH_USER_CLAIM` | claim làm mã người dùng; với Keycloak là `preferred_username` |
| `AUTH_OIDC_CLIENT_ID` | client id trả cho frontend qua `/auth/config` (`thtax-web`) |
| `AUTH_JWT_SECRET`, `AUTH_DEV_LOGIN` | chỉ cho test tự động hoặc khi cố ý tắt Keycloak (`AUTH_JWKS_URL=` rỗng) |

Không cấu hình khóa nào thì mọi request bị 401 (không có chế độ mở mặc định).

**Đã chạy thử với Keycloak 26.0.7 thật** (realm nạp từ file trên):
- Đăng nhập Authorization Code + PKCE bằng tên đăng nhập + mật khẩu, nhận token có `aud = thtax-api` và
  `preferred_username`; gọi `/me`, `/clients`, API quản trị của backend đúng quyền.
- Tài khoản mới bị bắt cài TOTP. Lần đăng nhập sau phải nhập mã OTP; mã sai bị từ chối, mã đúng mới nhận token.
- Grant mật khẩu trực tiếp bị Keycloak từ chối (`unauthorized_client`). Token bị sửa → 401. `/auth/dev-token` → 404.
- Mật khẩu yếu bị từ chối khi tạo tài khoản.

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

**Đăng nhập.** Bỏ ô chọn role. Frontend hỏi backend cách đăng nhập:

```
GET /auth/config   (không cần token)
→ {"mode": "oidc", "issuer": "http://localhost:8080/realms/thtax", "client_id": "thtax-web", "audience": "thtax-api"}
```

Với `mode = "oidc"`: dùng thư viện OIDC chuẩn (khuyên dùng `oidc-client-ts`, hoặc `keycloak-js` 26) theo luồng
Authorization Code + PKCE. Người dùng được chuyển sang trang đăng nhập của Keycloak (tên đăng nhập, mật khẩu, mã OTP),
xong quay về `http://localhost:5173/...` kèm `code`; thư viện đổi `code` lấy token. Frontend **không** tự làm form
nhập mật khẩu và **không** gửi mật khẩu cho backend.

```js
import { UserManager } from "oidc-client-ts";
const cfg = await (await fetch(`${API}/auth/config`)).json();
const oidc = new UserManager({
  authority: cfg.issuer, client_id: cfg.client_id,
  redirect_uri: `${location.origin}/auth/callback`, post_logout_redirect_uri: location.origin,
  response_type: "code", scope: "openid profile",
});
// Nút "Đăng nhập": await oidc.signinRedirect();
// Trang /auth/callback: const user = await oidc.signinRedirectCallback();
// Gọi API: headers: { Authorization: `Bearer ${user.access_token}` }
// Đăng xuất: await oidc.signoutRedirect();
```

Xử lý lỗi: `401 unauthenticated` (token hết hạn/không hợp lệ) → đăng nhập lại (hoặc `signinSilent`); `403 forbidden`
→ báo "không có quyền"; `404 not_found` → "không tìm thấy hoặc không có quyền".

Với `mode = "dev"` (chỉ khi cố ý tắt Keycloak): `POST /auth/dev-token {"user_id": "..."}` → `{"access_token", ...}`.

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

## 4. Chạy thử với docker-compose và tài khoản demo

```bash
docker compose up --build              # có thêm service keycloak (http://localhost:8080)
docker compose exec api python -m scripts.seed_demo_accounts
```

Script hỏi mật khẩu quản trị Keycloak (mặc định dev ở `KEYCLOAK_ADMIN_PASSWORD` trong compose) và **một mật khẩu chung**
cho các tài khoản demo (tối thiểu 12 ký tự, có chữ hoa, chữ thường, chữ số). Không có mật khẩu nào lưu trong repo;
mật khẩu demo gửi riêng cho từng người, không gửi trong nhóm. Chạy lại được nhiều lần, phần đã có thì bỏ qua.

Bộ tài khoản theo phân công, engagement `DEMO-2026`. Ba công ty demo phải đồng bộ với
`DEFAULT_COMPANIES` của Dataset Generator; tên pháp lý là tên hiển thị chính, MST giữ nguyên dạng chuỗi:

| Tài khoản | Tên pháp lý hiển thị | MST | Phạm vi |
|---|---|---|---|
| `demo.requester1` | CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP) | `9901111222` | chỉ Công ty A |
| `demo.requester2` | CÔNG TY CỔ PHẦN DỊCH VỤ MẪU B (DỮ LIỆU GIẢ LẬP) | `9902222333` | chỉ Công ty B |
| `demo.requester3` | CÔNG TY TNHH SẢN XUẤT MẪU C (DỮ LIỆU GIẢ LẬP) | `9903333444` | chỉ Công ty C |
| `demo.reviewer` | — | — | cả 3 công ty |
| `demo.manager` | — | — | cả 3 công ty |
| `demo.admin` | — | — | quản trị toàn hệ thống; không mặc định xem nội dung chứng từ |

Script seed đồng bộ `clients.name`, `clients.tax_id` và TaxEntity đang hoạt động.
TaxEntity cũ được giữ nguyên để bảo toàn liên kết chứng từ lịch sử và chuyển inactive; không sửa MST của
entity mà chứng từ cũ đang tham chiếu. Grant requester demo ở engagement `DEMO-2026` được thu hồi theo
`revoked_at` nếu thuộc công ty cũ, sau đó cấp đúng công ty A/B/C.

Lần đăng nhập đầu, mỗi tài khoản phải quét mã QR bằng app OTP (Google/Microsoft Authenticator). `--skip-mfa` chỉ dùng
khi test giao diện cục bộ, không dùng cho buổi demo.

**Thêm requester cho công ty mới** (administrator):
1. Tạo tài khoản đăng nhập: `docker compose exec api python -m scripts.keycloak_create_user <tên>`.
2. `demo.admin` gọi `POST /clients` (tạo công ty), `POST /admin/engagements`, rồi `POST /admin/engagement-roles` với
   `role = requester` cho tài khoản vừa tạo.

Bước 1 hiện vẫn làm bằng script; muốn administrator làm trọn trên giao diện thì backend cần thêm API tạo tài khoản
Keycloak (xem mục 6).

Tạo tài khoản lẻ: `docker compose exec api python -m scripts.keycloak_create_user <tên> --first-name <tên hiển thị>`.
Cấp administrator lẻ: `docker compose exec api python -m scripts.grant_system_admin <tên> --granted-by <bạn>`.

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

1. **Keycloak / MFA:** **đã dựng** Keycloak + MFA bắt buộc cho dev/demo (mục 1). Trước khi dùng dữ liệu khách hàng
   thật còn phải: chạy Keycloak chế độ `start` với HTTPS và database riêng, đổi mật khẩu quản trị, bỏ
   `AUTH_JWT_SECRET` / `AUTH_DEV_LOGIN`, đặt `redirectUris` theo tên miền thật.
2. **Reviewer yêu cầu retry:** reviewer gửi yêu cầu retry kèm lý do, **không tự retry**; engagement_manager quyết định và
   retry trong engagement được giao. Hiện reviewer gọi retry nhận 403 (đúng). Cần thêm API yêu cầu retry (lưu lý do,
   người yêu cầu, trạng thái chờ duyệt) ở task sau.
3. **Administrator:** không mặc định xem hồ sơ (đã làm). **Chưa làm** truy cập khẩn cấp; nếu cần thì phải giới hạn thời
   gian, có lý do và ghi audit.
4. **Thêm pháp nhân:** chỉ administrator (đã làm); engagement_manager chưa có quyền.
5. **Administrator tạo tài khoản đăng nhập ngay trên giao diện** (thêm requester cho công ty mới): chưa có API; hiện
   tạo bằng `scripts.keycloak_create_user`. Muốn làm cần client service account của Keycloak cho backend.
6. **Audit log** cho cấp/thu hồi quyền, tạo khách hàng, engagement, retry: thuộc G4T-95 (Đô).
7. `tests/test_e2e_frontend_playwright.py` điều khiển giao diện cũ (`LegacyApp`) đã thay ở PR #30 và gửi header cũ;
   cần cập nhật khi frontend dùng `/auth` + `/me` (bị skip trên CI).
