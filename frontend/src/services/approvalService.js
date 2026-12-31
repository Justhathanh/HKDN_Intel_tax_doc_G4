import { apiRequest } from "./api";

const id = encodeURIComponent;

export function getManagerEngagementStatus(clientId, engagementId) {
  return apiRequest(
    `/clients/${id(clientId)}/engagements/${id(engagementId)}/review-status`
  );
}

export function getApprovalSummary(batchId) {
  return apiRequest(`/batches/${id(batchId)}/approval-summary`);
}

// `request` dựng bằng buildApproval: gồm phiên bản dữ liệu đang xem và lý do override (nếu có).
export function approveDocuments(batchId, request) {
  return apiRequest(`/batches/${id(batchId)}/approve`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function rejectDocuments(batchId, documentIds, reason) {
  return apiRequest(`/batches/${id(batchId)}/reject`, {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, reason: reason.trim() }),
  });
}

export function retryJob(jobId) {
  return apiRequest(`/jobs/${id(jobId)}/retry`, { method: "POST" });
}

export function reprocessDocument(documentId, reason) {
  return apiRequest(`/documents/${id(documentId)}/reprocess`, {
    method: "POST",
    ...(reason ? { body: JSON.stringify({ reason }) } : {}),
  });
}

export function returnDocumentsToRequester(batchId, documentIds, reason, to = "requester") {
  return apiRequest(`/batches/${id(batchId)}/return`, {
    method: "POST",
    body: JSON.stringify({
      document_ids: documentIds,
      to,
      reason: reason.trim(),
    }),
  });
}
