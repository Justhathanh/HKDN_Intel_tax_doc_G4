import { API_BASE, ApiError, apiRequest } from "./api";
import { clearSession, getAccessToken } from "../auth/oidc";

export function createExport(batchId, format = "csv", options = {}) {
  return apiRequest("/exports", {
    method: "POST",
    body: JSON.stringify({
      batch_id: batchId,
      format,
      spreadsheet_id: options.spreadsheetId || null,
      sheet_name: options.sheetName || undefined,
    }),
  });
}

export async function downloadExport(exportId, fileName) {
  const token = await getAccessToken();
  if (!token) throw new ApiError("Phiên đăng nhập đã hết hạn.", 401, "unauthenticated");
  let response;
  try {
    response = await fetch(`${API_BASE}/exports/${encodeURIComponent(exportId)}/download`, {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch {
    throw new ApiError("Không thể tải tệp export.", 0, "network_error");
  }
  if (!response.ok) {
    if (response.status === 401) clearSession();
    throw new ApiError(`Tải export thất bại (${response.status}).`, response.status);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = fileName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export async function listExports(batchId) {
  const rows = [];
  let offset = 0;
  let page = [];
  do {
    const params = new URLSearchParams({ limit: "200", offset: String(offset) });
    if (batchId) params.set("batch_id", batchId);
    page = await apiRequest(`/exports?${params.toString()}`);
    rows.push(...page);
    offset += page.length;
  } while (page.length === 200);
  return rows;
}
