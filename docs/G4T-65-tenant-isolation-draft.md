# G4T-65 – Đề xuất thiết kế Tenant Isolation

Bản nháp dựa trên main e257a03, Hùng đã chốt phạm vi quyền, schema đang chờ Thành duyệt.

- engagements: khóa chính (client_id, code). Migration đăng ký các cặp hiện có trong batches.
- user_engagement_roles: khóa chính id riêng cho mỗi lần cấp. Mỗi bộ (user_id, client_id, engagement_id, role) chỉ có một phân công đang hiệu lực. Ba role theo engagement là requester, reviewer và engagement_manager.
- user_system_roles: cấp và thu hồi administrator ở cấp hệ thống. Mỗi user chỉ có một lần cấp administrator đang hiệu lực. Để đọc hồ sơ, user cần thêm phân công trong engagement tương ứng.
- Không tự cấp quyền cho dữ liệu cũ. user_id là định danh từ hệ thống xác thực đáng tin cậy; cần thống nhất với tích hợp Keycloak.
- require_engagement_assignment tra phân công còn hiệu lực theo đúng cặp client và engagement.

## Phần cần thống nhất trước khi nối API

- Nguồn danh tính đáng tin cậy, quy trình cấp quyền và phạm vi quản trị.
- Nối quyền tạo client và retry toàn hệ thống với administrator, bổ sung audit log cho thao tác quản trị. Engagement Manager được retry trong engagement được giao, Reviewer chỉ được yêu cầu retry.
- Quan hệ batch với danh mục engagement và quy trình tạo engagement.
- Xử lý tài liệu trùng hash giữa các engagement cùng client: mô hình hiện tại chia sẻ tài liệu theo client, cần xác định rõ quyền theo submission/batch trước khi đổi quy tắc.
- Sau khi thống nhất, tích hợp chính sách vào các tuyến API và FE; kiểm tra quyền ở truy vấn danh sách trước khi phân trang.

Bản nháp chưa thay đổi xác thực hiện hành hoặc nối vào API, chưa đủ để nghiệm thu G4T-65.
