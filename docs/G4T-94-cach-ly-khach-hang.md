# G4T-94 – Cách ly dữ liệu giữa khách hàng ở các API xử lý tài liệu

RFP: SEC 01 (phân quyền theo khách hàng/engagement), mục 5 (bảo mật dữ liệu).

## Phần đã làm (PR này)

- `backend/app/authz.py`: một chỗ kiểm tra phạm vi dùng chung cho mọi API.
  - `scoped(db, user, Model, id)` đọc tài nguyên từ DB, lấy `client_id` **từ chính tài nguyên** (không tin `client_id` người gọi gửi lên), rồi kiểm tra người dùng có phạm vi khách hàng đó.
  - Không tồn tại và khác khách hàng trả về **cùng một** 404 `not_found` (cùng body), nên không dò được ID của khách hàng khác.
- `main.py`: mọi API nhận ID (`client_id`, `batch_id`, `document_id`, `job_id`) đều đi qua `scoped()`.
- `errors.py`: thêm mã 403 `forbidden`, dành cho kiểm tra role (chưa dùng, chờ phần phân quyền).

| Tình huống | Mã |
|---|---|
| Chưa đăng nhập (thiếu `X-User`) | 401 `unauthenticated` |
| ID không tồn tại, hoặc thuộc khách hàng khác | 404 `not_found` (giống hệt nhau) |
| Đúng khách hàng nhưng role không đủ quyền | 403 `forbidden` (sau khi có bảng gán quyền) |

## Test (`backend/tests/test_tenant_isolation.py`)

Hai khách hàng A, B, dùng hóa đơn XML chính thức của dataset G4T-42.

- B dùng ID của A ở **mọi** API có ID, và ở `POST /batches` (đổi `client_id` trong body) → 404, body giống ID không tồn tại, không lộ ID nào của A.
- A dùng ID của mình → thành công (luồng upload/xử lý hợp lệ không bị ảnh hưởng).
- Người dùng chưa được cấp khách hàng nào → 404. Thiếu đăng nhập → 401.
- Danh sách dead letter và manifest chỉ chứa dữ liệu của mình.
- **Phủ route:** API mới chưa được xếp vào bảng kiểm tra thì CI đỏ.
- Đã thử bỏ dòng kiểm tra trong `authz.py`: 23 test đỏ. Thử thêm route có ID mà không khai báo: test phủ route đỏ.

## Phần chờ (phụ thuộc)

1. **Phạm vi tự khai:** `X-Client-Ids` hiện do người gọi tự gửi. Test `test_self_declared_client_scope_is_not_trusted` đang `xfail` (strict) để ghi lại lỗ hổng này. Sửa khi phạm vi lấy từ bảng gán quyền (PR #27 của Đô, G4T-65); khi đó test tự chuyển sang đỏ và phải bỏ `xfail`.
2. **Role và engagement:** quyết định PO (30/11): người dùng engagement này không được thấy hồ sơ của engagement khác, kể cả khi file trùng hash dùng chung bản lưu. Cần bảng gán quyền theo engagement + ma trận quyền 4 role (requester, reviewer, engagement_manager, administrator). Làm sau khi PR #27 merge và ma trận được chốt.
3. **Audit và che dữ liệu nhạy cảm:** không thuộc task này (G4T-95 và task che dữ liệu sẽ tạo).
