import {
  getSession,
  clearSession,
  getAvailable,
  getMyClaims,
  claim,
  cancelClaim,
  rejectClaim,
  getRerouteOptions,
  getClaimRoute,
  reroute,
  startReturn,
  syncSizeOptions,
  onDataChanged,
} from "./api.js";
import { createMap, validLocation } from "./map.js";

const subtitleEl = document.getElementById("volunteer-subtitle");
const switchLink = document.getElementById("switch-role-link");
const tabAvailable = document.getElementById("tab-available");
const tabPickups = document.getElementById("tab-pickups");
const panelAvailable = document.getElementById("panel-available");
const panelPickups = document.getElementById("panel-pickups");
const availableList = document.getElementById("available-list");
const pickupsList = document.getElementById("pickups-list");
const availFilterItem = document.getElementById("avail-filter-item");
const availFilterSize = document.getElementById("avail-filter-size");
const availFilterLocation = document.getElementById("avail-filter-location");
const availFilterMinQty = document.getElementById("avail-filter-min-qty");
const availFilterMaxQty = document.getElementById("avail-filter-max-qty");
const availFilterCount = document.getElementById("avail-filter-count");
const availFilterClear = document.getElementById("avail-filter-clear");
const pickupFilterStatus = document.getElementById("pickup-filter-status");
const pickupFilterItem = document.getElementById("pickup-filter-item");
const pickupFilterLocation = document.getElementById("pickup-filter-location");
const pickupFilterMinQty = document.getElementById("pickup-filter-min-qty");
const pickupFilterMaxQty = document.getElementById("pickup-filter-max-qty");
const pickupFilterCount = document.getElementById("pickup-filter-count");
const pickupFilterClear = document.getElementById("pickup-filter-clear");
const toastEl = document.getElementById("toast");
const availSort = document.getElementById("avail-sort");
const routeDetails = document.getElementById("route-details");
const deliveryMap = createMap(document.getElementById("delivery-map"), document.getElementById("map-status"));
window.addEventListener("blanket-session-cleared", () => { clearSelectedRoute(); deliveryMap.destroy(); });
let selectedClaim = null;
let routeGeneration = 0;
let pendingRouteId = null;
let availableGeneration = 0;
let claimsGeneration = 0;
let drawGeneration = 0;

function claimIdentity(claim) {
  return JSON.stringify([claim.id, claim.needId, claim.destinationId, claim.claimVersion, claim.status, claim.expiresAt, claim.pickupLocation, claim.destinationLocation]);
}

function clearSelectedRoute(message = "Select an active claim to view its route.") {
  routeGeneration++;
  selectedClaim = null;
  pendingRouteId = null;
  deliveryMap.clearRoute();
  deliveryMap.clearMarkers();
  routeDetails.textContent = message;
}

async function selectClaim(claim) {
  if (pendingRouteId === claim.id && selectedClaim && claimIdentity(selectedClaim) === claimIdentity(claim)) return;
  clearSelectedRoute("");
  selectedClaim = claim;
  const generation = routeGeneration;
  if (!validLocation(claim.pickupLocation) || !validLocation(claim.destinationLocation)) {
    routeDetails.textContent = "Coordinates unavailable; use the addresses on the claim.";
    return;
  }
  deliveryMap.updateMarkers([{ kind: "point", label: claim.pointName, location: claim.pickupLocation }, { kind: "shelter", label: claim.shelterName, location: claim.destinationLocation }]);
  deliveryMap.resize();
  deliveryMap.fit([claim.pickupLocation, claim.destinationLocation].map((point) => [point.longitude, point.latitude]));
  pendingRouteId = claim.id;
  routeDetails.textContent = "Loading pickup-to-shelter route…";
  try {
    const result = await getClaimRoute(claim.id);
    if (generation !== routeGeneration || !selectedClaim || claimIdentity(selectedClaim) !== claimIdentity(claim)) return;
    if (result?.claimId !== claim.id || result.needId !== claim.needId || result.destinationId !== claim.destinationId || result.claimVersion !== claim.claimVersion || result.geometry?.type !== "LineString" || !Array.isArray(result.geometry.coordinates) || !Number.isFinite(result.distanceMeters) || !Number.isFinite(result.durationSeconds)) throw new Error("Route response no longer matches the claim.");
    deliveryMap.setRoute(result.geometry);
    deliveryMap.fit(result.geometry.coordinates);
    routeDetails.textContent = `Road distance: ${(result.distanceMeters / 1000).toFixed(1)} km · Estimated travel time: ${Math.ceil(result.durationSeconds / 60)} min`;
  } catch {
    if (generation === routeGeneration) routeDetails.textContent = "Route unavailable. You can continue using the addresses and claim controls.";
  } finally {
    if (generation === routeGeneration) pendingRouteId = null;
  }
}

