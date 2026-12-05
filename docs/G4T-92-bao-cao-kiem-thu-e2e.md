# G4T-92 – Báo cáo Kiểm thử Tích hợp End-to-End (Upload → Processing Result)

Tài liệu báo cáo kết quả kiểm thử luồng nghiệp vụ xuyên suốt (không dùng mock) cho nhiệm vụ **G4T-92** (Sprint 3).

---

## 1. Môi trường & Cách chạy

### 1.1. Chạy Full-stack bằng 1 lệnh với Docker Compose (`DB + API + Worker + Frontend`)
```bash
docker compose up --build
```
- Frontend: `http://localhost:5173`
- Backend API: `http://localhost:8000`
- PostgreSQL: cổng nội bộ `db:5432` (kèm healthcheck cho `api` và `worker`)

### 1.2. Chạy bộ test tự động E2E (`pytest`)
```bash
cd backend
# 1. Bộ test E2E API -> Worker -> DB -> Retrieval
pytest -v tests/test_e2e_pipeline.py

# 2. Bộ test trình duyệt thật Playwright (Frontend + Backend + Worker thật, không mock)
pytest -v tests/test_e2e_frontend_playwright.py

# 3. Toàn bộ backend test suite
pytest -q
```

---

## 2. Kết quả kiểm thử chi tiết (Pass / Fail / Chưa hỗ trợ)

| Nhóm kịch bản | Tên test case | Trạng thái | Ghi chú chi tiết |
|---|---|---|---|
| **E2E Pipeline (XML)** | `test_e2e_xml_upload_worker_extraction_and_api_retrieval` | **PASSED** ✅ | Upload XML $\rightarrow$ Job `queued` $\rightarrow$ Worker parse XML thật $\rightarrow$ Lưu `ExtractionRun`, `ExtractedField`, `DocumentValidation` $\rightarrow$ API `SUCCEEDED`. |
| **E2E Pipeline (PDF Text)** | `test_e2e_digital_pdf_text_layer_extraction` | **PASSED** ✅ | Upload PDF điện tử $\rightarrow$ Worker đọc lớp chữ theo trang (`pdf_text`) $\rightarrow$ Lưu DB & API `SUCCEEDED`. |
| **E2E Pipeline (PDF Scan)** | `test_e2e_scanned_pdf_routes_to_needs_ocr` | **PASSED** ✅ | Upload PDF scan không có text layer $\rightarrow$ Worker đánh dấu `ExtractionRun.status = needs_ocr`, `ocr_pages = [1]` (không trả chuỗi rỗng giả). |
| **E2E Pipeline (Ảnh OCR)** | `test_e2e_image_ocr_currently_unsupported_pending_g4t90` | **PASSED** ✅ *(Chờ OCR)* | Ảnh PNG/JPG hiện đi vào `dead_letter` với mã `unsupported_document` (không báo thành công giả). |
| **Negative: File hỏng/sai schema** | `test_e2e_negative_corrupt_and_malformed_files` | **PASSED** ✅ | PDF hỏng & XML sai cú pháp bị chặn ngay `422 corrupt_file`; XML sai cấu trúc hóa đơn vào `dead_letter` (`xml_schema_invalid`). |
| **Negative: OCR Failure & DLQ** | `test_e2e_negative_ocr_failure_retry_and_dead_letter` | **PASSED** ✅ | Lỗi tạm thời `ocr_timeout` tự động retry theo backoff; quá `max_attempts = 3` định tuyến vào `dead_letter`. |
| **Negative: Auth & Cross-tenant** | `test_e2e_negative_unauthorized_and_cross_tenant_isolation` | **PASSED** ✅ | Thiếu xác thực trả `401`; truy cập chéo tenant trả `404` trên mọi endpoint. |
| **Playwright Real Browser E2E** | `test_playwright_e2e_upload_and_real_backend_processing` | **PASSED** ✅ | Trình duyệt thật mở FE Vite, tạo Client/Batch, upload XML + PDF, xác nhận bảng danh sách & panel Chi tiết tài liệu hiển thị `"Đã nhận"` và Worker thật xử lý xong `succeeded`. |

---

## 3. Các case CHƯA ĐƯỢC HỖ TRỢ trên `main` hiện tại (Cần phối hợp Sprint 3)

1. **Tích hợp OCR thật vào Worker (`G4T-90` – đang `To Do`)**:
   - PDF scan đã định tuyến đúng sang `needs_ocr` (`G4T-62`), nhưng chưa có worker OCR (`PaddleOCR`) đọc nội dung văn bản từ `ocr_pages` và ảnh JPG/PNG (`unsupported_document`).
2. **Hiển thị kết quả ProcessingJob / OCR / Phân loại trên giao diện Chi tiết tài liệu FE (`frontend/src/main.jsx`)**:
   - Hiện tại FE đã hiển thị thật trạng thái tiếp nhận (`Đã nhận` từ `/batches/{id}/manifest`), nhưng các mục *Trạng thái xử lý nền*, *Kết quả OCR*, và *Kết quả phân loại* trong panel `Chi tiết tài liệu` vẫn đang là placeholder chờ tích hợp API trên FE.
3. **Phân quyền 4 Role RBAC (`requester`, `reviewer`, `engagement_manager`, `administrator`)**:
   - Đang chờ `G4T-94` / `G4T-95` hoàn thiện để bổ sung bộ test phân quyền RBAC & Audit Trail.
