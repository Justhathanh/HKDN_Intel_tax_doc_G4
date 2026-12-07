# G4T-62 – ST08 Đọc lớp chữ PDF & Tích hợp OCR (G4T-90)

Căn cứ RFP: **EXT 02** "Extract digital PDF text when reliable; use OCR for scanned pages and image regions",
**EXT 05** (mỗi giá trị giữ trang hoặc XML path), **ING 04** (giữ nguyên bản gốc), **SEC 04** (không lộ nội dung).

## 1. Đã làm

| Thành phần | File |
|---|---|
| Bộ đọc lớp chữ theo trang | `backend/app/pdf_text.py` (`pdf-text-layer` 0.1.0, dùng `pypdf` đã có sẵn) |
| Bộ xử lý OCR cho trang scan & ảnh | `backend/app/ocr_handler.py` (`tesseract-ocr` 0.1.0, dùng `pypdfium2==4.30.0` và `pytesseract==0.3.13`) |
| Gắn vào worker | `backend/app/extraction.py`: `extract_processor` rẽ nhánh `application/pdf` và `image/*` (`JPG`/`PNG`) |
| Mã lỗi mới | `pdf_encrypted`, `pdf_unreadable` (không thử lại); `ocr_timeout`, `ocr_unavailable` (có thử lại) trong `SAFE_ERRORS` |
| Đánh giá trên dataset | `backend/scripts/evaluate_pdf_text_layer.py` |
| Test | `backend/tests/test_pdf_text_layer.py`, `backend/tests/test_ocr_integration.py` |

Không thêm bảng hay migration: dùng `extraction_runs`, `extracted_fields` (`extraction_method = 'pdf_text'` hoặc `'ocr'` đã có sẵn
trong ràng buộc của schema) và `document_validations`.

## 2. Đối chiếu Acceptance Criteria

| AC | Cách đáp ứng | Test |
|---|---|---|
| Trích xuất text theo từng trang | Mỗi trang một dòng `extracted_fields` (`field_name = page_text`), `source_anchor.page_number` bắt đầu từ 1 | `test_multi_page_pdf_keeps_page_numbers`, `test_worker_saves_each_page_of_multi_page_pdf` |
| Không gọi OCR nếu có text layer | Trang có chữ đọc được thì dùng luôn, `needs_ocr = false`; chỉ trang thiếu chữ vào `ocr_pages` | `test_digital_invoice_text_is_read_per_page_without_ocr`, `test_only_pages_without_text_go_to_ocr`, `test_digital_pdf_skips_ocr_and_keeps_pdf_text_method` |
| PDF không có text layer & ảnh scan (tắt/bật OCR) | Khi tắt OCR (`OCR_ENABLED=0`): PDF scan giữ `extraction_runs.status = needs_ocr`, trang có `field_status = missing`, giá trị `NULL`; ảnh trả về `unsupported_document`. Khi bật OCR (`OCR_ENABLED=1` trong Docker): trang scan và ảnh chạy qua Tesseract (`extraction_method = 'ocr'`), lưu kèm `confidence` và `page_number` | `test_scanned_pdf_is_marked_for_ocr_not_empty_success`, `test_worker_marks_scanned_pdf_for_ocr`, `test_mixed_pdf_uses_pdf_text_and_ocr_by_page`, `test_real_tesseract_ocr_on_official_dataset` |
| Kết quả liên kết document_id/job_id, giữ page_number | `extraction_runs` có `document_id` + `job_id`; trang nằm trong `source_anchor`; validation ghi `job_id` + `extraction_run_id` | `test_worker_saves_digital_pdf_text_by_page`, `test_image_ocr_succeeds_and_saves_extracted_field` |
| File lỗi trả lỗi truy vết được; file gốc không đổi | Lỗi trả mã cố định + `extraction_runs` trạng thái `failed` có `error_code`; bộ đọc và OCR chỉ xử lý trên bản sao trong RAM, đọc lại bản gốc vẫn khớp SHA-256 | `test_unreadable_pdfs_return_fixed_codes`, `test_unreadable_pdf_fails_with_traceable_run`, `test_ocr_transient_error_and_budget_timeout_trigger_retry` |

