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
} from "./api.js";
import { createMap, validLocation } from "./map.js";

const organisationMap = createMap(document.getElementById("organisation-map"), document.getElementById("map-status"));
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
        countdown.element.textContent = `Reservation expires in ${formatCountdown(remaining)}`;
      }
    }

    if (shouldRefresh) {
      stopExpiryTimer();
      void syncSizeOptions(stockItem, stockSize);
render();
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
    organisationMap.updateMarkers([{ kind: "point", label: data.point.name, location: data.point.location }]);
    if (validLocation(data.point.location)) organisationMap.fit([[data.point.location.longitude, data.point.location.latitude]]);
    else document.getElementById("map-status").textContent = "Your location is unavailable.";
    subtitleEl.textContent = data.point.name;
    const countdowns = [];

    stockList.replaceChildren();
    if (data.lots.length === 0) {
      stockList.appendChild(el("div", "card empty", "No stock at this point yet."));
    } else {
      for (const lot of data.lots) {
        const card = el("article", "card");
        const row = el("div", "card-header");
        const left = document.createElement("div");
        left.appendChild(el("h3", "card-title", `${lot.item} (${lot.size})`));
        row.appendChild(left);
        row.appendChild(el("strong", "", `${lot.available} available`));
        card.appendChild(row);
        stockList.appendChild(card);
      }
    }

    claimsList.replaceChildren();
    if (data.claims.length === 0) {
      claimsList.appendChild(el("div", "card empty", "No claims from this point yet."));
    } else {
      for (const c of data.claims) {
        const card = el("article", "card");
        const header = el("div", "card-header");
        const left = document.createElement("div");
        left.appendChild(el("h3", "card-title", `${c.volunteerName} (${c.volunteerPhone})`));
        left.appendChild(
          el("p", "meta", `${c.qty} × ${c.item} (${c.size}) → ${c.shelterName}`)
        );
        header.appendChild(left);
        header.appendChild(el("span", `badge badge-${c.status}`, c.status.replace("_", " ")));
        card.appendChild(header);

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

        if (c.status === "CLAIMED") {
          const actions = el("div", "row-wrap");
          const pickupBtn = el("button", "btn btn-primary", "Mark picked up");
          pickupBtn.type = "button";
          pickupBtn.style.flex = "1";
          pickupBtn.addEventListener("click", async () => {
            try {
              await markPickedUp(c.id);
              showToast("Marked picked up.");
              await syncSizeOptions(stockItem, stockSize);
render();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(stockItem, stockSize);
render();
            }
          });

          const releaseBtn = el("button", "btn btn-danger", "Release (no-show)");
          releaseBtn.type = "button";
          releaseBtn.style.flex = "1";
          releaseBtn.addEventListener("click", async () => {
            try {
              await cancelClaim(c.id);
              showToast("Claim released.");
              await syncSizeOptions(stockItem, stockSize);
render();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(stockItem, stockSize);
render();
            }
          });

          actions.appendChild(pickupBtn);
          actions.appendChild(releaseBtn);
          card.appendChild(actions);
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
              await syncSizeOptions(stockItem, stockSize);
render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });
          actions.appendChild(confirmBtn);
          card.appendChild(actions);
        }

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
    await syncSizeOptions(stockItem, stockSize);
render();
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
render();
});

syncSizeOptions(stockItem, stockSize);
render();

