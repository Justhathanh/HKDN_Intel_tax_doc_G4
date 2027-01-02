export const STATUS_LABELS = Object.freeze({
  tax_invoice: "Hóa đơn GTGT", sales_invoice: "Hóa đơn bán hàng",
  adjustment_invoice: "Hóa đơn điều chỉnh", replacement_invoice: "Hóa đơn thay thế",
  state_budget_payment: "Chứng từ nộp NSNN", tax_notice: "Thông báo thuế",
  fee_receipt: "Biên lai phí, lệ phí", pit_withholding: "Chứng từ khấu trừ thuế TNCN",
  unknown: "Chưa xác định",
  ACCEPT: "Sẵn sàng tiếp nhận", DUPLICATE: "Trùng chứng từ",
  INVALID: "Sai dữ liệu / cần phân loại lại", IRRELEVANT: "Không liên quan",
  NEEDS_RESUBMISSION: "Cần bổ sung / gửi lại",
  READY_FOR_REVIEW: "Sẵn sàng xem xét", NEEDS_CORRECTION: "Cần chỉnh sửa",
  PROCESSING_ERROR: "Lỗi xử lý", WAITING_MANAGER_APPROVAL: "Chờ quản lý phê duyệt",
  APPROVED: "Đã phê duyệt", IN_REVIEW: "Đang kiểm tra",
  MANUAL_INVESTIGATION: "Điều tra thủ công", PROCESSING_RETRY: "Chờ xử lý lại",
  passed: "Đạt", failed: "Thất bại", not_checked: "Chưa kiểm tra (không phải thất bại)",
  warning: "Cảnh báo", skipped: "Bỏ qua do thiếu dữ liệu",
  accepted: "Đã nhận", duplicate: "Trùng tệp", rejected: "Không tiếp nhận",
  unsupported_format: "Định dạng file không được hỗ trợ",
  archive_not_supported: "Không hỗ trợ file nén",
  empty_file: "File rỗng",
  unsupported_document: "Không hỗ trợ loại chứng từ này",
  extension_content_mismatch: "Phần mở rộng không khớp nội dung file",
  file_too_large: "File vượt quá dung lượng cho phép",
  xml_unsupported_variant: "XML không thuộc chuẩn hóa đơn HDon hỗ trợ. Vui lòng gửi PDF/ảnh hoặc XML đúng chuẩn.",
  xml_schema_invalid: "XML thiếu thành phần bắt buộc của chuẩn hóa đơn",
  ocr_timeout: "OCR quá thời gian xử lý; thử lại",
  ocr_unavailable: "Dịch vụ OCR tạm thời không sẵn sàng",
  parser_error: "Không đọc được cấu trúc hoặc văn bản; kiểm tra bản gốc",
  unrelated_document: "Tài liệu không thuộc danh mục chứng từ thuế hỗ trợ",
  invalid_document_content: "Nội dung file không hợp lệ hoặc không đúng chuẩn hỗ trợ",
  ownership_mismatch: "Mã số thuế không khớp pháp nhân được phân công",
  received: "Đã nhận", queued: "Đang chờ", running: "Đang xử lý",
  processing: "Đang xử lý", succeeded: "Hoàn tất",
  dead_letter: "Lỗi cuối", needs_ocr: "Cần OCR", quarantined: "Cách ly",
  needs_review: "Cần kiểm tra",
  same_hash_in_client: "Tệp trùng trong phạm vi khách hàng",
  approved: "Đã phê duyệt",
  superseded: "Đã thay thế",
  SUPERSEDED: "Đã thay thế",
  RETURNED: "Đã trả về người rà soát",
  completed: "Hoàn tất",
  classified: "Đã phân loại",
  MIXED: "Nhiều loại chứng từ",
  INVOICE: "Hóa đơn",
  TAX_NOTICE: "Thông báo thuế",
  TAX_PAYMENT_RECEIPT: "Chứng từ nộp thuế",
  UNKNOWN: "Chưa xác định",
  present: "Có dữ liệu",
  missing: "Thiếu dữ liệu",
  not_present: "Không có dữ liệu",
  conflict: "Xung đột dữ liệu",
  corrected: "Đã hiệu chỉnh",
  xml: "Đọc dữ liệu XML",
  pdf_text: "Đọc lớp văn bản PDF",
  ocr: "Nhận dạng ký tự quang học",
  manual: "Nhập thủ công",
});

export function resolveStatusLabel(value, fallback = "Chưa có") {
  if (typeof value !== "string" || !value.trim()) {
    return fallback;
  }

  if (Object.hasOwn(STATUS_LABELS, value)) {
    return STATUS_LABELS[value];
  }

  const upper = value.toUpperCase();
  if (Object.hasOwn(STATUS_LABELS, upper)) {
    return STATUS_LABELS[upper];
  }

  const lower = value.toLowerCase();
  return Object.hasOwn(STATUS_LABELS, lower)
    ? STATUS_LABELS[lower]
    : value;
}