## 3. Quy tắc "trang có chữ" & ngưỡng chất lượng OCR

- Chuẩn hóa Unicode NFC và gộp khoảng trắng thừa; giữ nguyên dấu tiếng Việt và số 0 đầu. Bản gốc pypdf/Tesseract trả về
  được lưu ở `raw_value`, bản chuẩn hóa ở `normalized_value`.
- Trang PDF có ít hơn **20** ký tự không phải khoảng trắng → `no_text_layer` (PDF scan đôi khi chỉ có số trang).
- Trang PDF có hơn **5%** ký tự thay thế U+FFFD → `unreadable_text` (font không ánh xạ được Unicode) → chuyển sang OCR.
- `outcome` = `parsed` khi mọi trang có chữ; `needs_ocr` khi có trang thiếu chữ và chưa bật OCR; `partial_ocr` khi có trang không đọc được sau OCR hoặc độ tin cậy thấp (hợp đồng G4T-68 mục 7).
- Khi bật OCR (`OCR_ENABLED=1`), `ExtractionRun.status` hỗ trợ thêm trạng thái **`needs_review`** nếu có trang không đọc được chữ hoặc `confidence` thấp hơn ngưỡng cấu hình `OCR_LOW_CONFIDENCE_THRESHOLD` (mặc định `0.60`, chốt ngưỡng theo trường với G4T-96). Danh sách trang cần kiểm tra lại được ghi vào `unreadable_pages` và `low_confidence_pages` trong `metadata_json`.
- Tổng thời gian OCR cho mỗi tài liệu giới hạn bởi `OCR_MAX_DOCUMENT_SECONDS` (mặc định `480` giây < `10` phút lease của job `extract`), quá hạn sẽ dừng và trả `ocr_timeout` để worker retry an toàn.

## 4. Kết quả trên dataset chính thức G4T-42

Nhãn so sánh không do người viết bộ đọc tự đặt: định tuyến lấy từ `mixed_pack/manifest.json` (`PDF_TEXT` /
`PDF_SCAN`, áp cho file trùng SHA-256 trong `pdf/`), số trang lấy từ `total_pages`, giá trị lấy từ `fields`
của `ground_truth.json`.

| Chỉ số | Kết quả |
|---|---|
| Định tuyến chữ / OCR đúng | 5/5 |
| Số trang đúng | 1/1 (chỉ `mixed_documents_multi_page.pdf` có `total_pages`) |
| Giá trị ground truth tìm thấy trong chữ đọc được | 16/16 |

`mixed_documents_multi_page.pdf` không có nhãn `PDF_TEXT`/`PDF_SCAN` nên không tính vào định tuyến.
Đây là kiểm tra **đọc chữ & OCR**, chưa phải trích xuất trường hóa đơn có cấu trúc từ PDF/ảnh; không dùng làm KPI độ chính xác trường.

Chạy lại:

```bash
cd backend
python -m scripts.evaluate_pdf_text_layer
pytest -q tests/test_pdf_text_layer.py tests/test_ocr_integration.py
```

## 5. Ngoài phạm vi / cần chốt

1. **Trạng thái job khi `needs_ocr`** *(đã xử lý ở G4T-90)*: Đã tích hợp OCR trực tiếp vào worker (`OCR_ENABLED=1` trong Docker) kèm trạng thái `needs_review` và metadata `unreadable_pages` / `low_confidence_pages` để giao diện (G4T-64 / G4T-68) hiển thị cảnh báo chính xác từng trang.
2. **Trích xuất trường hóa đơn từ chữ PDF/OCR** (số, ký hiệu, MST, tiền): chưa làm trong G4T-62 / G4T-90; cần story riêng.
3. **API đọc kết quả theo trang** cho giao diện: chưa có; có thể bổ sung khi G4T-64 cần.
