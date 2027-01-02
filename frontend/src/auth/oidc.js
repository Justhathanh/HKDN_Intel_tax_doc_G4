const API_BASE = (import.meta.env.VITE_API || "http://localhost:8000").replace(/\/+$/, "");

const STORAGE = {
  accessToken: "thtax.access_token",
  refreshToken: "thtax.refresh_token",
  idToken: "thtax.id_token",
  expiresAt: "thtax.expires_at",
  state: "thtax.oidc_state",
  verifier: "thtax.pkce_verifier",
  nonce: "thtax.oidc_nonce",
};

let authConfigPromise;
let refreshPromise;

export async function getAuthConfig() {
  if (!authConfigPromise) {
    authConfigPromise = fetch(`${API_BASE}/auth/config`).then(async (response) => {
      if (!response.ok) throw new Error("Không thể tải cấu hình xác thực.");
      return response.json();
    }).catch((error) => {
      authConfigPromise = null;
      throw error;
    });
  }
  return authConfigPromise;
}

function randomValue(bytes = 32) {
  const data = new Uint8Array(bytes);
  crypto.getRandomValues(data);
  return Array.from(data, (value) => value.toString(16).padStart(2, "0")).join("");
}

function base64Url(bytes) {
  let binary = "";
  bytes.forEach((value) => { binary += String.fromCharCode(value); });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function createCodeChallenge(verifier) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

function decodeJwtPayload(token) {
  try {
    const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(payload));
  } catch {
    return {};
  }
}

function saveTokens(tokens) {
  sessionStorage.setItem(STORAGE.accessToken, tokens.access_token);
  if (tokens.refresh_token) sessionStorage.setItem(STORAGE.refreshToken, tokens.refresh_token);
  if (tokens.id_token) sessionStorage.setItem(STORAGE.idToken, tokens.id_token);
  const payload = decodeJwtPayload(tokens.access_token);
  const expiresAt = payload.exp ? payload.exp * 1000 : Date.now() + (tokens.expires_in || 300) * 1000;
  sessionStorage.setItem(STORAGE.expiresAt, String(expiresAt));
}

export function clearSession() {
  Object.values(STORAGE).forEach((key) => sessionStorage.removeItem(key));
}

export function hasSession() {
  return Boolean(sessionStorage.getItem(STORAGE.accessToken));
}

export function requiresPasswordChange() {
  const token = sessionStorage.getItem(STORAGE.accessToken);
  return token ? decodeJwtPayload(token).password_change_required === true : false;
}

export async function loginWithKeycloak(config) {
  if (!config?.issuer || !config?.client_id) {
    throw new Error("Thiếu thông tin cấu hình đăng nhập Keycloak.");
  }

  const state = randomValue();
  const nonce = randomValue();
  const verifier = randomValue(48);
  const challenge = await createCodeChallenge(verifier);
  const redirectUri = `${window.location.origin}/`;

  sessionStorage.setItem(STORAGE.state, state);
  sessionStorage.setItem(STORAGE.nonce, nonce);
  sessionStorage.setItem(STORAGE.verifier, verifier);

  const authorize = new URL(`${config.issuer.replace(/\/+$/, "")}/protocol/openid-connect/auth`);
  authorize.search = new URLSearchParams({
    client_id: config.client_id,
    redirect_uri: redirectUri,
    response_type: "code",
    scope: "openid profile email",
    state,
    nonce,
    code_challenge: challenge,
    code_challenge_method: "S256",
  }).toString();

  window.location.assign(authorize.toString());
}