const session = getSession();
if (!session || session.role !== "volunteer") {
  window.location.href = "./index.html";
}

const pendingClaimsStorageKey = `blanket_run_pending_claims_v1:${session?.id || "anonymous"}`;

function isPendingClaim(value) {
  return (
    value &&
    typeof value.idempotencyKey === "string" &&
    /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(value.idempotencyKey) &&
    typeof value.lotId === "string" &&
    typeof value.needId === "string" &&
    Number.isSafeInteger(value.qty) &&
    value.qty > 0
  );
}

function loadPendingClaimActions() {
  try {
    const saved = JSON.parse(
      window.sessionStorage.getItem(pendingClaimsStorageKey) || "[]"
    );
    if (!Array.isArray(saved)) return new Map();
    return new Map(
      saved.filter(
        (entry) =>
          Array.isArray(entry) &&
          entry.length === 2 &&
          typeof entry[0] === "string" &&
          isPendingClaim(entry[1])
      )
    );
  } catch (error) {
    console.warn("Could not restore a pending claim retry.", error);
    return new Map();
  }
}

const pendingClaimActions = loadPendingClaimActions();
const inFlightClaimActions = new Set();

function persistPendingClaimActions() {
  try {
    window.sessionStorage.setItem(
      pendingClaimsStorageKey,
      JSON.stringify([...pendingClaimActions])
    );
  } catch (error) {
    console.warn("Could not persist a pending claim retry.", error);
  }
}

function claimActionId(lotId, needId) {
  return JSON.stringify([lotId, needId]);
}

function createIdempotencyKey() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  if (!window.crypto?.getRandomValues) {
    throw new Error("Secure request IDs are unavailable in this browser.");
  }
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function submitClaimRequest(actionId, request, button) {
  if (inFlightClaimActions.has(actionId)) return;
  inFlightClaimActions.add(actionId);
  button.disabled = true;
  button.textContent = "Claiming…";

  try {
    const result = await claim(
      request.lotId,
      request.needId,
      request.qty,
      request.idempotencyKey
    );
    pendingClaimActions.delete(actionId);
    persistPendingClaimActions();
    inFlightClaimActions.delete(actionId);
    showToast(
      result.idempotentReplay
        ? `Existing claim confirmed (${result.status}); no new reservation was created.`
        : "Claimed! Check My pickups."
    );
    await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
  } catch (err) {
    inFlightClaimActions.delete(actionId);
    if (err.retryable) {
      button.disabled = false;
      button.textContent = "Retry same claim";
      for (const retryButton of panelAvailable.querySelectorAll("[data-claim-action]")) {
        if (retryButton.dataset.claimAction === actionId) {
          retryButton.disabled = false;
          retryButton.textContent = "Retry same claim";
        }
      }
      showToast(
        `${err.message} Retry this same claim to safely check its result.`,
        "error"
      );
      return;
    }

    pendingClaimActions.delete(actionId);
    persistPendingClaimActions();
    showToast(err.message, "error");
    await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
  }
}

