import { apiRequest, API_BASE, ApiError } from "./api";
import { getAccessToken, clearSession } from "../auth/oidc";

const id = encodeURIComponent;
export const TRIAGE_OPTIONS = [
  ["ACCEPT", "Sẵn sàng tiếp nhận"],
  ["DUPLICATE", "Trùng chứng từ"],
  ["INVALID", "Sai dữ liệu"],
  ["IRRELEVANT", "Không liên quan"],
  ["NEEDS_RESUBMISSION", "Yêu cầu bổ sung / gửi lại"],
];

export function getBatchInspection(batchId) {
  return Promise.all([
    apiRequest(`/batches/${id(batchId)}/manifest`),
    apiRequest(`/batches/${id(batchId)}/review-status`),
  ]).then(([manifest, batch]) => ({ manifest, batch }));
}

export function getInspectionState(documentId) {
  return apiRequest(`/documents/${id(documentId)}/review`);
}

export function getInspectionDocument(documentId) {
  return apiRequest(`/documents/${id(documentId)}`);
}

export function getInspectionJobs(documentId) {
  return apiRequest(`/documents/${id(documentId)}/jobs?job_type=extract`);
}

export function saveTriage(batchId, documentId, decision, reason = "", fieldIssues = []) {
  const cleanReason = reason.trim();
  if (!TRIAGE_OPTIONS.some(([key]) => key === decision)) {
    throw new Error("Chọn quyết định tiếp nhận hợp lệ.");
  }
  if (decision === "INVALID" && (!fieldIssues.length || fieldIssues.some((item) => !item.field_name?.trim() || !item.reason?.trim()))) {
    throw new Error("Chọn trường sai và ghi lý do cho từng trường.");
  }
  if (decision !== "ACCEPT" && decision !== "INVALID" && !cleanReason) {
    throw new Error("Bắt buộc nhập lý do ngoại lệ.");
  }
  if (cleanReason.length > 1000) throw new Error("Lý do tối đa 1000 ký tự.");
  return apiRequest(`/batches/${id(batchId)}/documents/${id(documentId)}/triage`, {
    method: "POST",
    body: JSON.stringify({ decision, reason: cleanReason || null, field_issues: fieldIssues }),
  });
}

export function listReturnedDocuments(offset = 0, limit = 50) {
  return apiRequest(`/review-queues/NEEDS_RESUBMISSION?limit=${limit}&offset=${offset}`);
}

// File gốc là dữ liệu nhị phân; không đưa qua apiRequest (đọc text/JSON).
export async function fetchOriginal(documentId, signal) {
  const token = await getAccessToken();
  if (!token) throw new ApiError("Phiên đăng nhập đã hết hạn.", 401, "unauthenticated");
  const response = await fetch(`${API_BASE}/documents/${id(documentId)}/original`, {
    headers: { Authorization: `Bearer ${token}` }, signal,
  });
  if (!response.ok) {
    if (response.status === 401) clearSession();
    throw new ApiError("Không thể xem file gốc (" + response.status + ").", response.status);
  }
  return response.blob();
}

export function requesterScope(me, batch) {
  if (!batch) return null;
  return (me?.engagements || []).find((scope) =>
    scope.client_id === batch.client_id &&
    scope.engagement_id === batch.engagement_id &&
    scope.roles?.includes("requester") &&
    scope.permissions?.includes("document.triage")
  );
}

export function deleteRejectedSubmission(submissionId) {
  return apiRequest("/submissions/" + id(submissionId), { method: "DELETE" });
}
export function restoreTriage(batchId, documentId) {
  return apiRequest(
    `/batches/${id(batchId)}/documents/${id(documentId)}/triage/restore`,
    { method: "POST" }
  );
}
