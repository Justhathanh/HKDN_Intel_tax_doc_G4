## 5. Cập nhật tích hợp OCR (G4T-90) & hợp đồng hiển thị (G4T-64 / G4T-68)

1. **Khi chưa bật OCR (`OCR_ENABLED` tắt):**
   - PDF có trang scan vẫn ghi `extraction_runs.status = needs_ocr`, các trang thiếu chữ có `field_status = missing`, giá trị `NULL`.
   - Ảnh JPG/PNG trả về `unsupported_document`.
2. **Khi bật OCR (`OCR_ENABLED=1` trong Docker/production):**
   - Các trang PDF scan trong `ocr_pages` và ảnh JPG/PNG được xử lý bằng `tesseract-ocr` (`extraction_method = 'ocr'`, lưu kèm `confidence` và `page_number`).
   - `ExtractionRun.status` hỗ trợ thêm trạng thái **`needs_review`** khi có trang không đọc được chữ sau OCR hoặc độ tin cậy thấp hơn ngưỡng cấu hình `OCR_LOW_CONFIDENCE_THRESHOLD` (mặc định `0.60`, chốt ngưỡng theo trường với G4T-96).
   - `ExtractionRun.metadata_json` bổ sung hai danh sách **`unreadable_pages`** và **`low_confidence_pages`** để giao diện (G4T-64) và hợp đồng hiển thị (G4T-68) cảnh báo đúng trang cần kiểm tra lại.
3. **Trích xuất trường hóa đơn có cấu trúc từ chữ PDF/OCR** (số hóa đơn, ký hiệu, MST, tổng tiền): thực hiện ở story riêng sau bước đọc chữ theo trang.
