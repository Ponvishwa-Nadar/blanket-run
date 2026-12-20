import {
  getSession,
  clearSession,
  getShelterData,
  postNeed,
  postNeedsBatch,
  changeNeedQty,
  cancelNeed,
  markDelivered,
  retryDeliveryEta,
  rejectClaim,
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

const subtitleEl = document.getElementById("shelter-subtitle");
const switchLink = document.getElementById("switch-role-link");
const needForm = document.getElementById("need-form");
const needItem = document.getElementById("need-item");
const needSize = document.getElementById("need-size");
const needQty = document.getElementById("need-qty");
const needAddCartBtn = document.getElementById("need-add-cart-btn");
const needSubmitBtn = document.getElementById("need-submit-btn");
const needCartList = document.getElementById("need-cart-list");
const tabNeeds = document.getElementById("tab-needs");
const tabDeliveries = document.getElementById("tab-deliveries");
const needsCountBadge = document.getElementById("needs-count-badge");
const deliveriesCountBadge = document.getElementById("deliveries-count-badge");
const panelNeeds = document.getElementById("panel-needs");
const panelDeliveries = document.getElementById("panel-deliveries");
const needsList = document.getElementById("needs-list");
const deliveriesList = document.getElementById("deliveries-list");
const toastEl = document.getElementById("toast");

function setActiveTab(tab) {
  const showNeeds = tab === "needs";
  tabNeeds.classList.toggle("active", showNeeds);
  tabDeliveries.classList.toggle("active", !showNeeds);
  panelNeeds.classList.toggle("hidden", !showNeeds);
  panelDeliveries.classList.toggle("hidden", showNeeds);
}

tabNeeds.addEventListener("click", () => setActiveTab("needs"));
tabDeliveries.addEventListener("click", () => setActiveTab("deliveries"));

const session = getSession();
if (!session || session.role !== "shelter") {
  window.location.href = "./index.html";
}

let toastTimer = null;
let countdownTimer = null;
const etaRetries = new Set();

function updateCountdowns() {
  for (const node of deliveriesList.querySelectorAll("[data-arrival]")) {
    const arrival = Number(node.dataset.arrival);
    const minutes = Math.ceil((arrival * 1000 - Date.now()) / 60000);
    node.textContent = minutes > 0 ? `Estimated arrival in ${minutes} min` : "Overdue — awaiting delivery confirmation";
  }
}
window.addEventListener("pagehide", () => clearInterval(countdownTimer));
window.addEventListener("blanket-session-cleared", () => clearInterval(countdownTimer));
let needCart = [];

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

function renderNeedCart() {
  needCartList.replaceChildren();
  needSubmitBtn.textContent =
    needCart.length > 0
      ? `Post need (${needCart.length} ${needCart.length === 1 ? "item" : "items"})`
      : "Post need";

  for (let i = 0; i < needCart.length; i += 1) {
    const entry = needCart[i];
    const row = el("div", "cart-row");
    const label = document.createElement("span");
    label.appendChild(el("strong", "", `${entry.qty}× `));
    label.appendChild(
      document.createTextNode(`${entry.item} (${entry.size})`)
    );
    const removeBtn = el("button", "btn btn-danger cart-remove-btn", "Remove");
    removeBtn.type = "button";
    removeBtn.addEventListener("click", () => {
      needCart.splice(i, 1);
      renderNeedCart();
    });
    row.appendChild(label);
    row.appendChild(removeBtn);
    needCartList.appendChild(row);
  }
}

function makeStat(label, value) {
  const wrap = el("div", "stat");
  wrap.appendChild(el("span", "meta", label));
  wrap.appendChild(el("strong", "", String(value)));
  return wrap;
}

async function render() {
  if (!session) return;
  const generation = ++renderGeneration;
  try {
    const data = await getShelterData(session.id);
    if (generation !== renderGeneration) return;
    organisationMap.updateMarkers([
      { kind: "shelter", label: data.shelter.name, location: data.shelter.location },
    ]);
    if (validLocation(data.shelter.location)) {
      organisationMap.fit([[data.shelter.location.longitude, data.shelter.location.latitude]]);
    } else {
      document.getElementById("map-status").textContent = "Location unavailable";
    }
    subtitleEl.replaceChildren(
      el("span", "courier-dot"),
      el("span", "", data.shelter.name)
    );

    needsCountBadge.textContent = String(data.needs.length);
    deliveriesCountBadge.textContent = String(data.deliveries.length);

    needsList.replaceChildren();
    if (data.needs.length === 0) {
      needsList.appendChild(el("div", "card empty", "No needs posted yet."));
    } else {
      const sortedNeeds = [...data.needs].sort((a, b) =>
        (b.createdAt || "").localeCompare(a.createdAt || "")
      );
      appendDateGroupedCards(needsList, sortedNeeds, (n) => n.createdAt, (n) => {
        const card = el("article", "parcel-card");
        const layout = el("div", "parcel-layout");
        const itemLabel = n.item === "blanket" ? "Blankets" : "Jackets";
        layout.appendChild(createParcelStub(n.item, `${n.requested}×`, itemLabel, n.size));

        const body = el("div", "parcel-body");
        const top = el("div", "parcel-top");
        const titleWrap = document.createElement("div");
        titleWrap.appendChild(el("span", "waybill-id", `NEED ${n.id}`));
        if (n.requestGroupId) titleWrap.appendChild(el("span", "meta", `Cart ${n.requestGroupId}`));
        titleWrap.appendChild(el("h3", "parcel-title", `${itemLabel} (${n.size})`));
        top.appendChild(titleWrap);
        top.appendChild(createStampBadge(n.status));
        body.appendChild(top);

        const meter = el("div", "need-meter");
        const labels = el("div", "need-meter-labels");
        labels.appendChild(el("span", "", "Request coverage"));
        labels.appendChild(
          el("span", "", `${n.committed} of ${n.requested} committed (${n.stillNeeded} left)`)
        );
        meter.appendChild(labels);
        const track = el("div", "meter-track");
        const fill = el("div", "meter-fill");
        const pct = n.requested > 0 ? Math.min(100, Math.round((n.committed / n.requested) * 100)) : 0;
        fill.style.width = `${pct}%`;
        track.appendChild(fill);
        meter.appendChild(track);
        body.appendChild(meter);

        const stats = el("div", "stats-row");
        stats.appendChild(makeStat("Requested", n.requested));
        stats.appendChild(makeStat("Committed", n.committed));
        stats.appendChild(makeStat("Still needed", n.stillNeeded));
        body.appendChild(stats);

        if (n.status === "OPEN") {
          const actions = el("div", "row-wrap");
          const qtyInput = document.createElement("input");
          qtyInput.type = "number";
          qtyInput.min = "1";
          qtyInput.value = String(n.requested);
          qtyInput.className = "qty-input";
          qtyInput.setAttribute("aria-label", "New requested quantity");

          const changeBtn = el("button", "btn btn-secondary", "Change quantity");
          changeBtn.type = "button";
          changeBtn.style.flex = "1";
          changeBtn.addEventListener("click", async () => {
            try {
              await changeNeedQty(n.id, Number(qtyInput.value));
              showToast("Need quantity updated.");
              syncSizeOptions(needItem, needSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });

          const cancelBtn = el("button", "btn btn-danger", "Cancel need");
          cancelBtn.type = "button";
          cancelBtn.style.flex = "1";
          cancelBtn.addEventListener("click", async () => {
            try {
              await cancelNeed(n.id);
              showToast("Need cancelled.");
              syncSizeOptions(needItem, needSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });

          actions.appendChild(qtyInput);
          actions.appendChild(changeBtn);
          actions.appendChild(cancelBtn);
          body.appendChild(actions);
        }

        layout.appendChild(body);
        card.appendChild(layout);
        return card;
      });
    }

    deliveriesList.replaceChildren();
    if (data.deliveries.length === 0) {
      deliveriesList.appendChild(el("div", "card empty", "No incoming deliveries yet."));
    } else {
      const sortedDeliveries = [...data.deliveries].sort((a, b) =>
        (b.createdAt || "").localeCompare(a.createdAt || "")
      );
      appendDateGroupedCards(deliveriesList, sortedDeliveries, (d) => d.createdAt, (d) => {
        const card = el("article", "parcel-card");
        const layout = el("div", "parcel-layout");
        const stubLabel = d.item === "blanket" ? "Blankets" : "Jackets";
        layout.appendChild(createParcelStub(d.item, `${d.qty}×`, stubLabel, d.size));

        const body = el("div", "parcel-body");
        const top = el("div", "parcel-top");
        const titleWrap = document.createElement("div");
        titleWrap.appendChild(el("span", "waybill-id", `DELIVERY ${d.id}`));
        if (d.tripId) titleWrap.appendChild(el("span", "meta", `Trip ${d.tripId}`));
        titleWrap.appendChild(
          el("h3", "parcel-title", `${d.qty} ${pluralizeItem(d.item, d.qty)} (${d.size})`)
        );
        top.appendChild(titleWrap);
        top.appendChild(createStampBadge(d.status));
        body.appendChild(top);

        const contact = el("div", "contact-strip");
        const who = el("span", "legend-item");
        who.appendChild(createSvgIcon("user", 16));
        who.appendChild(el("strong", "", d.volunteerName));
        contact.appendChild(who);
        if (d.volunteerPhone) {
          contact.appendChild(createCallPill(d.volunteerPhone));
        }
        body.appendChild(contact);

        if (d.collectionPointName) body.appendChild(el("div", "meta", `From ${d.collectionPointName}`));
        const eta = el("div", "notice notice-blue");
        if (d.status === "CLAIMED") {
          eta.textContent = "Awaiting pickup";
        } else if (d.status === "PICKED_UP" && d.deliveryEstimate) {
          const estimate = d.deliveryEstimate;
          const arrival = new Date(estimate.estimatedArrivalAt * 1000);
          eta.appendChild(el("span", "", `Pickup-based estimate: ${arrival.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · ${(estimate.distanceMeters / 1000).toFixed(1)} km · `));
          const countdown = el("span", "");
          countdown.dataset.arrival = String(estimate.estimatedArrivalAt);
          eta.appendChild(countdown);
        } else if (d.status === "PICKED_UP") {
          eta.textContent = "Arrival estimate unavailable";
        } else if (d.status === "DELIVERED") {
          eta.textContent = d.deliveredAt ? `Delivered ${new Date(d.deliveredAt * 1000).toLocaleString()}` : "Delivery confirmed";
        }
        if (eta.textContent || eta.childNodes.length) body.appendChild(eta);
        if (d.etaRetryEligible && !d.deliveryEstimate) {
          const retryBtn = el("button", "btn btn-secondary", etaRetries.has(d.id) ? "Calculating ETA…" : "Retry ETA");
          retryBtn.type = "button";
          retryBtn.disabled = etaRetries.has(d.id);
          retryBtn.addEventListener("click", async () => {
            if (etaRetries.has(d.id)) return;
            etaRetries.add(d.id);
            retryBtn.disabled = true;
            retryBtn.textContent = "Calculating ETA…";
            try {
              await retryDeliveryEta(d.id);
              showToast("Delivery estimate updated.");
            } catch (err) {
              showToast(err.message, "error");
            } finally {
              etaRetries.delete(d.id);
              await render();
            }
          });
          body.appendChild(retryBtn);
        }

        if (d.status === "CLAIMED") {
          const actions = el("div", "row");
          const rejectBtn = el("button", "btn btn-danger", "Reject");
          rejectBtn.type = "button";
          rejectBtn.style.flex = "1";
          rejectBtn.addEventListener("click", async () => {
            try {
              await rejectClaim(d.id);
              showToast("Claim rejected and stock returned to pickup point.");
              syncSizeOptions(needItem, needSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(needItem, needSize);
              await render();
            }
          });
          actions.appendChild(rejectBtn);
          body.appendChild(actions);
        }

        if (d.status === "PICKED_UP") {
          const actions = el("div", "row-wrap");
          const receivedBtn = el("button", "btn btn-primary", "Mark received");
          receivedBtn.type = "button";
          receivedBtn.style.flex = "1";
          receivedBtn.addEventListener("click", async () => {
            try {
              await markDelivered(d.id);
              showToast("Delivery marked received.");
              syncSizeOptions(needItem, needSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(needItem, needSize);
              await render();
            }
          });

          const rejectBtn = el("button", "btn btn-danger", "Reject & return");
          rejectBtn.type = "button";
          rejectBtn.style.flex = "1";
          rejectBtn.addEventListener("click", async () => {
            try {
              await rejectClaim(d.id);
              showToast("Delivery rejected; volunteer returning items to pickup point.");
              syncSizeOptions(needItem, needSize);
              await render();
            } catch (err) {
              showToast(err.message, "error");
              syncSizeOptions(needItem, needSize);
              await render();
            }
          });

          actions.appendChild(receivedBtn);
          actions.appendChild(rejectBtn);
          body.appendChild(actions);
        }

        if (d.status === "RETURNING") {
          const infoBox = el("div", "notice notice-blue");
          infoBox.style.marginTop = "10px";
          infoBox.style.marginBottom = "0";
          infoBox.appendChild(createSvgIcon("route", 17));
          infoBox.appendChild(el("span", "", "Returning to collection point."));
          body.appendChild(infoBox);
        }

        layout.appendChild(body);
        card.appendChild(layout);
        return card;
      });
    }
    updateCountdowns();
    if (!countdownTimer) countdownTimer = setInterval(updateCountdowns, 30000);
  } catch (err) {
    showToast(err.message, "error");
  }
}

needItem.addEventListener("change", () => {
  syncSizeOptions(needItem, needSize);
});

needAddCartBtn.addEventListener("click", () => {
  const qty = Number(needQty.value);
  if (!Number.isInteger(qty) || qty <= 0) {
    showToast("Quantity must be a positive whole number.", "error");
    return;
  }
  const existing = needCart.find(
    (entry) => entry.item === needItem.value && entry.size === needSize.value
  );
  if (existing) {
    existing.qty += qty;
  } else {
    needCart.push({ item: needItem.value, size: needSize.value, qty });
  }
  renderNeedCart();
});

needForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    if (needCart.length > 0) {
      await postNeedsBatch(needCart);
      showToast(`Posted ${needCart.length} need items.`);
      needCart = [];
      renderNeedCart();
    } else {
      await postNeed(session.id, needItem.value, needSize.value, Number(needQty.value));
      showToast("Need posted.");
    }
    syncSizeOptions(needItem, needSize);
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
  syncSizeOptions(needItem, needSize);
  void render();
});

syncSizeOptions(needItem, needSize);
renderNeedCart();
void render();
