# G4T-65 – Đề xuất thiết kế Tenant Isolation

Bản nháp dựa trên main e257a03, chờ Thành duyệt schema và Hùng duyệt ma trận quyền.

- engagements: khóa chính (client_id, code). Migration đăng ký các cặp hiện có trong batches.
- user_engagement_roles: khóa chính (user_id, client_id, engagement_id, role), khóa ngoại composite đến engagements, thời điểm cấp và thu hồi quyền.
- Không tự cấp quyền cho dữ liệu cũ. user_id là định danh từ hệ thống xác thực đáng tin cậy; cần thống nhất với tích hợp Keycloak.
- require_engagement_assignment tra phân công còn hiệu lực theo đúng cặp client và engagement.

## Phần cần thống nhất trước khi nối API

- Nguồn danh tính đáng tin cậy, quy trình cấp quyền và phạm vi quản trị.
- Quyền theo client của manager và administrator, quyền retry và audit log.
- Quan hệ batch với danh mục engagement và quy trình tạo engagement.
- Xử lý tài liệu trùng hash giữa các engagement cùng client: mô hình hiện tại chia sẻ tài liệu theo client, cần xác định rõ quyền theo submission/batch trước khi đổi quy tắc.
- Sau khi thống nhất, tích hợp chính sách vào các tuyến API và FE; kiểm tra quyền ở truy vấn danh sách trước khi phân trang.

Bản nháp chưa thay đổi xác thực hiện hành hoặc nối vào API, chưa đủ để nghiệm thu G4T-65.
