import {
  getSession,
  clearSession,
  getAvailable,
  getMyClaims,
  claimBundle,
  cancelClaim,
  rejectClaim,
  getRerouteOptions,
  getClaimRoute,
  reroute,
  startReturn,
  syncSizeOptions,
  onDataChanged,
  pluralizeItem,
  createSvgIcon,
  createParcelStub,
  createStampBadge,
  createRouteStops,
  formatDateGroupLabel,
} from "./api.js";
import { createMap, validLocation } from "./map.js";

const subtitleEl = document.getElementById("volunteer-subtitle");
const switchLink = document.getElementById("switch-role-link");
const tabAvailable = document.getElementById("tab-available");
const tabPickups = document.getElementById("tab-pickups");
const availCountBadge = document.getElementById("avail-count-badge");
const pickupsCountBadge = document.getElementById("pickups-count-badge");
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
const deliveryMap = createMap(
  document.getElementById("delivery-map"),
  document.getElementById("map-status")
);
window.addEventListener("blanket-session-cleared", () => {
  clearSelectedRoute();
  deliveryMap.destroy();
});

let selectedClaim = null;
let routeGeneration = 0;
let pendingRouteId = null;
let availableGeneration = 0;
let claimsGeneration = 0;
let drawGeneration = 0;

function claimIdentity(c) {
  return JSON.stringify([
    c.id,
    c.needId,
    c.destinationId,
    c.claimVersion,
    c.status,
    c.expiresAt,
    c.pickupLocation,
    c.destinationLocation,
  ]);
}

function updateSelectedRouteButton() {
  for (const btn of pickupsList.querySelectorAll("[data-route-claim-id]")) {
    const isSelected = Boolean(selectedClaim && btn.dataset.routeClaimId === selectedClaim.id);
    btn.classList.toggle("btn-route-active", isSelected);
    btn.textContent = isSelected ? "Viewing route on chart" : "Show route on chart";
    btn.prepend(createSvgIcon("route", 17));
    const card = btn.closest(".parcel-card");
    if (card) card.classList.toggle("is-selected", isSelected);
  }
}

function clearSelectedRoute(message = "") {
  routeGeneration++;
  selectedClaim = null;
  pendingRouteId = null;
  deliveryMap.clearRoute();
  deliveryMap.clearMarkers();
  routeDetails.textContent = message;
  updateSelectedRouteButton();
}

