# G4T-78 – Review Error Logging Security

## Kết quả rà soát

Mã nguồn cơ sở: `e257a03` (main).

- `jobs.safe_error` chuẩn hóa mã lỗi theo SAFE_ERRORS; thông báo lỗi lưu trong Processing Job là thông báo cố định.
- Worker ghi log sau khi commit kết quả lỗi, gồm định danh job/tài liệu, correlation ID dạng UUID, số lần thử, trạng thái, mã lỗi chuẩn hóa và cờ retry. Correlation ID không phải UUID được hiển thị dưới dạng `redacted`.
- Không ghi thông báo exception thô, kiểu exception tùy ý hay stack trace trong bản ghi sự kiện lỗi của worker.
- Retry tự động giữ correlation ID và tăng số lần thử. Lỗi kết thúc có trạng thái dead_letter.
- Docker Compose chạy worker riêng, không công bố cổng worker. Log đi ra stdout/stderr của tiến trình. Quyền xem log thực tế phụ thuộc cấu hình hạ tầng Docker và hệ thống thu thập log.

## Minh chứng kiểm thử

- `test_error_metadata_is_safe`: kiểm tra thông báo lỗi cố định trong database.
- `test_worker_logs_safe_retry_metadata`: kiểm tra nội dung log của worker, correlation ID, lần thử và không có exception traceback.
- `test_worker_rejects_non_invoice_xml_instead_of_false_success`: kiểm tra log khi job chuyển dead_letter.
- SQLite, Python 3.12: toàn bộ backend **262 passed, 11 skipped, 1 warning**. Cảnh báo deprecation của Starlette TestClient.

Chạy lại tại backend:

```bash
python -m pytest -q tests/test_background_queue.py tests/test_processing_jobs.py
python -m pytest -q
```

## Còn cần nghiệm thu

- Chạy CI PostgreSQL sau khi tạo PR.
- Quản trị viên hạ tầng xác nhận RBAC tại nơi xem và thu thập log, giới hạn quyền theo nhiệm vụ, thời hạn lưu và kiểm tra quyền truy cập thực tế.
- Rà soát log do thư viện phụ thuộc và lỗi hạ tầng tạo ra trong môi trường triển khai.
- Phối hợp G4T-65 để kiểm tra quyền khi API trả error metadata.
- Giữ Jira ở In Review trong khi các mục trên chưa được xác nhận.

