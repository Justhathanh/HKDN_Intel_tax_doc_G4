
import { API_BASE, ApiError, apiRequest } from "./api";
import { clearSession, getAccessToken } from "../auth/oidc";

// Ba danh sách nghiệp vụ của Reviewer
export const REVIEW_QUEUES = [
  {
    value: "ALL",
    label: "Tất cả hồ sơ chờ xử lý",
  },
  {
    value: "READY_FOR_REVIEW",
    label: "Sẵn sàng xem xét",
  },
  {
    value: "NEEDS_CORRECTION",
    label: "Cần chỉnh sửa",
  },
  {
    value: "PROCESSING_ERROR",
    label: "Lỗi xử lý",
  },
  {
    value: "DONE",
    label: "Done",
  },
];

// Kết quả kiểm duyệt theo API G4T-98
export const REVIEW_OUTCOMES = {
  REVIEWED: "WAITING_MANAGER_APPROVAL",
  NEEDS_RESUBMISSION: "NEEDS_RESUBMISSION",
  PROCESSING_RETRY: "PROCESSING_RETRY",
  MANUAL_INVESTIGATION: "MANUAL_INVESTIGATION",
};

function buildQuery(params = {}) {
  const query = new URLSearchParams();

  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      query.set(key, String(value));
    }
  });

  return query.toString() ? `?${query.toString()}` : "";
}

// Lấy danh sách chứng từ theo queue
export function getReviewQueue(queue, filters = {}) {
  const path = queue === "ALL" ? "/review-queues" : `/review-queues/${encodeURIComponent(queue)}`;
  return apiRequest(
    `${path}${buildQuery({
      client_id: filters.client_id,
      engagement_id: filters.engagement_id,
      batch_id: filters.batch_id,
      limit: filters.limit ?? 20,
      offset: filters.offset ?? 0,
    })}`
  );
}

// Lấy chi tiết kiểm duyệt
export function getDocumentReview(documentId) {
  return apiRequest(
    `/documents/${encodeURIComponent(documentId)}/review`
  );
}

// Lấy kết quả trích xuất
export function getDocumentExtraction(documentId) {
  return apiRequest(
    `/documents/${encodeURIComponent(documentId)}/extraction`
  );
}

// Tải chứng từ gốc dưới dạng Blob
export async function getDocumentOriginal(documentId, signal) {
  const token = await getAccessToken();

  if (!token) {
    throw new ApiError(
      "Phiên đăng nhập đã hết hạn.",
      401,
      "unauthenticated"
    );
  }

  let response;

  try {
    response = await fetch(
      `${API_BASE}/documents/${encodeURIComponent(documentId)}/original`,
      {
        method: "GET",
        headers: {
          Authorization: `Bearer ${token}`,
        },
        signal,
      }
    );
  } catch (error) {
    if (error.name === "AbortError") throw error;

    throw new ApiError(
      "Không thể tải chứng từ gốc.",
      0,
      "network_error"
    );
  }

  if (!response.ok) {
    if (response.status === 401) clearSession();

    throw new ApiError(
      `Không thể mở chứng từ gốc (${response.status}).`,
      response.status
    );
  }

  return response.blob();
}

// Lưu chỉnh sửa field trên Backend
export function updateReviewField(
  documentId,
  fieldId,
  value,
  reason
) {
  return apiRequest(
    `/documents/${encodeURIComponent(documentId)}/fields/${encodeURIComponent(fieldId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({
        value,
        reason,
      }),
    }
  );
}

// Gửi kết quả kiểm duyệt
export function submitReview(documentId, outcome, note) {
  return apiRequest(
    `/documents/${encodeURIComponent(documentId)}/submit-review`,
    {
      method: "POST",
      body: JSON.stringify({
        outcome,
        note,
      }),
    }
  );
}

// Lấy trạng thái kiểm duyệt của Batch
export function getBatchReviewStatus(batchId) {
  return apiRequest(
    `/batches/${encodeURIComponent(batchId)}/review-status`
  );
}

// Lấy thông tin các job xử lý chứng từ
export function getDocumentJobs(documentId) {
  return apiRequest(
    `/documents/${encodeURIComponent(documentId)}/jobs`
  );
}

export function getEngagementReviewStatus(
  clientId,
  engagementId
) {
  return apiRequest(
    `/clients/${encodeURIComponent(clientId)}/engagements/${encodeURIComponent(engagementId)}/review-status`
  );
}


export function setReviewDoneBulk(documentIds, action) {
  return apiRequest("/review-documents/bulk-state", {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, action }),
  });
}
