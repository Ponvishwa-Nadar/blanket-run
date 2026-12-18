import { API_URL, WS_URL } from "./config.js";

const SESSION_KEY = "blanket_run_demo_session_v1";
const listeners = new Set();
let socket = null;
let reconnectTimer = null;
let hasConnectedOnce = false;

function makeApiError(message, code, status) {
  const error = new Error(message);
  error.code = code;
  if (Number.isInteger(status)) error.status = status;
  return error;
}

function getApiBaseUrl() {
  if (typeof API_URL !== "string" || !API_URL.trim()) {
    throw makeApiError(
      "The sign-in API URL is not configured. Ask the deployment owner to configure and redeploy the frontend.",
      "API_CONFIG_ERROR"
    );
  }

  let endpoint;
  try {
    endpoint = new URL(API_URL.trim());
  } catch {
    throw makeApiError(
      "The sign-in API URL is invalid. Ask the deployment owner to check the frontend configuration.",
      "API_CONFIG_ERROR"
    );
  }
  if (
    !["http:", "https:"].includes(endpoint.protocol) ||
    !endpoint.hostname ||
    (window.location.protocol === "https:" && endpoint.protocol !== "https:")
  ) {
    throw makeApiError(
      "The sign-in API URL is invalid for this page. Ask the deployment owner to check the frontend configuration.",
      "API_CONFIG_ERROR"
    );
  }
  return API_URL.trim().replace(/\/+$/, "");
}

export function getApiConfigurationError() {
  try {
    getApiBaseUrl();
    return null;
  } catch (error) {
    return error.message;
  }
}

function readAuth() {
  let raw;
  try {
    raw = window.sessionStorage.getItem(SESSION_KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function getSession() {
  const auth = readAuth();
  if (!auth || !auth.user || !auth.token) return null;
  return {
    ...auth.user,
    id: auth.user.entityId,
  };
}

export function clearSession() {
  window.dispatchEvent(new Event("blanket-session-cleared"));
  window.sessionStorage.removeItem(SESSION_KEY);
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (socket) {
    socket.close();
    socket = null;
  }
  hasConnectedOnce = false;
}

async function apiFetch(path, options = {}) {
  const apiBaseUrl = getApiBaseUrl();

  const headers = { ...(options.headers || {}) };
  const auth = readAuth();
  if (auth && auth.token) {
    headers.Authorization = `Bearer ${auth.token}`;
  }
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  let res;
  try {
    res = await fetch(`${apiBaseUrl}${path}`, {
      ...options,
      headers,
    });
  } catch {
    if (path === "/auth/login") {
      const error = makeApiError(
        "The sign-in API could not be reached. Check the API endpoint, network connection, and CORS configuration.",
        "NETWORK_ERROR"
      );
      error.retryable = true;
      throw error;
    }
    const error = new Error("Network request failed. Check your connection and retry.");
    error.retryable = true;
    throw error;
  }

  let data = null;
  let invalidJson = false;
  try {
    data = await res.json();
  } catch {
    invalidJson = true;
  }

  if (res.status === 401 && path !== "/auth/login") {
    clearSession();
    window.location.href = "./index.html";
    throw new Error("Session expired. Please sign in again.");
  }

  if (!res.ok) {
    if (path === "/auth/login") {
      if (res.status === 401) {
        throw makeApiError("Invalid email or password.", "INVALID_CREDENTIALS", res.status);
      }
      if (res.status >= 500) {
        throw makeApiError(
          "The sign-in service is temporarily unavailable. Please try again later.",
          "SERVER_ERROR",
          res.status
        );
      }
      throw makeApiError(
        `The sign-in request could not be completed (HTTP ${res.status}). Check the API Gateway login route and try again.`,
        "LOGIN_REQUEST_FAILED",
        res.status
      );
    }
    const message = (data && data.error) || `Request failed (${res.status})`;
    const error = new Error(message);
    error.status = res.status;
    error.retryable =
      Boolean(data && data.retryable) || res.status === 429 || res.status >= 500;
    throw error;
  }

  if (path === "/auth/login" && invalidJson) {
    throw makeApiError(
      "The sign-in service returned an unreadable response. Contact the deployment owner.",
      "INVALID_AUTH_RESPONSE",
      res.status
    );
  }

  return data;
}

export async function login(email, password) {
  if (typeof email !== "string" || !email.trim() || typeof password !== "string" || !password) {
    throw makeApiError("Enter both your email and password.", "INVALID_CREDENTIALS");
  }

  const data = await apiFetch("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });

  const user = data && data.user;
  if (
    !data ||
    typeof data.token !== "string" ||
    !data.token.trim() ||
    !user ||
    typeof user !== "object" ||
    typeof user.email !== "string" ||
    !user.email ||
    !["volunteer", "point", "shelter"].includes(user.role) ||
    typeof user.entityId !== "string" ||
    !user.entityId ||
    typeof user.name !== "string" ||
    typeof user.phone !== "string"
  ) {
    throw makeApiError(
      "The sign-in service returned an unexpected account response. Contact the deployment owner.",
      "INVALID_AUTH_RESPONSE"
    );
  }

  try {
    window.sessionStorage.setItem(SESSION_KEY, JSON.stringify({ token: data.token, user }));
  } catch {
    throw makeApiError(
      "Your browser could not save the sign-in session. Enable session storage and try again.",
      "SESSION_STORAGE_ERROR"
    );
  }
  return {
    ...user,
    id: user.entityId,
  };
}

function buildQuery(filters) {
  if (!filters || typeof filters !== "object") return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== null && String(value).trim() !== "") {
      params.set(key, String(value).trim());
    }
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

export async function getAvailable(filters) {
  return apiFetch(`/available${buildQuery(filters)}`);
}

export async function getMyClaims(filters) {
  return apiFetch(`/my-claims${buildQuery(filters)}`);
}

export async function getRerouteOptions(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/reroute-options`);
}

export async function getClaimRoute(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/route`);
}

export async function getPointData() {
  return apiFetch("/point");
}

export async function getShelterData() {
  return apiFetch("/shelter");
}

export async function claim(lotId, needId, qty, idempotencyKey) {
  return apiFetch("/claims", {
    method: "POST",
    body: JSON.stringify({ lotId, needId, qty }),
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
  });
}

export async function cancelClaim(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/cancel`, {
    method: "POST",
  });
}

export async function markPickedUp(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/picked-up`, {
    method: "POST",
  });
}

export async function markDelivered(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/delivered`, {
    method: "POST",
  });
}

export async function reroute(claimId, newNeedId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/reroute`, {
    method: "POST",
    body: JSON.stringify({ newNeedId }),
  });
}

export async function startReturn(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/return`, {
    method: "POST",
  });
}

export async function confirmReturn(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/confirm-return`, {
    method: "POST",
  });
}