function pendingClaimCard() {
  if (pendingClaimActions.size === 0) return null;

  const card = el("article", "card");
  card.appendChild(el("h2", "card-title", "Claim requests awaiting confirmation"));
  for (const [actionId, request] of pendingClaimActions) {
    const row = el("div", "row");
    const description = el(
      "p",
      "meta",
      `${request.qty} items for need ${request.needId}. Retry with the same request key.`
    );
    const button = el(
      "button",
      "btn btn-primary",
      inFlightClaimActions.has(actionId) ? "Claiming…" : "Retry same claim"
    );
    button.type = "button";
    button.disabled = inFlightClaimActions.has(actionId);
    button.dataset.claimAction = actionId;
    button.addEventListener("click", () => {
      void submitClaimRequest(actionId, request, button);
    });
    row.appendChild(description);
    row.appendChild(button);
    card.appendChild(row);
  }
  return card;
}

let activeTab = "available";
let toastTimer = null;
let expiryTimer = null;
const expiryRefreshAttempts = new Set();
let cachedAvailableCards = [];
let cachedMyClaims = [];

function parseOptionalQty(input) {
  const raw = input.value.trim();
  if (!raw) return null;
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? n : null;
}

function matchesLocationText(query, ...fields) {
  if (!query) return true;
  return fields.some((field) => String(field || "").toLowerCase().includes(query));
}

