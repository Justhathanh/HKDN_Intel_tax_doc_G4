# G4T-56 — Hiển thị kết quả phân loại trên Frontend

## Phạm vi

Hiển thị kết quả phân loại ở màn hình Danh sách chứng từ → Xem hoặc Lịch sử xử lý → Xem (trước khối OCR). Hiển thị 5 loại của PR #40 (G4T-54/55), trạng thái, confidence, reason, target_state và allow_extraction. Giao diện chỉ đọc, không phân loại theo tên file, không tự phê duyệt hay đổi queue.

## Hợp đồng API cần phối hợp Backend

PR #40 có kiểu ClassificationResult, nhưng ở main 263ba1d chưa có trường classification trong DocumentOut hoặc DocumentExtractionOut; PR #40 chỉ thêm classifier và test. Cần tích hợp classifier vào pipeline, lưu kết quả theo document_id và trả qua API đọc đã kiểm soát tenant/RBAC.

Đề xuất Backend trả thuộc tính nullable `classification` trong GET /documents/{document_id}. Ví dụ minh họa cấu trúc (không phải dữ liệu chạy thật):

```json
{
  "document_id": "<document_id>",
  "classification": {
    "document_type": "INVOICE",
    "classification_status": "classified",
    "confidence": 0.95,
    "reason": "Matched keywords",
    "target_state": "needs_review",
    "allow_extraction": true
  }
}
```

- document_type: INVOICE, TAX_NOTICE, TAX_PAYMENT_RECEIPT, UNKNOWN, MIXED.
- classification_status: classified hoặc needs_review.
- confidence: số từ 0 đến 1; reason: string; target_state: string; allow_extraction: boolean.
- null/missing nghĩa là chưa có kết quả qua API; khác UNKNOWN là kết quả thật.
- Ưu tiên document.classification. FE cũng đọc cấu trúc tương tự tại extraction.classification hoặc extraction.run.metadata.classification nếu Backend chọn một trong hai cách. Cần thống nhất một hợp đồng chính thức; không có API mới trong PR FE.
- Với UNKNOWN/MIXED/low confidence, phải truy xuất được kết quả phân loại kể cả khi chưa có Extraction Run.
- Không đánh đồng kết quả phân loại với trạng thái phê duyệt hay kết quả OCR.

## Kiểm thử

Chạy từ frontend: `node --test tests/classification.test.mjs` và `npm.cmd run build` (Windows).

Unit test dùng dữ liệu fixture, không đưa mock vào ứng dụng. Kiểm tra 5 loại, 0%, confidence thấp, dữ liệu thiếu/sai và document_id không khớp.

Khi Backend tích hợp: đăng nhập Reviewer, mở từng chứng từ test, đối chiếu classification trong JSON API và giao diện; kiểm tra UNKNOWN/MIXED thiếu extraction; xác minh tenant isolation; xác minh không có thao tác duyệt hay đổi trạng thái. Không ghi nhận E2E PASS nếu API chưa trả kết quả thật.

## Tích hợp với sprint 4

G4T-56 tách nhánh từ main. Khi G4T-32 và G4T-97 được merge, có thể tái sử dụng ClassificationPanel tại các workspace nếu cần, sau khi thống nhất payload API. Không merge các nhánh phụ thuộc vào PR này chỉ để hiển thị dữ liệu.