export async function completeOidcCallback(config) {
  if (window.location.pathname !== "/") return false;
  const params = new URLSearchParams(window.location.search);
  const error = params.get("error");
  const code = params.get("code");
  if (error) {
    const description = params.get("error_description") || error;
    window.history.replaceState({}, document.title, window.location.pathname);
    clearSession();
    throw new Error(`Đăng nhập Keycloak thất bại: ${description}`);
  }
  if (!code) return false;

  const returnedState = params.get("state");
  const expectedState = sessionStorage.getItem(STORAGE.state);
  const verifier = sessionStorage.getItem(STORAGE.verifier);
  const expectedNonce = sessionStorage.getItem(STORAGE.nonce);
  if (!returnedState || !expectedState || returnedState !== expectedState || !verifier) {
    clearSession();
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error("OIDC state/PKCE không hợp lệ. Vui lòng đăng nhập lại.");
  }

  const issuer = config?.issuer?.replace(/\/+$/, "");
  if (!issuer) throw new Error("Thiếu issuer của Keycloak.");

  const body = new URLSearchParams({
    grant_type: "authorization_code",
    client_id: config.client_id,
    code,
    redirect_uri: `${window.location.origin}/`,
    code_verifier: verifier,
  });

  const response = await fetch(`${issuer}/protocol/openid-connect/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
  const tokens = await response.json();
  if (!response.ok || !tokens.access_token) {
    clearSession();
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error(tokens.error_description || "Không thể đổi authorization code lấy token.");
  }

  const idClaims = tokens.id_token ? decodeJwtPayload(tokens.id_token) : {};
  if (expectedNonce && idClaims.nonce !== expectedNonce) {
    clearSession();
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error("OIDC nonce không hợp lệ. Vui lòng đăng nhập lại.");
  }

  saveTokens(tokens);
  sessionStorage.removeItem(STORAGE.state);
  sessionStorage.removeItem(STORAGE.verifier);
  sessionStorage.removeItem(STORAGE.nonce);
  window.history.replaceState({}, document.title, window.location.pathname);
  return true;
}

export async function loginWithPassword(username, password) {
  const response = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      username: username.trim(),
      password,
    }),
  });

  const result = await response.json().catch(() => ({}));

  if (!response.ok || !result.access_token) {
    throw new Error(
      result.message || "Tên đăng nhập hoặc mật khẩu không chính xác."
    );
  }

  saveTokens(result);
  return result;
}

async function submitPasswordReset(path, body) {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.message || "Không thể xử lý yêu cầu đặt lại mật khẩu.");
  }
  return result;
}

export function requestPasswordReset(username) {
  return submitPasswordReset("/auth/password-reset/requests", { username: username.trim() });
}

export function confirmPasswordReset(username, token, newPassword) {
  return submitPasswordReset("/auth/password-reset/confirm", {
    username: username.trim(),
    token: token.trim(),
    new_password: newPassword,
  });
}

export async function changeTemporaryPassword(newPassword) {
  const token = await getAccessToken();
  if (!token) throw new Error("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");

  const response = await fetch(`${API_BASE}/auth/password/change`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ new_password: newPassword }),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.access_token) {
    throw new Error(result.message || "Không thể đổi mật khẩu.");
  }
  saveTokens(result);
  return result;
}

export async function loginWithDev(userId) {
  const response = await fetch(`${API_BASE}/auth/dev-token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId.trim() }),
  });
  const result = await response.json();
  if (!response.ok || !result.access_token) {
    throw new Error(result.message || "Không thể tạo phiên đăng nhập phát triển.");
  }
  saveTokens(result);
}

export async function getAccessToken(config) {
  const accessToken = sessionStorage.getItem(STORAGE.accessToken);
  if (!accessToken) return null;

  const expiresAt = Number(sessionStorage.getItem(STORAGE.expiresAt) || 0);
  if (expiresAt > Date.now() + 60_000) return accessToken;

  if (refreshPromise) return refreshPromise;

  refreshPromise = (async () => {
    const refreshToken = sessionStorage.getItem(STORAGE.refreshToken);
    if (!refreshToken) {
      clearSession();
      return null;
    }

    const auth = config || await getAuthConfig();
    const issuer = auth?.issuer?.replace(/\/+$/, "");
    if (!issuer || !auth.client_id) {
      clearSession();
      return null;
    }

    const response = await fetch(`${issuer}/protocol/openid-connect/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "refresh_token",
        client_id: auth.client_id,
        refresh_token: refreshToken,
      }),
    });

    const tokens = await response.json();
    if (!response.ok || !tokens.access_token) {
      clearSession();
      return null;
    }
    saveTokens(tokens);
    return tokens.access_token;
  })();

  try {
    return await refreshPromise;
  } finally {
    refreshPromise = null;
  }
}

export async function logout(config) {
  const auth = config || await getAuthConfig().catch(() => null);
  const idToken = sessionStorage.getItem(STORAGE.idToken);
  clearSession();

  if (auth?.issuer && auth?.client_id) {
    const endpoint = new URL(`${auth.issuer.replace(/\/+$/, "")}/protocol/openid-connect/logout`);
    endpoint.search = new URLSearchParams({
      client_id: auth.client_id,
      post_logout_redirect_uri: `${window.location.origin}/`,
      ...(idToken ? { id_token_hint: idToken } : {}),
    }).toString();
    window.location.assign(endpoint.toString());
    return;
  }
  window.location.assign("/");
}
