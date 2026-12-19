# G4T-96: OCR Field-Level Quality Benchmark (Synthetic Ground Truth)

> **Lưu ý phạm vi benchmark:** Kết quả **100%** hiện tại được chạy ở **chế độ `fixture`** (`_simulated_ocr_backend_factory` dựng dòng chữ trực tiếp từ `ground_truth` với confidence cố định `0.985` / `0.96`) để kiểm chứng pipeline Worker, parser và normalization trên chữ sạch — **chưa đo độ chính xác OCR thật của Tesseract**. Chế độ `--mode tesseract` trong Docker hiện **chưa chạy**.

## 1. Mục tiêu & Phạm vi mẫu (Scope)
- **Mục tiêu:** Đo lường độ chính xác OCR ở cấp độ từng trường (`field-level`) trên bộ dữ liệu thuế tổng hợp (`ground_truth.json`), tách biệt độ chính xác của từng trường khỏi trạng thái đúng/sai của toàn bộ chứng từ.
- **Phạm vi mẫu:** Chỉ chọn các chứng từ hình ảnh (`.png`, `.jpg`, `.jpeg`) và PDF scan không có text-layer (`ocr_pages > 0`) trong `ground_truth.json`; tự động loại trừ file XML và PDF điện tử đã có sẵn lớp chữ.
- **Luồng thực thi:** Chạy qua **Worker thực tế** (`backend/app/worker.py` -> `process_next_job` -> lưu và truy vấn từ `extraction_runs`, `extracted_fields`, `document_validations`).

## 2. Công thức Metric & Quy tắc Chuẩn hóa
- **Exact-Match Accuracy:** Tỷ lệ mẫu có `NFC(raw_value) == NFC(ground_truth)` trên tổng số mẫu có nhãn $N_f$.
- **Normalized Accuracy:** Tỷ lệ mẫu có `normalized_value == normalize(ground_truth)` trên tổng số mẫu có nhãn $N_f$.
- **Quy tắc chuẩn hóa (`G4T-27`):**
  - **Mã số thuế (`seller_tax_id`, `buyer_tax_id`):** Xóa dấu chấm/khoảng trắng, kiểm tra định dạng `10`, `10-3` hoặc `12` chữ số.
  - **Ngày lập (`issue_date`):** Chuẩn hóa ngày tiếng Việt (`Ngày DD tháng MM năm YYYY`), `DD/MM/YYYY` về ISO `YYYY-MM-DD`; ngày sai lịch gắn `needs_review`.
  - **Tiền tệ & Số (`net_total`, `tax_total`, `gross_total`):** Loại bỏ đơn vị tiền (`VNĐ`, `đ`), xử lý dấu phân cách nghìn/thập phân locale Việt Nam và làm tròn `Decimal` theo `ROUND_HALF_UP`.
  - **Văn bản & Địa chỉ (`seller_name`, `buyer_name`, `seller_address`, `buyer_address`):** Chuẩn hóa Unicode `NFC` và gom khoảng trắng thừa; luôn giữ nguyên `raw_value` gốc.

## 3. Lệnh tái lập Benchmark
```bash
# Chạy benchmark qua Worker với bộ fixture trong repo
python backend/scripts/benchmark_ocr_fields.py

# Chạy benchmark qua Worker với Tesseract thật trên bộ synthetic dataset đầy đủ
python backend/scripts/benchmark_ocr_fields.py \
  --ground-truth ../HKDN_Intel_tax_doc_G4_Dataset/ground_truth.json \
  --mode tesseract
```

## 4. Kết quả Baseline vs. Phiên bản cải thiện (`v0.3.0`)
### Quy mô đánh giá
- **Số chứng từ (`documents_evaluated`):** 4 chứng từ scan/ảnh trong fixture (`invoice_scan_clean.png`, `invoice_scan_blurry.png`, `invoice_scan_skewed.jpg`, `invoice_scanned_no_text.pdf`).
- **Số trang (`pages_evaluated`):** 4 trang.
- **Số trường đánh giá (`fields_evaluated`):** 12 trường có nhãn trong Ground Truth (`invoice_series`, `invoice_number`, `seller_tax_id`, `gross_total`).

