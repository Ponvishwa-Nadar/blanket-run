import {
  getSession,
  clearSession,
  getPointData,
  addStock,
  markPickedUp,
  cancelClaim,
  confirmReturn,
  syncSizeOptions,
  onDataChanged,
  pluralizeItem,
  createSvgIcon,
  createParcelStub,
  createStampBadge,
  createCallPill,
} from "./api.js";
import { createMap, validLocation } from "./map.js";

const organisationMap = createMap(
  document.getElementById("organisation-map"),
  document.getElementById("map-status")
);
window.addEventListener("blanket-session-cleared", () => organisationMap.destroy());
let renderGeneration = 0;

const subtitleEl = document.getElementById("point-subtitle");
const switchLink = document.getElementById("switch-role-link");
const stockForm = document.getElementById("stock-form");
const stockItem = document.getElementById("stock-item");
const stockSize = document.getElementById("stock-size");
const stockQty = document.getElementById("stock-qty");
const stockList = document.getElementById("stock-list");
const claimsList = document.getElementById("claims-list");
const toastEl = document.getElementById("toast");

const session = getSession();
if (!session || session.role !== "point") {
  window.location.href = "./index.html";
}

let toastTimer = null;
let expiryTimer = null;
const expiryRefreshAttempts = new Set();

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
  const strong = el("strong", "", formatCountdown(remaining));
  strong.style.fontFamily = "var(--mono)";
  target.replaceChildren(
    document.createTextNode("Hold expires in "),
    strong,
    document.createTextNode(". Confirm pickup before it expires.")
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
      syncSizeOptions(stockItem, stockSize);
      void render();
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

async function render() {
  if (!session) return;
  const generation = ++renderGeneration;
  stopExpiryTimer();
  try {
    const data = await getPointData(session.id);
    if (generation !== renderGeneration) return;
    organisationMap.updateMarkers([
      { kind: "point", label: data.point.name, location: data.point.location },
    ]);
    if (validLocation(data.point.location)) {
      organisationMap.fit([[data.point.location.longitude, data.point.location.latitude]]);
    } else {
      document.getElementById("map-status").textContent = "Location unavailable";
    }
    subtitleEl.replaceChildren(
      el("span", "courier-dot"),
      el("span", "", data.point.name)
    );
    const countdowns = [];

    stockList.replaceChildren();
    if (data.lots.length === 0) {
      stockList.appendChild(el("div", "card empty", "No stock at this point yet."));
    } else {
      for (const lot of data.lots) {
        const card = el("article", "parcel-card");
        const layout = el("div", "parcel-layout");
        const itemLabel = lot.item === "blanket" ? "Blankets" : "Jackets";
        layout.appendChild(createParcelStub(lot.item, `${lot.available}×`, itemLabel, lot.size));

        const body = el("div", "parcel-body");
        const top = el("div", "parcel-top");
        const headingWrap = document.createElement("div");
        headingWrap.appendChild(el("span", "waybill-id", `LOT ${lot.id}`));
        headingWrap.appendChild(el("h3", "parcel-title", `${itemLabel} (${lot.size})`));
        top.appendChild(headingWrap);
        top.appendChild(el("span", "stamp-distance", `${lot.available} available`));
        body.appendChild(top);
        body.appendChild(
          el("p", "meta", "Available in bundle for volunteer claim.")
        );

        layout.appendChild(body);
        card.appendChild(layout);
        stockList.appendChild(card);
      }
    }

    claimsList.replaceChildren();
    if (data.claims.length === 0) {
      claimsList.appendChild(el("div", "card empty", "No claims from this point yet."));
    } else {
      for (const c of data.claims) {
        const card = el("article", "parcel-card");
        const layout = el("div", "parcel-layout");
        const stubLabel = c.item === "blanket" ? "Blankets" : "Jackets";
        layout.appendChild(createParcelStub(c.item, `${c.qty}×`, stubLabel, c.size));

        const body = el("div", "parcel-body");
        const top = el("div", "parcel-top");
        const titleWrap = document.createElement("div");
        titleWrap.appendChild(el("span", "waybill-id", `WAYBILL ${c.id}`));
        titleWrap.appendChild(
          el("h3", "parcel-title", `${c.qty} ${pluralizeItem(c.item, c.qty)} → ${c.shelterName}`)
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
        }

        const contact = el("div", "contact-strip");
        const who = el("span", "legend-item");
        who.appendChild(createSvgIcon("user", 16));
        who.appendChild(el("strong", "", c.volunteerName));
        contact.appendChild(who);
        if (c.volunteerPhone) {
          contact.appendChild(createCallPill(c.volunteerPhone));
        }
        body.appendChild(contact);

        if (c.status === "CLAIMED") {
          const actions = el("div", "row-wrap");
          const pickupBtn = el("button", "btn btn-primary", "Mark picked up");
          pickupBtn.type = "button";
          pickupBtn.style.flex = "1";
          pickupBtn.addEventListener("click", async () => {
            try {
              await markPickedUp(c.id);
              showToast("Marked picked up.");
              syncSizeOptions(stockItem, stockSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(stockItem, stockSize);
              await render();
            }
          });

          const releaseBtn = el("button", "btn btn-danger", "Release (no-show)");
          releaseBtn.type = "button";
          releaseBtn.style.flex = "1";
          releaseBtn.addEventListener("click", async () => {
            try {
              await cancelClaim(c.id);
              showToast("Claim released.");
              syncSizeOptions(stockItem, stockSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(stockItem, stockSize);
              await render();
            }
          });

          actions.appendChild(pickupBtn);
          actions.appendChild(releaseBtn);
          body.appendChild(actions);
        }

        if (c.status === "RETURNING") {
          const actions = el("div", "row");
          const confirmBtn = el("button", "btn btn-primary", "Confirm return received");
          confirmBtn.type = "button";
          confirmBtn.style.flex = "1";
          confirmBtn.addEventListener("click", async () => {
            try {
              await confirmReturn(c.id);
              showToast("Return confirmed. Stock restored.");
              syncSizeOptions(stockItem, stockSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });
          actions.appendChild(confirmBtn);
          body.appendChild(actions);
        }

        layout.appendChild(body);
        card.appendChild(layout);
        claimsList.appendChild(card);
      }
    }
    startExpiryCountdowns(countdowns);
  } catch (err) {
    showToast(err.message, "error");
  }
}

stockItem.addEventListener("change", () => {
  syncSizeOptions(stockItem, stockSize);
});

stockForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await addStock(session.id, stockItem.value, stockSize.value, Number(stockQty.value));
    showToast("Stock added.");
    syncSizeOptions(stockItem, stockSize);
    await render();
  } catch (err) {
    showToast(err.message, "error");
  }
});

switchLink.addEventListener("click", () => {
  organisationMap.destroy();
  clearSession();
});

onDataChanged(() => {
  syncSizeOptions(stockItem, stockSize);
  void render();
});

syncSizeOptions(stockItem, stockSize);
void render();
