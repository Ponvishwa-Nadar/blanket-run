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

export async function claimBundle(items, idempotencyKey) {
  return apiFetch("/claims", {
    method: "POST",
    body: JSON.stringify({ items }),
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

export async function retryDeliveryEta(claimId) {
  return apiFetch(`/claims/${encodeURIComponent(claimId)}/eta/retry`, { method: "POST" });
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

export async function addStockBatch(items) {
  return apiFetch("/stock", {
    method: "POST",
    body: JSON.stringify({ items }),
  });
}

export async function postNeed(_shelterId, item, size, qty) {
  return apiFetch("/needs", {
    method: "POST",
    body: JSON.stringify({ item, size, qty }),
  });
}

export async function postNeedsBatch(items) {
  return apiFetch("/needs", {
    method: "POST",
    body: JSON.stringify({ items }),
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

export function pluralizeItem(item, qty) {
  const count = Number(qty);
  if (count === 1) return item;
  return `${item}s`;
}

function svgNode(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, val] of Object.entries(attrs)) {
    node.setAttribute(key, String(val));
  }
  return node;
}

export function createSvgIcon(kind, size = 20) {
  const svg = svgNode("svg", {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "1.8",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  });
  if (kind === "jacket") {
    svg.appendChild(
      svgNode("path", {
        d: "M16 4l4 2.5-2 4.5-2-1v9a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1v-9l-2 1-2-4.5L8 4a4 4 0 0 0 8 0Z",
      })
    );
  } else if (kind === "blanket") {
    svg.appendChild(svgNode("rect", { x: "4", y: "5", width: "16", height: "14", rx: "3" }));
    svg.appendChild(svgNode("path", { d: "M4 10h16M4 14h16" }));
  } else if (kind === "clock") {
    svg.appendChild(svgNode("circle", { cx: "12", cy: "12", r: "9" }));
    svg.appendChild(svgNode("path", { d: "M12 7v5l3 2" }));
  } else if (kind === "pin") {
    svg.appendChild(
      svgNode("path", {
        d: "M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10Z",
        fill: "currentColor",
        stroke: "none",
      })
    );
    svg.appendChild(svgNode("circle", { cx: "12", cy: "11", r: "2.3", fill: "#fffdf9", stroke: "none" }));
  } else if (kind === "route") {
    svg.appendChild(svgNode("circle", { cx: "6", cy: "18", r: "2.5" }));
    svg.appendChild(svgNode("circle", { cx: "18", cy: "6", r: "2.5" }));
    svg.appendChild(svgNode("path", { d: "M8.5 18H13a3 3 0 0 0 3-3V9a3 3 0 0 0-3-3h-2" }));
  } else if (kind === "user") {
    svg.appendChild(svgNode("circle", { cx: "12", cy: "8", r: "3.5" }));
    svg.appendChild(svgNode("path", { d: "M5 20a7 7 0 0 1 14 0" }));
  } else if (kind === "shield") {
    svg.appendChild(svgNode("path", { d: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" }));
  }
  return svg;
}

export function createParcelStub(item, qtyText, labelText, sizeText) {
  const stub = document.createElement("div");
  stub.className = "parcel-stub";

  const eyelet = document.createElement("span");
  eyelet.className = "tag-eyelet";
  eyelet.setAttribute("aria-hidden", "true");
  stub.appendChild(eyelet);

  const emblem = document.createElement("span");
  emblem.className = "parcel-emblem";
  emblem.setAttribute("aria-hidden", "true");
  emblem.appendChild(createSvgIcon(item, 22));
  stub.appendChild(emblem);

  const qtyWrap = document.createElement("div");
  qtyWrap.className = "stub-qty-wrap";
  const qtyEl = document.createElement("div");
  qtyEl.className = "stub-qty";
  qtyEl.textContent = qtyText;
  const itemEl = document.createElement("div");
  itemEl.className = "stub-item";
  itemEl.textContent = labelText;
  qtyWrap.appendChild(qtyEl);
  qtyWrap.appendChild(itemEl);
  stub.appendChild(qtyWrap);

  const sizeEl = document.createElement("span");
  sizeEl.className = "stub-size";
  sizeEl.textContent = sizeText;
  stub.appendChild(sizeEl);

  return stub;
}

export function createStampBadge(status) {
  const span = document.createElement("span");
  span.className = `stamp stamp-${status}`;
  span.textContent = String(status || "").replaceAll("_", " ");
  return span;
}

export function formatDateGroupLabel(isoString) {
  if (typeof isoString !== "string" || !isoString.trim()) return "Earlier";
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) return "Earlier";

  const dayStart = new Date(parsed.getFullYear(), parsed.getMonth(), parsed.getDate()).getTime();
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const diffDays = Math.round((todayStart - dayStart) / 86_400_000);
  const formatted = parsed.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });

  if (diffDays === 0) return `Today · ${formatted}`;
  if (diffDays === 1) return `Yesterday · ${formatted}`;
  return formatted;
}

export function appendDateGroupedCards(container, items, getDateStr, renderCard) {
  let currentGroup = null;
  for (const item of items) {
    const label = formatDateGroupLabel(getDateStr(item));
    if (label !== currentGroup) {
      currentGroup = label;
      const heading = document.createElement("h3");
      heading.className = "date-group-heading";
      heading.textContent = label;
      container.appendChild(heading);
    }
    container.appendChild(renderCard(item));
  }
}

export function createCallPill(phone) {
  const link = document.createElement("a");
  link.className = "call-pill";
  const cleaned = String(phone || "").replace(/[^+\d]/g, "");
  link.href = cleaned ? `tel:${cleaned}` : "#";
  link.textContent = `Call ${phone}`;
  return link;
}

export function createRouteStops(steps) {
  const root = document.createElement("div");
  root.className = "route-stops";
  for (const step of steps) {
    const row = document.createElement("div");
    row.className = "stop-row";

    const marker = document.createElement("span");
    marker.className = "stop-marker";
    if (step.marker === "pin") {
      const pin = document.createElement("span");
      pin.className = "pin-dest";
      pin.appendChild(createSvgIcon("pin", 16));
      marker.appendChild(pin);
    } else {
      const dot = document.createElement("span");
      dot.className = "dot-origin";
      marker.appendChild(dot);
    }

    const body = document.createElement("div");
    const label = document.createElement("div");
    label.className = "stop-label";
    label.textContent = step.label;
    body.appendChild(label);

    const title = document.createElement("div");
    title.className = step.cancelled ? "stop-name struck" : "stop-name";
    title.textContent = step.title;
    body.appendChild(title);

    if (step.subtitle) {
      const sub = document.createElement("div");
      sub.className = "stop-meta";
      sub.textContent = step.subtitle;
      body.appendChild(sub);
    }
    if (step.phone) {
      body.appendChild(createCallPill(step.phone));
    }

    row.appendChild(marker);
    row.appendChild(body);
    root.appendChild(row);
  }
  return root;
}
