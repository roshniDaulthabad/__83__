// In-memory auth session helpers (never stores access or refresh tokens in localStorage/sessionStorage).

export const API_BASE = import.meta.env.VITE_API_BASE || "";

export function readCookie(name) {
  const prefix = `${name}=`;
  const parts = document.cookie ? document.cookie.split(";") : [];
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return "";
}

export async function refreshSessionRequest(inMemoryCsrf = "") {
  const csrf = inMemoryCsrf || readCookie("aaroh_csrf_token");
  if (!csrf) {
    throw new Error("No active session.");
  }
  const resp = await fetch(`${API_BASE}/api/auth/refresh`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrf,
    },
  });
  const data = await resp.json();
  if (!resp.ok || !data?.success) {
    throw new Error(data?.error || "Session refresh failed.");
  }
  return data;
}

export async function authorizedFetch(path, options = {}, session, callbacks) {
  const makeRequest = (token) => {
    const headers = {
      ...(options.headers || {}),
    };
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    return fetch(`${API_BASE}${path}`, {
      ...options,
      credentials: "include",
      headers,
    });
  };

  let resp = await makeRequest(session?.accessToken);

  if (resp.status === 401 && session?.accessToken) {
    try {
      const refreshed = await refreshSessionRequest(session?.csrfToken || "");
      callbacks?.onTokenRefreshed?.(refreshed);
      resp = await makeRequest(refreshed.access_token);
    } catch (refreshErr) {
      callbacks?.onSessionExpired?.(
        refreshErr?.message || "Your session expired. Please sign in again."
      );
      throw refreshErr;
    }
  }

  return resp;
}

export async function authorizedJson(path, options = {}, session, callbacks) {
  const headers = {
    ...(typeof options.body === "string" ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
  };
  const resp = await authorizedFetch(path, { ...options, headers }, session, callbacks);
  const data = await resp.json();
  if (!resp.ok || !data?.success) {
    throw new Error(data?.error || `HTTP ${resp.status}`);
  }
  return data;
}
