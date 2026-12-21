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

export function approveDocuments(batchId, documentIds, note = "") {
  return apiRequest(`/batches/${id(batchId)}/approve`, {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, note: note.trim() || null }),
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
