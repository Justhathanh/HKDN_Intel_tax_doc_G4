// Dựng yêu cầu phê duyệt từ danh sách chờ và lựa chọn của Manager (G4T-112).
import { reasonLabel } from "../Review/workflowLabels.js";

// Duyệt được ngay, hoặc chỉ còn vướng trùng định danh và đã ghi lý do.
export function canApprove(item, overrideReasons) {
  return item.eligible || (item.needs_override && !!overrideReasons[item.document_id]?.trim());
}

export function buildApproval(pending, selectedIds, overrideReasons = {}, note = "") {
  const chosen = pending.filter((item) => selectedIds.includes(item.document_id) && canApprove(item, overrideReasons));
  return {
    document_ids: chosen.map((item) => item.document_id),
    note: note.trim() || null,
    // Manager chỉ duyệt đúng phiên bản dữ liệu đang hiển thị.
    expected_versions: Object.fromEntries(chosen.filter((item) => item.data_version)
      .map((item) => [item.document_id, item.data_version])),
    identity_overrides: chosen.filter((item) => item.needs_override)
      .map((item) => ({ document_id: item.document_id, reason: overrideReasons[item.document_id].trim() })),
  };
}

export function describeExcluded(excluded, pending) {
  const names = new Map(pending.map((item) => [item.document_id, item.file_name]));
  return (excluded || []).map((item) => `${names.get(item.document_id) || item.document_id}: ${reasonLabel(item.reason)}`);
}