export async function rejectClaim(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/reject`, {
    method: "POST",
  });
}

export async function addStock(_pointId, item, size, qty) {
  return apiFetch("/stock", {
    method: "POST",
    body: JSON.stringify({ item, size, qty }),
  });
}

export async function postNeed(_shelterId, item, size, qty) {
  return apiFetch("/needs", {
    method: "POST",
    body: JSON.stringify({ item, size, qty }),
  });
}

export async function changeNeedQty(needId, newQty) {
  return apiFetch(`/needs/${encodeURIComponent(needId)}/quantity`, {
    method: "POST",
    body: JSON.stringify({ qty: newQty }),
  });
}

export async function cancelNeed(needId) {
  return apiFetch(`/needs/${encodeURIComponent(needId)}/cancel`, {
    method: "POST",
  });
}

function notifyListeners() {
  listeners.forEach((cb) => cb());
}

function connectSocket() {
  if (socket || listeners.size === 0 || !WS_URL) return;
  const auth = readAuth();
  if (!auth || !auth.token) return;

  const ws = new WebSocket(`${WS_URL}?token=${encodeURIComponent(auth.token)}`);
  socket = ws;

  ws.addEventListener("open", () => {
    if (hasConnectedOnce) {
      // Refetch once on every reconnect to catch missed updates while disconnected.
      notifyListeners();
    }
    hasConnectedOnce = true;
  });

  ws.addEventListener("message", (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg && msg.type === "refresh") {
        notifyListeners();
      }
    } catch {
      // Ignore malformed frames.
    }
  });

  ws.addEventListener("close", () => {
    if (socket === ws) {
      socket = null;
    }
    if (listeners.size > 0 && readAuth()?.token) {
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(connectSocket, 2000);
    }
  });

  ws.addEventListener("error", () => {
    ws.close();
  });
}

export const SIZES_BY_ITEM = {
  blanket: ["one-size"],
  jacket: ["child", "adult-S", "adult-M", "adult-L"],
};

export function syncSizeOptions(itemSelect, sizeSelect, includeAll = false) {
  const selectedItem = itemSelect.value;
  const allowed = selectedItem
    ? (SIZES_BY_ITEM[selectedItem] || [])
    : Object.values(SIZES_BY_ITEM).flat();
  const prev = sizeSelect.value;
  sizeSelect.replaceChildren();
  if (includeAll) {
    const allOpt = document.createElement("option");
    allOpt.value = "";
    allOpt.textContent = "All sizes";
    sizeSelect.appendChild(allOpt);
  }
  for (const size of allowed) {
    const opt = document.createElement("option");
    opt.value = size;
    opt.textContent = size;
    sizeSelect.appendChild(opt);
  }
  if (prev && allowed.includes(prev)) {
    sizeSelect.value = prev;
  } else if (includeAll) {
    sizeSelect.value = "";
  } else if (allowed.length > 0) {
    sizeSelect.value = allowed[0];
  }
}

export function onDataChanged(callback) {
  listeners.add(callback);
  connectSocket();
  return () => {
    listeners.delete(callback);
    if (listeners.size === 0) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
      if (socket) {
        socket.close();
        socket = null;
      }
    }
  };
}
