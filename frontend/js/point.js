import {
  getSession,
  clearSession,
  getPointData,
  addStock,
  addStockBatch,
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
  appendDateGroupedCards,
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
const stockAddCartBtn = document.getElementById("stock-add-cart-btn");
const stockSubmitBtn = document.getElementById("stock-submit-btn");
const stockCartList = document.getElementById("stock-cart-list");
const tabStock = document.getElementById("tab-stock");
const tabClaims = document.getElementById("tab-claims");
const stockCountBadge = document.getElementById("stock-count-badge");
const claimsCountBadge = document.getElementById("claims-count-badge");
const panelStock = document.getElementById("panel-stock");
const panelClaims = document.getElementById("panel-claims");
const stockList = document.getElementById("stock-list");
const claimsList = document.getElementById("claims-list");
const otherPointsList = document.getElementById("other-points-list");
const toastEl = document.getElementById("toast");

function setActiveTab(tab) {
  const showStock = tab === "stock";
  tabStock.classList.toggle("active", showStock);
  tabClaims.classList.toggle("active", !showStock);
  panelStock.classList.toggle("hidden", !showStock);
  panelClaims.classList.toggle("hidden", showStock);
}

tabStock.addEventListener("click", () => setActiveTab("stock"));
tabClaims.addEventListener("click", () => setActiveTab("claims"));

const session = getSession();
if (!session || session.role !== "point") {
  window.location.href = "./index.html";
}

let toastTimer = null;
let expiryTimer = null;
const expiryRefreshAttempts = new Set();
let stockCart = [];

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

function renderStockCart() {
  stockCartList.replaceChildren();
  stockSubmitBtn.textContent =
    stockCart.length > 0
      ? `Submit all (${stockCart.length} ${stockCart.length === 1 ? "line" : "lines"})`
      : "Add stock";

  for (let i = 0; i < stockCart.length; i += 1) {
    const entry = stockCart[i];
    const row = el("div", "cart-row");
    const label = document.createElement("span");
    label.appendChild(el("strong", "", `${entry.qty}× `));
    label.appendChild(
      document.createTextNode(`${entry.item} (${entry.size})`)
    );
    const removeBtn = el("button", "btn btn-danger cart-remove-btn", "Remove");
    removeBtn.type = "button";
    removeBtn.addEventListener("click", () => {
      stockCart.splice(i, 1);
      renderStockCart();
    });
    row.appendChild(label);
    row.appendChild(removeBtn);
    stockCartList.appendChild(row);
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

    const ownStockLines =
      data.lots.length > 0
        ? data.lots.map((l) => `${l.available}× ${l.item} (${l.size})`)
        : ["No available stock"];
    const markers = [
      {
        kind: "point",
        label: `${data.point.name} (Your hub)`,
        location: data.point.location,
        details: ownStockLines,
      },
    ];
    const otherPoints = Array.isArray(data.otherPoints) ? data.otherPoints : [];
    for (const other of otherPoints) {
      const otherLines =
        Array.isArray(other.lots) && other.lots.length > 0
          ? other.lots.map((l) => `${l.available}× ${l.item} (${l.size})`)
          : ["No available stock"];
      markers.push({
        kind: "other-point",
        label: other.name,
        location: other.location,
        details: otherLines,
      });
    }
    organisationMap.updateMarkers(markers);
    const validCoords = markers
      .filter((m) => validLocation(m.location))
      .map((m) => [m.location.longitude, m.location.latitude]);
    if (validCoords.length > 0) {
      organisationMap.fit(validCoords);
    } else {
      document.getElementById("map-status").textContent = "Location unavailable";
    }

    subtitleEl.replaceChildren(
      el("span", "courier-dot"),
      el("span", "", data.point.name)
    );
    const countdowns = [];

    const totalUnits = data.lots.reduce((sum, lot) => sum + Number(lot.available || 0), 0);
    stockCountBadge.textContent = String(data.lots.length);
    claimsCountBadge.textContent = String(data.claims.length);

    stockList.replaceChildren();
    if (data.lots.length === 0) {
      stockList.appendChild(el("div", "card empty", "No stock at this point yet."));
    } else {
      const sortedLots = [...data.lots].sort(
        (a, b) => a.item.localeCompare(b.item) || a.size.localeCompare(b.size)
      );
      const inventoryCard = el("article", "card inventory-card");
      const invHeader = el("div", "inventory-header");
      invHeader.appendChild(el("h3", "card-title", "Inventory"));
      invHeader.appendChild(
        el(
          "span",
          "meta",
          `${totalUnits} ${totalUnits === 1 ? "unit" : "units"} across ${sortedLots.length} ${sortedLots.length === 1 ? "line" : "lines"}`
        )
      );
      inventoryCard.appendChild(invHeader);

      for (const lot of sortedLots) {
        const row = el("div", "inventory-row");
        const left = el("div", "inventory-item");
        const iconWrap = el("span", "inventory-item-icon");
        iconWrap.appendChild(createSvgIcon(lot.item === "blanket" ? "blanket" : "jacket", 18));
        left.appendChild(iconWrap);
        const itemLabel = lot.item === "blanket" ? "Blankets" : "Jackets";
        const textWrap = document.createElement("div");
        textWrap.appendChild(el("div", "inventory-item-title", `${itemLabel} (${lot.size})`));
        left.appendChild(textWrap);
        row.appendChild(left);
        row.appendChild(el("span", "inventory-qty-pill", `${lot.available} available`));
        inventoryCard.appendChild(row);
      }
      stockList.appendChild(inventoryCard);
    }

    claimsList.replaceChildren();
    if (data.claims.length === 0) {
      claimsList.appendChild(el("div", "card empty", "No claims from this point yet."));
    } else {
      const sortedClaims = [...data.claims].sort((a, b) =>
        (b.createdAt || "").localeCompare(a.createdAt || "")
      );
      appendDateGroupedCards(claimsList, sortedClaims, (c) => c.createdAt, (c) => {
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
        return card;
      });
    }

    if (otherPointsList) {
      otherPointsList.replaceChildren();
      if (otherPoints.length === 0) {
        otherPointsList.appendChild(
          el("div", "card empty", "No other collection points found.")
        );
      } else {
        for (const other of otherPoints) {
          const card = el("article", "card");
          const header = el("div", "parcel-top");
          const left = document.createElement("div");
          left.appendChild(el("span", "waybill-id", `HUB ${other.id}`));
          left.appendChild(el("h3", "card-title", other.name));
          header.appendChild(left);
          header.appendChild(
            el(
              "span",
              validLocation(other.location) ? "stamp stamp-OPEN" : "stamp stamp-RELEASED",
              validLocation(other.location) ? "On map" : "No coordinates"
            )
          );
          card.appendChild(header);

          if (!Array.isArray(other.lots) || other.lots.length === 0) {
            card.appendChild(el("p", "meta", "No available stock right now."));
          } else {
            const list = el("div", "bundle-items-list");
            for (const lot of other.lots) {
              const chip = el("span", "bundle-item-chip");
              chip.appendChild(el("strong", "", `${lot.available}×`));
              chip.appendChild(
                document.createTextNode(`${lot.item} (${lot.size})`)
              );
              list.appendChild(chip);
            }
            card.appendChild(list);
          }
          otherPointsList.appendChild(card);
        }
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

stockAddCartBtn.addEventListener("click", () => {
  const qty = Number(stockQty.value);
  if (!Number.isInteger(qty) || qty <= 0) {
    showToast("Quantity must be a positive whole number.", "error");
    return;
  }
  const existing = stockCart.find(
    (entry) => entry.item === stockItem.value && entry.size === stockSize.value
  );
  if (existing) {
    existing.qty += qty;
  } else {
    stockCart.push({ item: stockItem.value, size: stockSize.value, qty });
  }
  renderStockCart();
});

stockForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    if (stockCart.length > 0) {
      await addStockBatch(stockCart);
      showToast(`Added ${stockCart.length} stock entries.`);
      stockCart = [];
      renderStockCart();
    } else {
      await addStock(session.id, stockItem.value, stockSize.value, Number(stockQty.value));
      showToast("Stock added.");
    }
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
renderStockCart();
void render();