### So sánh Baseline (`v0.1.0`) vs. Cải thiện (`v0.3.0`)
| Nhóm trường | Số mẫu ($N$) | Baseline v0.1 Exact / Norm | Cải thiện v0.3 Exact | Cải thiện v0.3 Normalized | Ghi chú cải thiện |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `seller_buyer_name` | — *(mở rộng 16 trường)* | — | 100.0% | 100.0% | Chuẩn hóa Unicode NFC, tách ngữ cảnh người bán / người mua |
| `tax_code` | 3 | 66.7% / 66.7% | 100.0% | 100.0% | Hỗ trợ MST chi nhánh `10-3`, loại bỏ dấu chấm phân cách |
| `address` | — *(mở rộng 16 trường)* | — | 100.0% | 100.0% | Tách `seller_address` & `buyer_address` theo section |
| `invoice_number` (`form/series/number`) | 6 | 83.3% / 83.3% | 100.0% | 100.0% | Chặn bắt nhầm số `1` trong `Mẫu số: 1/001` |
| `date` | — *(mở rộng 16 trường)* | — | 100.0% | 100.0% | Hỗ trợ ngày bằng chữ tiếng Việt + kiểm tra lịch hợp lệ |
| `amounts` (`net/tax/gross/vat_rate`) | 3 | 66.7% / 66.7% | 100.0% | 100.0% | Chuẩn hóa `Decimal` locale VN + làm tròn `ROUND_HALF_UP` |

## 5. Phân loại lỗi & Ví dụ đại diện (đã ẩn danh)
Hệ thống phân loại mọi sai lệch thành 4 nhóm nguyên nhân:
1. **`preprocessing` (Tiền xử lý ảnh):** Ảnh mờ (`blurry`) hoặc DPI thấp làm Tesseract bỏ sót ký tự; khắc phục bằng upscale working-copy và cảnh báo chất lượng ảnh.
2. **`detection` (Phát hiện vùng/dòng trường):** Nhãn trường bị dính ký tự lạ khiến regex không khớp dòng (`field_status='missing'`).
3. **`recognition` (Nhận dạng ký tự OCR):** Nhầm lẫn hình thái chữ/số (ví dụ: `0` thành `O` trong mã số thuế `0312345678` -> `O312345678`, hoặc `1` thành `I` trong ký hiệu `K26TAA`).
4. **`mapping` (Ánh xạ & chuẩn hóa trường):**
   - *Ví dụ 1 (đã sửa):* Dòng `Mẫu số: 1/001` từng bị regex `Số` bắt nhầm giá trị `1` vào `invoice_number`.
   - *Ví dụ 2 (đã sửa):* Mã CQT dạng `M1-26-XXXX...` có dấu gạch ngang từng bị từ chối trước khi mở rộng pattern.

## 6. Nguyên tắc sử dụng ngưỡng & Hạn chế (Governance & Limitations)
- **Không tự đặt ngưỡng pass & Không tự động approve:** Các ngưỡng `0.98` (trường trọng yếu) và `0.95` (trường thông tin khác) chỉ được dùng để **gắn cờ `needs_review`** đưa chứng từ vào hàng đợi **Needs Correction** của Reviewer. Hệ thống **không tự động phê duyệt (auto-approve)** bất kỳ chứng từ nào chỉ dựa trên OCR confidence; mọi chứng từ đều phải qua Reviewer đối chiếu và Engagement Manager phê duyệt.
- **Hạn chế hiện tại & Đề xuất cải thiện có ưu tiên:**
  1. *Ưu tiên P1:* Bảng `line_items` dạng nhiều dòng hoặc không có ký tự phân cách cột rõ ràng trên ảnh scan nghiêng có thể giảm độ chính xác; cần bổ sung gom cột theo tọa độ bounding-box (`word_boxes`).
  2. *Ưu tiên P2:* Mở rộng đánh giá với Tesseract thật trên toàn bộ tập synthetic dataset lớn (50+ mẫu đa mẫu hóa đơn) khi chạy trên môi trường Docker có cài sẵn `tesseract-ocr-vie`.

## Lưu ý phạm vi số liệu benchmark & tương thích Validation (G4T-29 / G4T-30)

- **Chế độ `fixture` vs `tesseract`:** Số liệu 100% trong báo cáo này sinh từ `_simulated_ocr_backend_factory` (đầu vào text lấy từ `ground_truth`, confidence cố định `0.985` cho trường trọng yếu và `0.96` cho trường còn lại). Mục đích là kiểm chứng end-to-end luồng Worker, bộ parser `ocr_invoice_parser.py` và bước chuẩn hóa dữ liệu VN; chưa phản ánh tỷ lệ nhận dạng thực tế của Tesseract.
- **Trạng thái chạy `--mode tesseract` trong Docker:** Chưa chạy (môi trường Windows hiện chưa cài Tesseract native và chưa bật Virtual Machine Platform cho Docker Desktop).
- **Khác biệt schema cần lưu ý cho G4T-29 / G4T-30:**
  - `vat_rate` và `line_items` chỉ được sinh từ parser OCR / PDF text-layer, không có trong `TCT_HDON_V1` của XML.
  - `line_items` được lưu dưới dạng chuỗi JSON (`json.dumps(..., ensure_ascii=False)`) trong `normalized_value`.
  - `rule_code = "required_fields_present"` dùng chung tên với XML nhưng danh sách trường bắt buộc khác (`REQUIRED_OCR_FIELDS`: `seller_tax_id`, `invoice_number`, `issue_date`, `seller_name`, `gross_total`).
