// Nhãn tiếng Việt và hàm hiển thị dùng chung cho màn hình Reviewer và Engagement Manager (G4T-112).
// Chỉ là phần hiển thị: không đổi mã trạng thái, mã quy tắc hay giá trị API trả về.
// Nhãn của từng trường dữ liệu trích xuất thuộc G4T-113, không khai báo ở đây.
import { resolveFieldLabel } from "../../constants/fieldLabels.js";
import { classificationView } from "../DocumentDetail/classification.js";

export const REVIEW_STATUS_LABELS = {
  NONE: "Chưa bắt đầu",
  IN_REVIEW: "Đang kiểm duyệt",
  RETURNED: "Manager trả về",
  WAITING_MANAGER_APPROVAL: "Chờ Manager duyệt",
  NEEDS_RESUBMISSION: "Chờ Requester bổ sung",
  PROCESSING_RETRY: "Chờ xử lý lại",
  MANUAL_INVESTIGATION: "Cần điều tra thủ công",
  APPROVED: "Đã duyệt",
  SUPERSEDED: "Đã bị thay thế",
};

const REASON_LABELS = {
  not_reviewed: "Reviewer chưa gửi duyệt",
  already_approved: "Đã được duyệt trước đó",
  not_in_batch: "Không thuộc lô này",
  validation_blocking: "Còn lỗi chặn",
  validation_warning: "Còn cảnh báo chưa xử lý",
  self_submitted: "Bạn là người gửi hồ sơ này",
  self_reviewed: "Bạn là người kiểm duyệt hồ sơ này",
  stale_version: "Dữ liệu đã đổi so với màn hình đang xem; hãy làm mới",
  version_missing: "Chưa có phiên bản đã kiểm duyệt; cần trả về Reviewer để gửi lại",
  version_mismatch: "Dữ liệu đã đổi sau khi Reviewer gửi; cần trả về Reviewer",
  identity_collision: "Trùng định danh hóa đơn; cần ghi lý do nếu vẫn duyệt",
  processing_error: "Lỗi xử lý",
  document_type_unknown: "Chưa xác định loại chứng từ",
  needs_resubmission: "Chờ Requester bổ sung",
  manual_investigation: "Cần điều tra thủ công",
  processing_retry: "Reviewer yêu cầu xử lý lại",
  superseded: "Đã bị thay bằng hồ sơ khác",
  triage_duplicate: "Requester đánh dấu trùng",
  triage_irrelevant: "Requester đánh dấu không liên quan",
  triage_needs_resubmission: "Requester sẽ gửi lại",
};

const NOTE_LABELS = {
  __manager_note__: "Ghi chú của Manager",
  __review_note__: "Ghi chú của Reviewer",
  __requester_note__: "Ghi chú của Requester",
  __identity_override__: "Duyệt dù trùng định danh hóa đơn",
};

const lookup = (labels, code) =>
  typeof code === "string" && Object.hasOwn(labels, code) ? labels[code] : code || "—";

// Admin làm thay Reviewer / Manager khi có sự cố: API bắt buộc lý do và ghi audit `admin_intervention`.
export const isAdminIntervention = (me) => !!me?.system_roles?.includes("administrator");
export const ADMIN_NOTICE =
  "Bạn đang can thiệp bằng quyền Quản trị viên. Mỗi thao tác cần ghi lý do và được lưu vào Audit Log.";

export const reviewStatusLabel = (code) => lookup(REVIEW_STATUS_LABELS, code);
export const reasonLabel = (code) => lookup(REASON_LABELS, code);
export const isNote = (change) => Object.hasOwn(NOTE_LABELS, change.field_name);
export const changeLabel = (change) => isNote(change) ? lookup(NOTE_LABELS, change.field_name) : resolveFieldLabel(change.field_name);
export const documentTypeLabel = (code) =>
  classificationView({ document_type: code, metadataOnly: true }).type || code || "—";

export function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("vi-VN");
}

export function collisionText(item) {
  if (!item.document_id) {
    return "Một chứng từ khác của khách hàng này, ngoài phạm vi bạn được xem.";
  }
  const amount = item.same_amount == null ? "chưa so được tổng tiền"
    : item.same_amount ? "cùng tổng tiền" : "khác tổng tiền";
  return `${item.file_name} · ${reviewStatusLabel(item.review_status || "NONE")} · ${amount}`;
}

// Giữ giá trị đang chọn trong danh sách, kể cả khi queue mới không còn hồ sơ nào mang giá trị đó.
export function withCurrent(options, current) {
  return !current || options.includes(current) ? options : [...options, current].sort();
}
