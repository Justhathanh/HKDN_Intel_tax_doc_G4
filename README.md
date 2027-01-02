# HKDN_Intel_tax_doc_G4
 Intelligent tax document ingestion. Separate field accuracy from whole-document correctness and preserve original signed evidence

# THTax Intelligent Tax Document Ingestion

Khung khởi đầu cho dự án. Đã có API tải tài liệu (ST01): tạo lô theo khách hàng, kiểm tra file, lưu bản gốc ghi một lần, tạo Document ID, chống gửi trùng, biên nhận và manifest. Thiết kế: `docs/G4T-10-thiet-ke-api-upload.md`, đặc tả: `docs/openapi.yaml`.

## Chạy thử

```bash
cd backend && python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

```bash
cd frontend && npm install && npm run dev
```

Mở http://localhost:5173. Không đặt `DATABASE_URL` thì dùng SQLite; `docker compose up` chạy API với PostgreSQL.

## Đặt lại mật khẩu

Tài khoản cần có email đã đăng ký và đang hoạt động. Để bật luồng tự phục vụ qua Gmail, điền `SMTP_USER` và
`SMTP_APP_PASSWORD` (Google App Password) vào `.env` ở thư mục gốc rồi chạy lại
`docker compose up -d --build api`. Hệ thống gửi mã dùng một lần, hết hạn sau 20 phút; người dùng tự tạo mật
khẩu mới. Mã chỉ được lưu dạng băm, bị vô hiệu sau khi dùng hoặc sau 5 lần nhập sai. Phiên đăng nhập cũ bị
thu hồi khi mật khẩu được đổi. Admin nhận thông báo trong biểu tượng chuông sau khi người dùng hoàn tất việc
đặt lại mật khẩu; không cần duyệt yêu cầu.

## Thùng rác

Upload bị từ chối kỹ thuật và tài khoản nhân viên được chuyển vào **Thùng rác** khi xóa. Người dùng chỉ xem/khôi
phục được upload mình đã xóa trong engagement còn quyền; admin xem, khôi phục và xóa vĩnh viễn được các mục trong
thùng rác. Xóa tài khoản sẽ khóa đăng nhập và vô hiệu hóa token; khôi phục giữ nguyên các vai trò đã cấp. Lịch sử
audit vẫn được giữ lại. Thu hồi vai trò là thao tác lưu lịch sử riêng, không được đưa vào thùng rác.

- `DELETE /submissions/{submission_id}`: chuyển upload vào thùng rác.
- `DELETE /admin/users/{user_id}`: chuyển tài khoản nhân viên vào thùng rác.
- `GET /trash`: xem danh sách trong phạm vi được cấp quyền.
- `POST /trash/submissions/{submission_id}/restore`: khôi phục.
- `POST /trash/users/{user_id}/restore`: khôi phục tài khoản.
- `DELETE /trash/submissions/{submission_id}/permanent`: admin xóa vĩnh viễn.
- `DELETE /trash/users/{user_id}/permanent`: admin xóa vĩnh viễn tài khoản và thông tin đăng nhập.

## Đối soát và bằng chứng THTax

Trang **Đối soát & bằng chứng** cho phép nhân viên có quyền trong engagement chọn lô hồ sơ, kỳ hóa đơn và nạp bảng kê CSV UTF-8. Bảng kê cần các cột mã số thuế người bán, số hóa đơn, ký hiệu, ngày hóa đơn, tiền trước thuế, tiền thuế và tổng thanh toán; tên cột tiếng Việt hoặc tiếng Anh được chấp nhận. Số tiền hỗ trợ kiểu Việt Nam như `1.250.000,00`. Giới hạn tệp là 5 MB và 5.000 dòng.

Kết quả lưu theo lần chạy và giải thích hóa đơn trùng, thiếu ở một phía, số tiền lệch, kết quả kiểm tra hiện tại, trường OCR có độ tin cậy thấp và tham chiếu hóa đơn điều chỉnh/thay thế. Hàng ưu tiên chỉ sắp xếp hồ sơ cần người xem, không phải kết luận hóa đơn sai hay bất hợp pháp. Chọn **Tải gói bằng chứng** để xuất JSON gồm phiên bản quy tắc, giá trị và vị trí trích xuất, lịch sử sửa/duyệt/audit cùng kiểm tra SHA-256 bản gốc; bản gốc được tải qua quyền truy cập chứng từ hiện có.

Quy tắc ban đầu là `baseline-1`. Quản trị viên có thể thêm phiên bản, ngày hiệu lực, URL HTTPS tham khảo và ngưỡng độ tin cậy OCR. Hệ thống chọn phiên bản có ngày hiệu lực mới nhất không vượt quá ngày cuối kỳ. Các quy tắc này hỗ trợ rà soát nội bộ; chúng không tự cập nhật theo văn bản pháp luật và không kết nối để xác minh hóa đơn với cơ quan thuế.

Chạy môi trường Docker sẽ áp dụng các migration mới nhất (hiện gồm `g4t118_user_account_trash`) khi API khởi động. Khi chạy backend thủ công, chạy `alembic upgrade head` trước khi mở trang.

## Chưa làm, không được dùng với dữ liệu thật

| Hạng mục | Hiện tại | Sprint |
| --- | --- | --- |
| Đăng nhập, MFA, 4 vai trò (SEC 01) | Keycloak (tên đăng nhập + mật khẩu + TOTP bắt buộc) + phân quyền 4 role theo engagement trong DB (G4T-94); Keycloak đang chạy chế độ dev | 1 |
| Row Level Security | Có `backend/sql/rls.sql`, chưa áp dụng và chưa test | 1 |
| Quét mã độc, sandbox (ING 03) | Chưa có | 1 |
| Kho có object lock | Thư mục cục bộ ghi một lần | 1 |
| Mã hóa, audit chống sửa đổi (SEC 02, SEC 04) | Chưa có; mới có log trạng thái | 1, 3 |
| OCR, phân loại, hàng đợi Celery | Tài liệu dừng ở `received`; `xml_parser.py` chưa nối vào luồng | 2 |
| Mapping XML | `tt-generic-v0`, chưa đối chiếu với file thật; chốt 2 biến thể tại G0 | 0, 2 |
| Duyệt, sửa, phê duyệt, xuất dữ liệu | Chưa có | 3 |

Backlog: xem `THTax_Product_Backlog.xlsx`. Mọi story gắn mã yêu cầu RFP.

### Google Sheets export

- Local testing: set `GOOGLE_SHEETS_MOCK=1`. The UI explicitly marks simulated results; no Google sheet is created.
- Live: use `GOOGLE_SHEETS_CREDENTIALS_JSON` (or `GOOGLE_SHEETS_CREDENTIALS_FILE` for a directly launched backend), enable the Sheets and Drive APIs, and configure `GOOGLE_SHEETS_USER_EMAILS_JSON` as a JSON mapping of THTAX user IDs to operator-verified Google account email addresses. Never commit secrets. The service account must be permitted to create spreadsheets and grant individual access; verify this with synthetic data in the intended Google environment before deployment.
- Only append to a spreadsheet previously created by the same user for the same customer, entity and engagement. Google Sheets uses separate structured data and `page_text` tabs; JSON contains a separate `page_text` array; CSV contains structured data only. The adapter verifies readback and records reconciliation.