async function selectClaim(c) {
  if (
    pendingRouteId === c.id &&
    selectedClaim &&
    claimIdentity(selectedClaim) === claimIdentity(c)
  ) {
    return;
  }
  clearSelectedRoute("");
  selectedClaim = c;
  updateSelectedRouteButton();
  const generation = routeGeneration;
  if (!validLocation(c.pickupLocation) || !validLocation(c.destinationLocation)) {
    routeDetails.textContent = "Coordinates unavailable; use the addresses on the claim.";
    return;
  }
  deliveryMap.updateMarkers([
    { kind: "point", label: c.pointName, location: c.pickupLocation },
    { kind: "shelter", label: c.shelterName, location: c.destinationLocation },
  ]);
  deliveryMap.resize();
  deliveryMap.fit(
    [c.pickupLocation, c.destinationLocation].map((point) => [point.longitude, point.latitude])
  );
  pendingRouteId = c.id;
  routeDetails.textContent = "Loading pickup-to-shelter route…";
  try {
    const result = await getClaimRoute(c.id);
    if (
      generation !== routeGeneration ||
      !selectedClaim ||
      claimIdentity(selectedClaim) !== claimIdentity(c)
    ) {
      return;
    }
    if (
      result?.claimId !== c.id ||
      result.needId !== c.needId ||
      result.destinationId !== c.destinationId ||
      result.claimVersion !== c.claimVersion ||
      result.geometry?.type !== "LineString" ||
      !Array.isArray(result.geometry.coordinates) ||
      !Number.isFinite(result.distanceMeters) ||
      !Number.isFinite(result.durationSeconds)
    ) {
      throw new Error("Route response no longer matches the claim.");
    }
    deliveryMap.setRoute(result.geometry);
    deliveryMap.fit(result.geometry.coordinates);
    routeDetails.textContent = `Route: ${c.pointName} → ${c.shelterName} · Road distance: ${(result.distanceMeters / 1000).toFixed(1)} km · ~${Math.ceil(result.durationSeconds / 60)} min`;
  } catch {
    if (generation === routeGeneration) {
      routeDetails.textContent =
        "Route unavailable. You can continue using the addresses and claim controls.";
    }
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
    Array.isArray(value.items) &&
    value.items.length > 0 &&
    value.items.every(
      (entry) =>
        entry &&
        typeof entry.lotId === "string" &&
        typeof entry.needId === "string" &&
        Number.isSafeInteger(entry.qty) &&
        entry.qty > 0
    )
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

function bundleActionId(items) {
  const keys = items
    .map((entry) => [entry.lotId, entry.needId])
    .sort((a, b) => `${a[0]}:${a[1]}`.localeCompare(`${b[0]}:${b[1]}`));
  return JSON.stringify(keys);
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
    const result = await claimBundle(request.items, request.idempotencyKey);
    pendingClaimActions.delete(actionId);
    persistPendingClaimActions();
    inFlightClaimActions.delete(actionId);
    showToast(
      result.idempotentReplay
        ? "Existing trip bundle claim confirmed; no duplicate reservation created."
        : "Trip bundle claimed! Check My Delivery Bag."
    );
    syncSizeOptions(availFilterItem, availFilterSize, true);
    await renderAll();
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
    syncSizeOptions(availFilterItem, availFilterSize, true);
    await renderAll();
  }
}

function pendingClaimCard() {
  if (pendingClaimActions.size === 0) return null;

  const card = el("article", "card");
  card.style.gridColumn = "1 / -1";
  card.appendChild(el("h2", "card-title", "Claim requests awaiting confirmation"));
  for (const [actionId, request] of pendingClaimActions) {
    const row = el("div", "row");
    const total = request.items.reduce((sum, entry) => sum + entry.qty, 0);
    const description = el(
      "p",
      "meta",
      `${request.label || `${total} items`} (${request.items.length} lines). Retry with the same request key.`
    );
    description.style.flex = "1";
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
let cachedAvailableBundles = [];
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

function switchTab(nextTab) {
  activeTab = nextTab;
  tabAvailable.classList.toggle("active", nextTab === "available");
  tabPickups.classList.toggle("active", nextTab === "pickups");
  panelAvailable.classList.toggle("hidden", nextTab !== "available");
  panelPickups.classList.toggle("hidden", nextTab !== "pickups");
  if (nextTab === "pickups") {
    deliveryMap.resize();
  }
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

function renderCountdownText(target, remaining) {
  const timerStrong = el("strong", "", formatCountdown(remaining));
  timerStrong.style.fontFamily = "var(--mono)";
  target.replaceChildren(
    document.createTextNode("Hold expires in "),
    timerStrong,
    document.createTextNode(". Pick up parcel at the collection hub before expiry.")
  );
}

function startExpiryCountdowns(countdowns) {
  if (countdowns.length === 0) return;

  function update() {
    let shouldRefresh = false;
    let hasPendingCountdown = false;
    for (const countdown of countdowns) {
      const remaining = countdown.expiresAt - Math.floor(Date.now() / 1000);
      if (remaining <= 0) {
        if (selectedClaim?.id === countdown.claimId) {
          clearSelectedRoute("Reservation expired; select another active claim.");
        }
        countdown.element.textContent = "Reservation deadline reached; refreshing…";
        const key = `${countdown.claimId}:${countdown.expiresAt}`;
        if (!expiryRefreshAttempts.has(key)) {
          expiryRefreshAttempts.add(key);
          shouldRefresh = true;
        }
      } else {
        hasPendingCountdown = true;
        renderCountdownText(countdown.element, remaining);
      }
    }

    if (shouldRefresh) {
      stopExpiryTimer();
      syncSizeOptions(availFilterItem, availFilterSize, true);
      void renderAll();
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

function renderCourierPass() {
  const activeItems = cachedMyClaims
    .filter((c) => ["CLAIMED", "PICKED_UP", "NEEDS_REROUTE", "RETURNING"].includes(c.status))
    .reduce((sum, c) => sum + Number(c.qty || 0), 0);
  subtitleEl.replaceChildren(
    el("span", "courier-dot"),
    el("span", "", `${session.name} · ${activeItems} ${activeItems === 1 ? "item" : "items"} in care`)
  );
}

function drawAvailableCards() {
  availableList.replaceChildren();
  const pendingCard = pendingClaimCard();
  if (pendingCard) availableList.appendChild(pendingCard);

  availCountBadge.textContent = String(cachedAvailableBundles.length);

  const itemFilter = availFilterItem.value;
  const sizeFilter = availFilterSize.value;
  const locationFilter = availFilterLocation.value.trim().toLowerCase();
  const minQty = parseOptionalQty(availFilterMinQty);
  const maxQty = parseOptionalQty(availFilterMaxQty);

  const filtered = cachedAvailableBundles.filter((bundle) => {
    if (itemFilter && !bundle.items.some((entry) => entry.item === itemFilter)) return false;
    if (sizeFilter && !bundle.items.some((entry) => entry.size === sizeFilter)) return false;
    if (minQty !== null && bundle.totalQty < minQty) return false;
    if (maxQty !== null && bundle.totalQty > maxQty) return false;
    return matchesLocationText(
      locationFilter,
      bundle.shelterArea,
      bundle.shelterName,
      bundle.pointName
    );
  });

  if (availSort.value === "distance") {
    filtered.sort((a, b) => {
      const left = Number.isFinite(a.straightLineKm) ? a.straightLineKm : Infinity;
      const right = Number.isFinite(b.straightLineKm) ? b.straightLineKm : Infinity;
      return (
        left - right ||
        a.totalTripsForShelter - b.totalTripsForShelter ||
        a.tripNumber - b.tripNumber
      );
    });
  } else {
    filtered.sort((a, b) => {
      const left = Number.isFinite(a.straightLineKm) ? a.straightLineKm : Infinity;
      const right = Number.isFinite(b.straightLineKm) ? b.straightLineKm : Infinity;
      return (
        a.totalTripsForShelter - b.totalTripsForShelter ||
        a.tripNumber - b.tripNumber ||
        left - right ||
        b.totalQty - a.totalQty
      );
    });
  }

  availFilterCount.textContent =
    cachedAvailableBundles.length === 0
      ? "0 matching trips"
      : `Showing ${filtered.length} of ${cachedAvailableBundles.length} trips`;

  if (filtered.length === 0) {
    const empty = el(
      "div",
      "card empty",
      cachedAvailableBundles.length === 0
        ? "No matching open needs right now."
        : "No trip bundles match your filters."
    );
    availableList.appendChild(empty);
    return;
  }

  for (const bundle of filtered) {
    const card = el("article", "parcel-card");
    const layout = el("div", "parcel-layout");
    const firstItem = bundle.items[0]?.item || "blanket";
    const distinctKinds = new Set(bundle.items.map((entry) => entry.item));
    const stubTitle =
      distinctKinds.size > 1
        ? "Mixed"
        : firstItem === "blanket"
        ? "Blankets"
        : "Jackets";
    const tripBadgeText =
      bundle.totalTripsForShelter === 1
        ? "1 trip"
        : `Trip ${bundle.tripNumber}/${bundle.totalTripsForShelter}`;
    layout.appendChild(
      createParcelStub(firstItem, `${bundle.totalQty}×`, stubTitle, tripBadgeText)
    );

    const body = el("div", "parcel-body");
    const top = el("div", "parcel-top");
    const headingWrap = document.createElement("div");
    headingWrap.appendChild(
      el(
        "span",
        "waybill-id",
        `TRIP ${bundle.tripNumber} OF ${bundle.totalTripsForShelter} · ${bundle.items.length} ${bundle.items.length === 1 ? "line" : "lines"}`
      )
    );
    headingWrap.appendChild(el("h2", "parcel-title", bundle.shelterName));
    top.appendChild(headingWrap);

    const badgeWrap = document.createElement("div");
    badgeWrap.style.display = "flex";
    badgeWrap.style.flexWrap = "wrap";
    badgeWrap.style.gap = "6px";
    badgeWrap.style.justifyContent = "flex-end";
    badgeWrap.appendChild(
      el(
        "span",
        `stamp ${bundle.totalTripsForShelter === 1 ? "stamp-trip-single" : "stamp-trip-multi"}`,
        bundle.totalTripsForShelter === 1
          ? "1 trip fulfills shelter"
          : `Trip ${bundle.tripNumber} of ${bundle.totalTripsForShelter}`
      )
    );
    if (Number.isFinite(bundle.straightLineKm)) {
      badgeWrap.appendChild(
        el("span", "stamp-distance", `${bundle.straightLineKm.toFixed(2)} km apart`)
      );
    }
    top.appendChild(badgeWrap);
    body.appendChild(top);

    body.appendChild(
      createRouteStops([
        {
          label: "Pick up whole bundle at",
          title: bundle.pointName,
          subtitle: `${bundle.totalQty} total items ready`,
          marker: "dot",
        },
        {
          label: "Deliver to shelter",
          title: `${bundle.shelterName} · ${bundle.shelterArea}`,
          subtitle: "Exact address & gate phone unlock on claim",
          marker: "pin",
        },
      ])
    );

    const itemsList = el("div", "bundle-items-list");
    for (const entry of bundle.items) {
      const chip = el("span", "bundle-item-chip");
      chip.appendChild(el("strong", "", `${entry.qty}×`));
      chip.appendChild(
        document.createTextNode(`${entry.item} (${entry.size})`)
      );
      itemsList.appendChild(chip);
    }
    body.appendChild(itemsList);

    const row = el("div", "row");
    const actionId = bundleActionId(bundle.items);
    const pendingAction = pendingClaimActions.get(actionId);
    if (pendingAction) {
      body.appendChild(
        el("p", "meta", "A request for this bundle is awaiting confirmation above.")
      );
      layout.appendChild(body);
      card.appendChild(layout);
      availableList.appendChild(card);
      continue;
    }

    const claimBtn = el(
      "button",
      "btn btn-primary",
      `Claim whole bundle (${bundle.totalQty} ${bundle.totalQty === 1 ? "item" : "items"})`
    );
    claimBtn.type = "button";
    claimBtn.style.flex = "1";
    claimBtn.dataset.claimAction = actionId;
    claimBtn.addEventListener("click", async () => {
      try {
        const request = {
          idempotencyKey: createIdempotencyKey(),
          label: `${bundle.pointName} → ${bundle.shelterName} (${bundle.totalQty} items)`,
          items: bundle.items.map((entry) => ({
            lotId: entry.lotId,
            needId: entry.needId,
            qty: entry.qty,
          })),
        };
        pendingClaimActions.set(actionId, request);
        persistPendingClaimActions();
        await submitClaimRequest(actionId, request, claimBtn);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    row.appendChild(claimBtn);
    body.appendChild(row);
    layout.appendChild(body);
    card.appendChild(layout);
    availableList.appendChild(card);
  }
}

async function renderAvailable() {
  const generation = ++availableGeneration;
  const bundles = await getAvailable({ view: "trips" });
  if (generation !== availableGeneration) return;
  cachedAvailableBundles = bundles;
  drawAvailableCards();
}

function updatePickupsBadge() {
  const activeCount = cachedMyClaims.filter((c) =>
    ["CLAIMED", "PICKED_UP", "NEEDS_REROUTE", "RETURNING"].includes(c.status)
  ).length;
  pickupsCountBadge.textContent = String(activeCount);
}

async function drawPickupsCards() {
  const generation = ++drawGeneration;
  stopExpiryTimer();
  pickupsList.replaceChildren();
  const countdowns = [];
  updatePickupsBadge();
  renderCourierPass();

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

  const sortedClaims = [...filtered].sort((a, b) =>
    (b.createdAt || "").localeCompare(a.createdAt || "")
  );

  let currentGroup = null;
  for (const c of sortedClaims) {
    const isReroute = c.status === "NEEDS_REROUTE";
    const card = el(
      "article",
      `parcel-card${isReroute ? " urgent-reroute" : ""}${selectedClaim?.id === c.id ? " is-selected" : ""}`
    );
    const layout = el("div", "parcel-layout");
    const stubTitle = c.item === "blanket" ? "Blankets" : "Jackets";
    layout.appendChild(createParcelStub(c.item, `${c.qty}×`, stubTitle, c.size));

    const body = el("div", "parcel-body");
    const top = el("div", "parcel-top");
    const titleWrap = document.createElement("div");
    const tripSuffix = c.tripId ? ` · ${c.tripId}` : "";
    titleWrap.appendChild(el("span", "waybill-id", `WAYBILL ${c.id}${tripSuffix}`));
    titleWrap.appendChild(
      el(
        "h2",
        "parcel-title",
        isReroute
          ? `Re-assign ${c.qty} ${pluralizeItem(c.item, c.qty)}`
          : `Deliver ${c.qty} ${pluralizeItem(c.item, c.qty)}`
      )
    );
    top.appendChild(titleWrap);
    top.appendChild(createStampBadge(c.status));
    body.appendChild(top);

    if (c.status === "CLAIMED") {
      const expiresAt = Number(c.expiresAt);
      const alertBox = el("div", "notice notice-amber");
      alertBox.appendChild(createSvgIcon("clock", 17));
      const countdown = el(
        "span",
        "reservation-countdown",
        Number.isSafeInteger(expiresAt)
          ? ""
          : "Reservation expiry unavailable; refresh before pickup."
      );
      alertBox.appendChild(countdown);
      body.appendChild(alertBox);
      if (Number.isSafeInteger(expiresAt)) {
        countdowns.push({ claimId: c.id, expiresAt, element: countdown });
      }
    } else if (c.status === "EXPIRED") {
      const mutedBox = el("div", "notice notice-muted");
      mutedBox.appendChild(createSvgIcon("clock", 17));
      mutedBox.appendChild(
        el("span", "", "Reservation expired; the stock was released.")
      );
      body.appendChild(mutedBox);
    } else if (isReroute) {
      const banner = el("div", "notice notice-crimson");
      banner.appendChild(el("strong", "", "This shelter no longer needs these items"));
      banner.appendChild(
        document.createTextNode(
          `${c.shelterName || "Original shelter"} cancelled or changed its request. Pick a new drop-off or bring the items back.`
        )
      );
      body.appendChild(banner);
    }

    body.appendChild(
      createRouteStops([
        {
          label: "FROM · PICKUP HUB",
          title: c.pointName,
          subtitle: c.pointAddress,
          phone: c.pointPhone,
          marker: "dot",
        },
        isReroute
          ? {
              label: "WAS GOING TO",
              title: c.shelterName,
              subtitle: "Request cancelled",
              cancelled: true,
              marker: "pin",
            }
          : {
              label: "TO · SHELTER DROP-OFF",
              title: c.shelterName,
              subtitle: c.shelterAddress,
              phone: c.shelterPhone,
              marker: "pin",
            },
      ])
    );

    if (["CLAIMED", "PICKED_UP"].includes(c.status)) {
      const safe = el("div", "safeguard-note");
      safe.appendChild(createSvgIcon("shield", 15));
      safe.appendChild(
        el("span", "", "Hand over at the gate or office. Do not photograph residents.")
      );
      body.appendChild(safe);
    }

    if (isReroute) {
      const rerouteWrap = el("div", "reroute-section");
      const options = await getRerouteOptions(c.id);
      if (generation !== drawGeneration) return;
      if (options.length > 0) {
        rerouteWrap.appendChild(
          el("p", "reroute-heading", "Deliver elsewhere (nearest shelters)")
        );
        for (const opt of options) {
          const optRow = el("div", "reroute-option");
          const info = document.createElement("div");
          info.appendChild(el("strong", "", opt.shelterName));
          const distText = Number.isFinite(opt.straightLineKm)
            ? ` · ${opt.straightLineKm.toFixed(2)} km`
            : "";
          info.appendChild(
            el("div", "stop-meta", `${opt.shelterArea} · ${opt.stillNeeded} still needed${distText}`)
          );

          const goBtn = el("button", "btn btn-primary", "Deliver here");
          goBtn.type = "button";
          goBtn.addEventListener("click", async () => {
            try {
              if (selectedClaim?.id === c.id) {
                clearSelectedRoute("Claim is changing; select it again after refresh.");
              }
              await reroute(c.id, opt.needId);
              showToast(`Rerouted to ${opt.shelterName}.`);
              syncSizeOptions(availFilterItem, availFilterSize, true);
              await renderAll();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(availFilterItem, availFilterSize, true);
              await renderAll();
            }
          });

          optRow.appendChild(info);
          optRow.appendChild(goBtn);
          rerouteWrap.appendChild(optRow);
        }
      }

      const returnRow = el("div", "row");
      const returnBtn = el("button", "btn btn-secondary", "Return to collection point");
      returnBtn.type = "button";
      returnBtn.style.flex = "1";
      returnBtn.addEventListener("click", async () => {
        try {
          if (selectedClaim?.id === c.id) {
            clearSelectedRoute("Claim is changing; select it again after refresh.");
          }
          await startReturn(c.id);
          showToast("Marked as returning to collection point.");
          syncSizeOptions(availFilterItem, availFilterSize, true);
          await renderAll();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
      returnRow.appendChild(returnBtn);
      rerouteWrap.appendChild(returnRow);
      body.appendChild(rerouteWrap);
    }

    if (["CLAIMED", "PICKED_UP"].includes(c.status)) {
      const actions = el("div", "row-wrap");
      const isSelected = selectedClaim?.id === c.id;
      const mapButton = el(
        "button",
        `btn btn-secondary${isSelected ? " btn-route-active" : ""}`,
        isSelected ? "Viewing route on chart" : "Show route on chart"
      );
      mapButton.type = "button";
      mapButton.style.flex = "1";
      mapButton.dataset.routeClaimId = c.id;
      mapButton.prepend(createSvgIcon("route", 17));
      mapButton.addEventListener("click", () => {
        void selectClaim(c);
      });
      actions.appendChild(mapButton);

      if (c.status === "CLAIMED") {
        const cancelBtn = el("button", "btn btn-danger", "Release parcel");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", async () => {
          try {
            if (selectedClaim?.id === c.id) {
              clearSelectedRoute("Claim is changing; select it again after refresh.");
            }
            await cancelClaim(c.id);
            showToast("Claim cancelled and stock released.");
            syncSizeOptions(availFilterItem, availFilterSize, true);
            await renderAll();
          } catch (err) {
            showToast(err.message, "error");
            syncSizeOptions(availFilterItem, availFilterSize, true);
            await renderAll();
          }
        });
        actions.appendChild(cancelBtn);
      } else {
        const rejectBtn = el("button", "btn btn-danger", "Reject & return to pickup");
        rejectBtn.type = "button";
        rejectBtn.addEventListener("click", async () => {
          try {
            if (selectedClaim?.id === c.id) {
              clearSelectedRoute("Claim is changing; select it again after refresh.");
            }
            await rejectClaim(c.id);
            showToast("Delivery rejected; returning items to pickup point.");
            syncSizeOptions(availFilterItem, availFilterSize, true);
            await renderAll();
          } catch (err) {
            showToast(err.message, "error");
            syncSizeOptions(availFilterItem, availFilterSize, true);
            await renderAll();
          }
        });
        actions.appendChild(rejectBtn);
      }

      body.appendChild(actions);
    }

    const dateLabel = formatDateGroupLabel(c.createdAt);
    if (dateLabel !== currentGroup) {
      currentGroup = dateLabel;
      pickupsList.appendChild(el("h3", "date-group-heading", dateLabel));
    }
    layout.appendChild(body);
    card.appendChild(layout);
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
    const current = claims.find((c) => c.id === selectedClaim.id);
    if (
      !current ||
      !["CLAIMED", "PICKED_UP"].includes(current.status) ||
      claimIdentity(current) !== claimIdentity(selectedClaim)
    ) {
      clearSelectedRoute("Claim changed. Select an active claim to load a route.");
    }
  }
  await drawPickupsCards();
}

async function renderAll() {
  if (!session) return;
  renderCourierPass();
  try {
    await Promise.all([renderAvailable(), renderPickups()]);
  } catch (err) {
    showToast(err.message, "error");
  }
}

tabAvailable.addEventListener("click", () => switchTab("available"));
tabPickups.addEventListener("click", () => switchTab("pickups"));

for (const input of [
  availFilterItem,
  availFilterSize,
  availFilterLocation,
  availFilterMinQty,
  availFilterMaxQty,
  availSort,
]) {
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

for (const input of [
  pickupFilterStatus,
  pickupFilterItem,
  pickupFilterLocation,
  pickupFilterMinQty,
  pickupFilterMaxQty,
]) {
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
  if (pendingRouteId) {
    clearSelectedRoute("Claim data is refreshing; select it again to load a route.");
  }
  syncSizeOptions(availFilterItem, availFilterSize, true);
  void renderAll();
});

syncSizeOptions(availFilterItem, availFilterSize, true);
void renderAll();
