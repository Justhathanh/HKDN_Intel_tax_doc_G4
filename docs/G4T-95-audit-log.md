# G4T-95 – Tra cứu audit và log worker

## Chuẩn bị

Chạy các lệnh PowerShell từ thư mục gốc của dự án, nơi có `docker-compose.yml`.

```powershell
docker compose up -d --build api worker
docker compose ps
```

Service `api` chạy migration khi khởi động. Sau khi API sẵn sàng, dùng tài khoản được phân quyền thực hiện một thao tác trên môi trường demo. Với thao tác tạo client, tạo engagement, cấp/thu hồi quyền hoặc retry thủ công, lấy `X-Correlation-ID` từ response header. Response lỗi 403 và 409 của các thao tác này cũng có header đó. Retry thủ công còn trả `correlation_id` trong JSON, trùng với header.

## Sự kiện được ghi và outcome

Mỗi sự kiện nằm trong bảng `audit_logs`, trường `after_data->>'outcome'` cho biết kết quả:

| outcome | Khi nào | Ví dụ |
|---|---|---|
| `success` | Thao tác thành công | `client_created`, `engagement_created`, `role_granted`, `role_revoked`, `job_retried` |
| `denied` | HTTP 403: người dùng không đủ quyền | Engagement Manager gọi `POST /admin/engagements`; Reviewer gọi retry |
| `conflict` | HTTP 409: trùng hoặc sai trạng thái | `engagement_exists`, `role_already_granted`, `job_not_retryable` |

Sự kiện `denied` và `conflict` dùng cùng `action` với thao tác tương ứng và có thêm `error_code` trong `after_data`. Lần bị từ chối hoặc trùng không làm thay đổi dữ liệu nghiệp vụ.

Các trường hợp không ghi vào `audit_logs`:

- HTTP 404 và lỗi xác thực (401), vì không có đối tượng hợp lệ để gắn sự kiện. Cố ý trả 404 cho tài nguyên người dùng không được thấy để không lộ sự tồn tại của nó.
- `POST /clients` bị từ chối (403): chưa có `client_id`, mà `audit_logs.client_id` là cột bắt buộc. Lần này chỉ có dòng log `audit_event ... outcome=denied` và header `X-Correlation-ID`.
- `POST /admin/engagements` và `POST /admin/engagement-roles` bị từ chối khi `client_id` không tồn tại: cũng chỉ có dòng log và header. Response có cùng dạng với trường hợp client tồn tại để người không có quyền không dò được khách hàng.

## Tra audit theo correlation ID

Mở PostgreSQL trong service `db`:

```powershell
docker compose exec db psql -U thtax -d thtax
```

Tại dấu nhắc `thtax=#`, chạy từng bước sau. Khi được hỏi, dán correlation ID vừa lấy rồi nhấn Enter.

```sql
\prompt 'Correlation ID: ' cid

SELECT created_at, client_id, actor, action, entity_type, entity_id,
       after_data->>'outcome' AS outcome
FROM audit_logs
WHERE correlation_id = :'cid'
ORDER BY created_at, id;
```

Đối với retry thủ công, dùng truy vấn sau để đối chiếu sự kiện `job_retried` với job mới và job gốc:

```sql
SELECT a.created_at, a.actor, a.client_id,
       a.after_data->>'retry_of_job_id' AS original_job_id,
       j.id AS retry_job_id, j.status, j.attempt_no, j.correlation_id
FROM audit_logs AS a
JOIN processing_jobs AS j
  ON j.id = a.entity_id AND j.client_id = a.client_id
WHERE a.action = 'job_retried'
  AND a.correlation_id = :'cid'
ORDER BY a.created_at, a.id;
```

Lần retry tạo job mới trả HTTP 201. Nếu bấm lại khi job đó vẫn đang chờ hoặc đang chạy, API trả HTTP 200 với cùng job. Hai lần gọi này chỉ tạo một sự kiện `job_retried`. Gõ `\q` để thoát PostgreSQL.

## Đối chiếu log API

API ghi một dòng log cho mỗi sự kiện, chỉ gồm mã định danh và outcome, không chứa tên khách hàng, mã số thuế, token hay nội dung hồ sơ:

```
audit_event action=client_created outcome=success entity_type=client entity_id=<uuid> correlation_id=<uuid>
```

```powershell
$cid = Read-Host "Correlation ID"
docker compose logs --since 30m api | Select-String -SimpleMatch $cid
```

Dòng log và dòng `audit_logs` cùng `correlation_id`. Dòng log được ghi sau khi commit thành công.

## Đối chiếu log worker

Trong PowerShell, nhập correlation ID của job cần kiểm tra:

```powershell
$cid = Read-Host "Correlation ID cua job"
docker compose logs --since 30m worker | Select-String -SimpleMatch $cid
```

Khi worker gặp lỗi trong khoảng thời gian đã chọn, tìm dòng `job_failed` và đối chiếu `job_id`, `correlation_id`, `attempt_no`, `status`, `error_code` và `will_retry`. Một job thành công có thể không xuất hiện khi tìm dòng lỗi. Dùng dữ liệu demo khi chụp minh chứng.

## Quyền truy cập và thời hạn lưu

- Log worker thô dành cho quản trị viên hạ tầng hoặc người vận hành được ủy quyền. Việc truy cập hệ thống log tập trung phải được ghi nhận để kiểm tra.
- Requester, Reviewer và Engagement Manager xem trạng thái, mã lỗi an toàn và số lần retry trong phạm vi hồ sơ được phép. Quyền xem hồ sơ hoặc retry không cấp quyền đọc log thô.
- Lệnh `psql` ở trên phục vụ kiểm tra môi trường Docker Compose của người vận hành. Tài khoản database trong ví dụ có thể đọc dữ liệu của nhiều client.
- Nhóm cần xác nhận thời hạn lưu riêng cho audit trong database và log vận hành, người chịu trách nhiệm, cùng cơ chế xóa khi hết hạn. Thời hạn cụ thể hiện đang chờ xác nhận.