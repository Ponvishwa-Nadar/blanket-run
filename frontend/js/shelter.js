import {
  getSession,
  clearSession,
  getShelterData,
  postNeed,
  changeNeedQty,
  cancelNeed,
  markDelivered,
  rejectClaim,
  syncSizeOptions,
  onDataChanged,
} from "./api.js";
import { createMap, validLocation } from "./map.js";

const organisationMap = createMap(document.getElementById("organisation-map"), document.getElementById("map-status"));
window.addEventListener("blanket-session-cleared", () => organisationMap.destroy());
let renderGeneration = 0;

const subtitleEl = document.getElementById("shelter-subtitle");
const switchLink = document.getElementById("switch-role-link");
const needForm = document.getElementById("need-form");
const needItem = document.getElementById("need-item");
const needSize = document.getElementById("need-size");
const needQty = document.getElementById("need-qty");
const needsList = document.getElementById("needs-list");
const deliveriesList = document.getElementById("deliveries-list");
const toastEl = document.getElementById("toast");

const session = getSession();
if (!session || session.role !== "shelter") {
  window.location.href = "./index.html";
}

let toastTimer = null;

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

async function render() {
  if (!session) return;
  const generation = ++renderGeneration;
  try {
    const data = await getShelterData(session.id);
    if (generation !== renderGeneration) return;
    organisationMap.updateMarkers([{ kind: "shelter", label: data.shelter.name, location: data.shelter.location }]);
    if (validLocation(data.shelter.location)) organisationMap.fit([[data.shelter.location.longitude, data.shelter.location.latitude]]);
    else document.getElementById("map-status").textContent = "Your location is unavailable.";
    subtitleEl.textContent = data.shelter.name;

    needsList.replaceChildren();
    if (data.needs.length === 0) {
      needsList.appendChild(el("div", "card empty", "No needs posted yet."));
    } else {
      for (const n of data.needs) {
        const card = el("article", "card");
        const header = el("div", "card-header");
        header.appendChild(el("h3", "card-title", `${n.item} (${n.size})`));
        header.appendChild(el("span", `badge badge-${n.status}`, n.status));
        card.appendChild(header);

        const stats = el("div", "stats-row");
        stats.appendChild(makeStat("Requested", n.requested));
        stats.appendChild(makeStat("Committed", n.committed));
        stats.appendChild(makeStat("Still needed", n.stillNeeded));
        card.appendChild(stats);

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
              await syncSizeOptions(needItem, needSize);
render();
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
              await syncSizeOptions(needItem, needSize);
render();
            } catch (err) {
              showToast(err.message, "error");
            }
          });

          actions.appendChild(qtyInput);
          actions.appendChild(changeBtn);
          actions.appendChild(cancelBtn);
          card.appendChild(actions);
        }

        needsList.appendChild(card);
      }
    }

    deliveriesList.replaceChildren();
    if (data.deliveries.length === 0) {
      deliveriesList.appendChild(el("div", "card empty", "No incoming deliveries yet."));
    } else {
      for (const d of data.deliveries) {
        const card = el("article", "card");
        const header = el("div", "card-header");
        const left = document.createElement("div");
        left.appendChild(el("h3", "card-title", `${d.qty} × ${d.item} (${d.size})`));
        left.appendChild(el("p", "meta", `${d.volunteerName} (${d.volunteerPhone})`));
        header.appendChild(left);
        header.appendChild(el("span", `badge badge-${d.status}`, d.status.replace("_", " ")));
        card.appendChild(header);

        if (d.status === "CLAIMED") {
          const actions = el("div", "row");
          const rejectBtn = el("button", "btn btn-danger", "Reject");
          rejectBtn.type = "button";
          rejectBtn.style.flex = "1";
          rejectBtn.addEventListener("click", async () => {
            try {
              await rejectClaim(d.id);
              showToast("Claim rejected and stock returned to pickup point.");
              await syncSizeOptions(needItem, needSize);
render();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(needItem, needSize);
render();
            }
          });
          actions.appendChild(rejectBtn);
          card.appendChild(actions);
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
              await syncSizeOptions(needItem, needSize);
render();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(needItem, needSize);
render();
            }
          });

          const rejectBtn = el("button", "btn btn-danger", "Reject & return");
          rejectBtn.type = "button";
          rejectBtn.style.flex = "1";
          rejectBtn.addEventListener("click", async () => {
            try {
              await rejectClaim(d.id);
              showToast("Delivery rejected; volunteer returning items to pickup point.");
              await syncSizeOptions(needItem, needSize);
render();
            } catch (err) {
              showToast(err.message, "error");
              await syncSizeOptions(needItem, needSize);
render();
            }
          });

          actions.appendChild(receivedBtn);
          actions.appendChild(rejectBtn);
          card.appendChild(actions);
        }

        if (d.status === "RETURNING") {
          card.appendChild(el("p", "meta", "Returning to collection point."));
        }

        deliveriesList.appendChild(card);
      }
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

needItem.addEventListener("change", () => {
  syncSizeOptions(needItem, needSize);
});

needForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await postNeed(session.id, needItem.value, needSize.value, Number(needQty.value));
    showToast("Need posted.");
    await syncSizeOptions(needItem, needSize);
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
  syncSizeOptions(needItem, needSize);
render();
});

syncSizeOptions(needItem, needSize);
render();

