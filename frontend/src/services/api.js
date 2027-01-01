import { clearSession, getAccessToken } from "../auth/oidc";

export const API_BASE = (import.meta.env.VITE_API || "http://localhost:8000").replace(/\/+$/, "");

export class ApiError extends Error {
  constructor(message, status, code = "api_error", payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

export async function apiRequest(path, options = {}) {
  const token = await getAccessToken();
  if (!token) throw new ApiError("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.", 401, "unauthenticated");

  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);

  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body && !isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  } catch {
    throw new ApiError("Không thể kết nối với dịch vụ. Hãy kiểm tra kết nối mạng và thử lại.", 0, "network_error");
  }

  const method = (options.method || "GET").toUpperCase();
  const isSuccessfulMutation = !["GET", "HEAD", "OPTIONS"].includes(method)
    && path !== "/admin/notifications/read-all";
  if (response.status === 204) {
    if (isSuccessfulMutation && typeof window !== "undefined") {
      window.dispatchEvent(new Event("app:mutation-success"));
    }
    return null;
  }
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    if (response.status === 401) clearSession();
    const message = typeof payload === "object" && payload
      ? (payload.message || payload.detail || payload.error_code || "Hệ thống trả về lỗi.")
      : (payload || "Hệ thống trả về lỗi.");
    const code = typeof payload === "object" && payload
      ? (payload.error_code || "api_error")
      : "api_error";
    throw new ApiError(message, response.status, code, payload);
  }
  if (isSuccessfulMutation && typeof window !== "undefined") {
    window.dispatchEvent(new Event("app:mutation-success"));
  }
  return payload;
}