function showToast(message, type = "success") {
  toastEl.textContent = message;
  toastEl.className = `toast show ${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toastEl.className = "toast";
  }, 3000);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function makeStat(label, value) {
  const wrap = el("div", "stat");
  wrap.appendChild(el("span", "meta", label));
  wrap.appendChild(el("strong", "", String(value)));
  return wrap;
}

function switchTab(nextTab) {
  activeTab = nextTab;
  tabAvailable.classList.toggle("active", nextTab === "available");
  tabPickups.classList.toggle("active", nextTab === "pickups");
  panelAvailable.classList.toggle("hidden", nextTab !== "available");
  panelPickups.classList.toggle("hidden", nextTab !== "pickups");
  if (nextTab === "pickups") deliveryMap.resize();
}

function stopExpiryTimer() {
  if (expiryTimer) {
    clearInterval(expiryTimer);
    expiryTimer = null;
  }
}

function formatCountdown(seconds) {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return `${minutes}:${String(remainder).padStart(2, "0")}`;
}

function startExpiryCountdowns(countdowns) {
  if (countdowns.length === 0) return;

  function update() {
    let shouldRefresh = false;
    let hasPendingCountdown = false;
    for (const countdown of countdowns) {
      const remaining = countdown.expiresAt - Math.floor(Date.now() / 1000);
      if (remaining <= 0) {
        if (selectedClaim?.id === countdown.claimId) clearSelectedRoute("Reservation expired; select another active claim.");
        countdown.element.textContent = "Reservation deadline reached; refreshing…";
        const key = `${countdown.claimId}:${countdown.expiresAt}`;
        if (!expiryRefreshAttempts.has(key)) {
          expiryRefreshAttempts.add(key);
          shouldRefresh = true;
        }
      } else {
        hasPendingCountdown = true;
        countdown.element.textContent = `Reservation expires in ${formatCountdown(remaining)}`;
      }
    }

    if (shouldRefresh) {
      stopExpiryTimer();
      void syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
      return false;
    }
    return hasPendingCountdown;
  }

  if (update()) {
    expiryTimer = setInterval(() => {
      if (!update()) stopExpiryTimer();
    }, 1000);
  }
}

function drawAvailableCards() {
  availableList.replaceChildren();
  const pendingCard = pendingClaimCard();
  if (pendingCard) availableList.appendChild(pendingCard);

  const itemFilter = availFilterItem.value;
  const sizeFilter = availFilterSize.value;
  const locationFilter = availFilterLocation.value.trim().toLowerCase();
  const minQty = parseOptionalQty(availFilterMinQty);
  const maxQty = parseOptionalQty(availFilterMaxQty);

  const filtered = cachedAvailableCards.filter((card) => {
    if (itemFilter && card.item !== itemFilter) return false;
    if (sizeFilter && card.size !== sizeFilter) return false;
    if (minQty !== null && card.maxClaim < minQty) return false;
    if (maxQty !== null && card.maxClaim > maxQty) return false;
    return matchesLocationText(
      locationFilter,
      card.shelterArea,
      card.shelterName,
      card.pointName
    );
  });
  if (availSort.value === "distance") filtered.sort((a, b) => {
    const left = Number.isFinite(a.straightLineKm) ? a.straightLineKm : Infinity;
    const right = Number.isFinite(b.straightLineKm) ? b.straightLineKm : Infinity;
    return left - right || String(a.needId).localeCompare(String(b.needId)) || String(a.lotId).localeCompare(String(b.lotId));
  });

  availFilterCount.textContent =
    cachedAvailableCards.length === 0
      ? "0 matching needs"
      : `Showing ${filtered.length} of ${cachedAvailableCards.length}`;

  if (filtered.length === 0) {
    const empty = el(
      "div",
      "card empty",
      cachedAvailableCards.length === 0
        ? "No matching open needs right now."
        : "No available needs match your filters."
    );
    availableList.appendChild(empty);
    return;
  }

  for (const item of filtered) {
    const card = el("article", "card");
    card.appendChild(el("h2", "card-title", item.shelterName));
    card.appendChild(el("p", "meta", `${item.shelterArea} · ${item.item} (${item.size})`));
    card.appendChild(el("p", "meta", `Pickup from: ${item.pointName}`));
    card.appendChild(el("p", "meta", Number.isFinite(item.straightLineKm) ? `Straight-line distance: ${item.straightLineKm.toFixed(2)} km` : "Straight-line distance unavailable"));

    const stats = el("div", "stats-row");
    stats.appendChild(makeStat("Still needed", item.stillNeeded));
    stats.appendChild(makeStat("Available here", item.lotAvailable));
    card.appendChild(stats);

    const row = el("div", "row");
    const qtyInput = document.createElement("input");
    qtyInput.type = "number";
    qtyInput.min = "1";
    qtyInput.max = String(item.maxClaim);
    qtyInput.value = String(item.maxClaim);
    qtyInput.className = "qty-input";
    qtyInput.setAttribute("aria-label", "Claim quantity");
    const actionId = claimActionId(item.lotId, item.needId);
    const pendingAction = pendingClaimActions.get(actionId);
    if (pendingAction) {
      card.appendChild(
        el("p", "meta", "A request for this need is awaiting confirmation above.")
      );
      availableList.appendChild(card);
      continue;
    }

    const claimBtn = el("button", "btn btn-primary", "Claim");
    claimBtn.type = "button";
    claimBtn.style.flex = "1";
    claimBtn.dataset.claimAction = actionId;
    claimBtn.addEventListener("click", async () => {
      try {
        const qty = Number(qtyInput.value);
        const request = {
          idempotencyKey: createIdempotencyKey(),
          lotId: item.lotId,
          needId: item.needId,
          qty,
        };
        pendingClaimActions.set(actionId, request);
        persistPendingClaimActions();
        await submitClaimRequest(actionId, request, claimBtn);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    row.appendChild(qtyInput);
    row.appendChild(claimBtn);
    card.appendChild(row);
    availableList.appendChild(card);
  }
}

async function renderAvailable() {
  const generation = ++availableGeneration;
  const cards = await getAvailable();
  if (generation !== availableGeneration) return;
  cachedAvailableCards = cards;
  drawAvailableCards();
}

async function drawPickupsCards() {
  const generation = ++drawGeneration;
  stopExpiryTimer();
  pickupsList.replaceChildren();
  const countdowns = [];

  const statusFilter = pickupFilterStatus.value;
  const itemFilter = pickupFilterItem.value;
  const locationFilter = pickupFilterLocation.value.trim().toLowerCase();
  const minQty = parseOptionalQty(pickupFilterMinQty);
  const maxQty = parseOptionalQty(pickupFilterMaxQty);

  const filtered = cachedMyClaims.filter((c) => {
    if (statusFilter && c.status !== statusFilter) return false;
    if (itemFilter && c.item !== itemFilter) return false;
    if (minQty !== null && c.qty < minQty) return false;
    if (maxQty !== null && c.qty > maxQty) return false;
    return matchesLocationText(
      locationFilter,
      c.shelterArea,
      c.shelterName,
      c.pointName
    );
  });

  pickupFilterCount.textContent =
    cachedMyClaims.length === 0
      ? "0 claims"
      : `Showing ${filtered.length} of ${cachedMyClaims.length}`;

  if (filtered.length === 0) {
    const empty = el(
      "div",
      "card empty",
      cachedMyClaims.length === 0 ? "No pickups yet" : "No claims match your filters."
    );
    pickupsList.appendChild(empty);
    return;
  }

  for (const c of filtered) {
    const card = el("article", "card");

    const header = el("div", "card-header");
    const titleWrap = document.createElement("div");
    titleWrap.appendChild(el("h2", "card-title", `${c.qty} × ${c.item} (${c.size})`));
    titleWrap.appendChild(el("p", "meta", `${c.pointName} → ${c.shelterName}`));
    header.appendChild(titleWrap);
    header.appendChild(el("span", `badge badge-${c.status}`, c.status.replace("_", " ")));
    card.appendChild(header);
    if (["CLAIMED", "PICKED_UP"].includes(c.status)) {
      const mapButton = el("button", "btn btn-secondary", "View pickup-to-shelter route");
      mapButton.type = "button";
      mapButton.addEventListener("click", () => { void selectClaim(c); });
      card.appendChild(mapButton);
    }

    if (c.status === "CLAIMED") {
      const expiresAt = Number(c.expiresAt);
      const countdown = el(
        "p",
        "meta reservation-countdown",
        Number.isSafeInteger(expiresAt)
          ? ""
          : "Reservation expiry unavailable; refresh before pickup."
      );
      card.appendChild(countdown);
      if (Number.isSafeInteger(expiresAt)) {
        countdowns.push({ claimId: c.id, expiresAt, element: countdown });
      }
    } else if (c.status === "EXPIRED") {
      card.appendChild(el("p", "meta", "Reservation expired; the stock was released."));
    }

    card.appendChild(
      el("p", "meta", `Pickup: ${c.pointAddress} (${c.pointPhone})`)
    );
    card.appendChild(
      el("p", "meta", `Drop: ${c.shelterAddress} (${c.shelterPhone})`)
    );

    if (c.status === "CLAIMED") {
      const actions = el("div", "row");
      const cancelBtn = el("button", "btn btn-danger", "Cancel");
      cancelBtn.type = "button";
      cancelBtn.style.flex = "1";
      cancelBtn.addEventListener("click", async () => {
        try {
          if (selectedClaim?.id === c.id) clearSelectedRoute("Claim is changing; select it again after refresh.");
          await cancelClaim(c.id);
          showToast("Claim cancelled and stock released.");
          await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
        } catch (err) {
          showToast(err.message, "error");
          await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
        }
      });
      actions.appendChild(cancelBtn);
      card.appendChild(actions);
    }

    if (c.status === "PICKED_UP") {
      const actions = el("div", "row");
      const rejectBtn = el("button", "btn btn-danger", "Reject & return to pickup");
      rejectBtn.type = "button";
      rejectBtn.style.flex = "1";
      rejectBtn.addEventListener("click", async () => {
        try {
          if (selectedClaim?.id === c.id) clearSelectedRoute("Claim is changing; select it again after refresh.");
          await rejectClaim(c.id);
          showToast("Delivery rejected; returning items to pickup point.");
          await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
        } catch (err) {
          showToast(err.message, "error");
          await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
        }
      });
      actions.appendChild(rejectBtn);
      card.appendChild(actions);
    }

    if (c.status === "NEEDS_REROUTE") {
      const banner = el("div", "banner-danger");
      banner.appendChild(el("div", "", "This shelter no longer needs these items"));

      const options = await getRerouteOptions(c.id);
      if (generation !== drawGeneration) return;
      if (options.length > 0) {
        banner.appendChild(
          el("p", "meta", "Deliver elsewhere:")
        );
        for (const opt of options) {
          const optRow = el("div", "reroute-option");
          const info = document.createElement("div");
          info.appendChild(el("strong", "", opt.shelterName));
          info.appendChild(el("div", "meta", Number.isFinite(opt.straightLineKm) ? `${opt.straightLineKm.toFixed(2)} km straight-line from original pickup` : "Distance from original pickup unavailable"));
          info.appendChild(
            el("div", "meta", `${opt.shelterArea} · ${opt.stillNeeded} still needed`)
          );

          const goBtn = el("button", "btn btn-primary", "Deliver elsewhere");
          goBtn.type = "button";
          goBtn.addEventListener("click", async () => {
            try {
              if (selectedClaim?.id === c.id) clearSelectedRoute("Claim is changing; select it again after refresh.");
              await reroute(c.id, opt.needId);
              showToast(`Rerouted to ${opt.shelterName}.`);
              await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
            }
          });

          optRow.appendChild(info);
          optRow.appendChild(goBtn);
          banner.appendChild(optRow);
        }
      }

      const returnRow = el("div", "row");
      const returnBtn = el("button", "btn btn-secondary", "Return to collection point");
      returnBtn.type = "button";
      returnBtn.style.flex = "1";
      returnBtn.addEventListener("click", async () => {
        try {
          if (selectedClaim?.id === c.id) clearSelectedRoute("Claim is changing; select it again after refresh.");
          await startReturn(c.id);
          showToast("Marked as returning to collection point.");
          await syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
      returnRow.appendChild(returnBtn);
      banner.appendChild(returnRow);

      card.appendChild(banner);
    }

    pickupsList.appendChild(card);
  }

  startExpiryCountdowns(countdowns);
}

async function renderPickups() {
  const generation = ++claimsGeneration;
  ++drawGeneration;
  const claims = await getMyClaims();
  if (generation !== claimsGeneration) return;
  cachedMyClaims = claims;
  if (selectedClaim) {
    const current = claims.find((claim) => claim.id === selectedClaim.id);
    if (!current || !["CLAIMED", "PICKED_UP"].includes(current.status) || claimIdentity(current) !== claimIdentity(selectedClaim)) clearSelectedRoute("Claim changed. Select an active claim to load a route.");
  }
  await drawPickupsCards();
}

async function renderAll() {
  if (!session) return;
  subtitleEl.textContent = `Signed in as ${session.name}`;
  try {
    await Promise.all([renderAvailable(), renderPickups()]);
  } catch (err) {
    showToast(err.message, "error");
  }
}

tabAvailable.addEventListener("click", () => switchTab("available"));
tabPickups.addEventListener("click", () => switchTab("pickups"));

for (const input of [availFilterItem, availFilterSize, availFilterLocation, availFilterMinQty, availFilterMaxQty, availSort]) {
  input.addEventListener("input", () => {
    if (input === availFilterItem) {
      syncSizeOptions(availFilterItem, availFilterSize, true);
    }
    drawAvailableCards();
  });
}

availFilterClear.addEventListener("click", () => {
  availFilterItem.value = "";
  syncSizeOptions(availFilterItem, availFilterSize, true);
  availFilterSize.value = "";
  availFilterLocation.value = "";
  availFilterMinQty.value = "";
  availFilterMaxQty.value = "";
  availSort.value = "";
  drawAvailableCards();
});

for (const input of [pickupFilterStatus, pickupFilterItem, pickupFilterLocation, pickupFilterMinQty, pickupFilterMaxQty]) {
  input.addEventListener("input", () => {
    void drawPickupsCards();
  });
}

pickupFilterClear.addEventListener("click", () => {
  pickupFilterStatus.value = "";
  pickupFilterItem.value = "";
  pickupFilterLocation.value = "";
  pickupFilterMinQty.value = "";
  pickupFilterMaxQty.value = "";
  void drawPickupsCards();
});

switchLink.addEventListener("click", () => {
  clearSelectedRoute();
  deliveryMap.destroy();
  clearSession();
});

onDataChanged(() => {
  if (pendingRouteId) clearSelectedRoute("Claim data is refreshing; select it again to load a route.");
  syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();
});

syncSizeOptions(availFilterItem, availFilterSize, true);
renderAll();

