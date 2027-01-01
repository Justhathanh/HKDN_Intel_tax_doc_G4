# G4T-65 – Tenant Isolation Baseline

## 1. Trạng thái triển khai

Cập nhật ngày 31/12/2026 – Sprint 6.
Baseline kiểm thử: commit be5f63d của integration/sprint-6.

Tài liệu này cập nhật bản thiết kế cũ dựa trên e257a03,
phản ánh cơ chế đã triển khai và kiểm thử tại baseline.
Trạng thái nghiệm thu: In Review.

## 2. Thiết kế cách ly dữ liệu

- Engagement được xác định theo cặp client_id và code.
- Phân công người dùng theo client, engagement và role.
- Quyền quản trị hệ thống được quản lý riêng với quyền nghiệp vụ.
- Quyền truy cập được xác định từ tài nguyên trong database,
  không tin cậy client_id do người gọi tự cung cấp.
- Chứng từ trùng hash trong cùng khách hàng có thể dùng chung
  bản lưu, nhưng quyền truy cập vẫn được giới hạn qua
  submission và batch thuộc engagement tương ứng.
- PostgreSQL sử dụng ràng buộc toàn vẹn để ngăn liên kết
  dữ liệu giữa các tenant không tương thích.

## 3. Xác thực và phân quyền tại baseline

- Xác thực bằng Bearer token đã được kiểm tra chữ ký.
- Quyền được xác định từ phân công còn hiệu lực trong database.
- Requester: gửi, triage và theo dõi hồ sơ của mình.
- Reviewer: xem và review hồ sơ trong engagement được giao.
- Engagement Manager: retry, duyệt hoặc trả hồ sơ theo
  phạm vi engagement và điều kiện nghiệp vụ.
- Administrator: quản lý khách hàng, engagement, tài khoản
  và phân quyền hệ thống; không mặc nhiên được đọc nội dung
  chứng từ hoặc retry khi chưa có quyền nghiệp vụ phù hợp.

## 4. Kiểm soát truy cập API

- Không có quyền đọc tài nguyên: HTTP 404 not_found.
- Có quyền đọc nhưng không đủ quyền thao tác: HTTP 403 forbidden.
- API quản trị chỉ cho phép các principal có quyền phù hợp.
- Kiểm thử phân loại route nhằm phát hiện API mới chưa được
  đưa vào phạm vi kiểm thử bảo mật.
- Các sự kiện nghiệp vụ và thao tác quản trị quan trọng
  được kiểm tra thông qua audit log.

## 5. Kết quả kiểm thử hồi quy Sprint 6

| Nhóm kiểm thử | Database | Passed | Failed |
|---|---|---:|---:|
| Tenant Isolation | SQLite | 206 | 0 |
| Role & Permission | SQLite | 46 | 0 |
| Security Sprint 4 | SQLite | 14 | 0 |
| Composite Tenant Integrity | PostgreSQL 16 | 9 | 0 |
| Tổng cộng | | 275 | 0 |

Không có test bị skip trong bốn nhóm kiểm thử trên.
Mỗi lượt chạy có một cảnh báo DeprecationWarning.

Các file kiểm thử:

- tests/test_tenant_isolation.py
- tests/test_role_permissions.py
- tests/test_security_sprint4.py
- tests/test_tenant_composite_integrity.py

Nhóm PostgreSQL sử dụng database kiểm thử tách biệt.

## 6. Phạm vi thay đổi đang chờ thống nhất

Nhóm đang thảo luận bổ sung quyền can thiệp xử lý sự cố
cho Administrator. Phạm vi thao tác, điều kiện áp dụng,
giới hạn tenant và yêu cầu audit cần được xác nhận.

Kết quả 275 PASS chỉ áp dụng cho commit be5f63d,
không đại diện cho các thay đổi phân quyền chưa tích hợp.

Sau khi tích hợp các thay đổi mới, cần chạy lại kiểm thử
tenant isolation, role permission và audit log.

**Decision 2027-01-01 (Sprint 6):** Administrator is a global business superuser, as in PR #79. All engagement permissions are granted across tenants, while normal users remain tenant-scoped. Business workflow validation and audit logging remain enforced. The baseline above remains historical; current acceptance requires new regression evidence.

## 7. Nghiệm thu

Jira: https://g4tntax.atlassian.net/browse/G4T-65

Đã hoàn thành kiểm thử hồi quy theo yêu cầu review.
Chờ reviewer xác nhận kết quả và nghiệm thu.
