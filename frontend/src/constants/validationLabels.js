import { resolveFieldLabel } from "./fieldLabels.js";

export const VALIDATION_RULE_LABELS = Object.freeze({
  // Field-level validation
  vat_rate_supported: "Thuế suất GTGT ngoài dải hỗ trợ",
  buyer_identity_complete: "Kiểm tra thông tin người mua",
  line_quantity_non_negative: "Kiểm tra số lượng hàng hóa không âm",
  required_present: "Kiểm tra trường bắt buộc",
  no_conflict: "Kiểm tra xung đột giá trị",
  tax_id_format: "Kiểm tra định dạng mã số thuế",
  invoice_number_format: "Kiểm tra định dạng số hóa đơn",
  invoice_series_format: "Kiểm tra định dạng ký hiệu hóa đơn",
  invoice_series_year: "Đối chiếu năm trong ký hiệu hóa đơn",
  issue_date_valid: "Kiểm tra ngày lập hợp lệ",
  issue_date_not_future: "Kiểm tra ngày lập không vượt ngày hiện tại",
  amount_valid: "Kiểm tra số tiền hợp lệ",
  amount_non_negative: "Kiểm tra số tiền không âm",
  confidence_threshold: "Kiểm tra độ tin cậy OCR",

  // Whole-document validation
  required_fields_present: "Kiểm tra các trường bắt buộc",
  no_field_conflicts: "Kiểm tra xung đột trường dữ liệu",
  totals_consistent: "Đối chiếu tổng tiền thanh toán",
  tax_breakdown_consistent: "Đối chiếu tổng tiền thuế theo thuế suất",
  related_invoice_date_not_after_issue: "Đối chiếu ngày hóa đơn liên quan",
  direction_determined: "Xác định chiều giao dịch",
  whole_document_checks: "Kiểm tra toàn chứng từ",

  // OCR and extraction validation
  pdf_text_layer_available: "Kiểm tra lớp văn bản PDF",
  ocr_image_quality: "Chất lượng ảnh / độ tin cậy OCR cần kiểm tra",
  ocr_text_extracted: "Trích xuất văn bản OCR",
  document_type_identified: "Xác định loại chứng từ",
  ocr_field_confidence_thresholds: "Kiểm tra ngưỡng độ tin cậy OCR",

  // Review warnings
  field_needs_review: "Trường dữ liệu cần kiểm tra",
  field_conflict: "Xung đột dữ liệu",
});

export const VALIDATION_STATUS_LABELS = Object.freeze({
  passed: "Đạt",
  failed: "Không đạt",
  warning: "Cảnh báo",
  skipped: "Bỏ qua kiểm tra",
  not_checked: "Chưa kiểm tra",
});

function resolveLabel(value, labels, fallback) {
  if (typeof value !== "string" || !value.trim()) {
    return fallback;
  }

  return Object.prototype.hasOwnProperty.call(labels, value)
    ? labels[value]
    : value;
}

export function resolveValidationLabel(ruleCode) {
  return resolveLabel(
    ruleCode,
    VALIDATION_RULE_LABELS,
    "Quy tắc chưa xác định"
  );
}

export function resolveValidationStatus(status) {
  return resolveLabel(
    status,
    VALIDATION_STATUS_LABELS,
    "Chưa xác định"
  );
}
// Explain the evidence behind a failed rule, without exposing internal JSON keys.
export function describeValidationDetails(item) {
  const d = item?.details || {};
  const parts = [];
  for (const [key, label] of [
    ["missing", "Thiếu trường"],
    ["needs_review_fields", "Cần đối chiếu bản gốc"],
    ["conflicts", "Giá trị mâu thuẫn"],
  ]) {
    if (Array.isArray(d[key]) && d[key].length) {
      parts.push(`${label}: ${d[key].map(resolveFieldLabel).join(", ")}`);
    }
  }
  if (item?.rule_code === "document_type_identified") {
    if (d.document_type === "MIXED") parts.push("Tệp chứa nhiều chứng từ; tách thành từng chứng từ rồi gửi lại.");
    if (d.document_type === "unknown") parts.push("Chưa đủ dấu hiệu nhận diện; kiểm tra bản gốc hoặc yêu cầu xử lý lại.");
  }
  if (d.is_blurry) parts.push("Ảnh mờ; nên gửi bản scan rõ hơn.");
  if (Array.isArray(d.unreadable_pages) && d.unreadable_pages.length) parts.push(`Trang không đọc được: ${d.unreadable_pages.join(", ")}`);
  if (Array.isArray(d.low_confidence_pages) && d.low_confidence_pages.length) parts.push(`Trang OCR độ tin cậy thấp: ${d.low_confidence_pages.join(", ")}`);
  return parts.join("; ");
}
