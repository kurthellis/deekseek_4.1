import * as views from "./views.js";
import {closeForm, formError, modifyForm, openForm, readForm} from "./forms.js";

const content = document.querySelector("#content");
const modeLabel = document.querySelector("#mode");
const notice = document.querySelector("#notice");
const pendingBanner = document.querySelector("#pending");
let identity;
let currentData;
let currentCatalog;
let renderSequence = 0;
let writing = false;

function message(text, failed = false) {
  notice.hidden = !text;
  notice.textContent = text;
  notice.classList.toggle("error", failed);
}

class ServiceError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(path, init = {}) {
  const response = await fetch(path, {...init, signal: AbortSignal.timeout(20000)});
  const result = await response.json();
  if (!response.ok) throw new ServiceError(result.error || "The service could not complete this request.", response.status);
  return result;
}

function route() {
  const [path, raw = ""] = location.hash.slice(1).split("?", 2);
  return {path: path || "dashboard", params: new URLSearchParams(raw)};
}

const storagePrefix = () => identity && `warehouse-001-sol:${identity.root}:${identity.mode}:pending:`;
const storageKey = pending => storagePrefix() + pending.key;

function getPending() {
  const prefix = storagePrefix();
  for (let index = 0; index < localStorage.length; index++) {
    const key = localStorage.key(index);
    if (key?.startsWith(prefix)) {
      const pending = JSON.parse(localStorage.getItem(key) || "null");
      if (pending) return pending;
    }
  }
  return null;
}

function updatePending() {
  try {
    const pending = identity && getPending();
    pendingBanner.hidden = !pending;
    pendingBanner.innerHTML = pending ?
      `<span>An operation is awaiting confirmation. Retry it with its original key before posting more changes.</span>
      ${views.button("retry", writing ? "Checking…" : "Retry pending operation")}` : "";
    if (pending && writing) pendingBanner.querySelector("button").disabled = true;
  } catch {
    pendingBanner.hidden = false;
    pendingBanner.textContent = "Browser storage is unavailable. Enable it before posting changes.";
  }
}

async function render({focus = false} = {}) {
  const sequence = ++renderSequence;
  const {path, params} = route();
  const page = path.split("/")[0];
  content.setAttribute("aria-busy", "true");
  for (const element of document.querySelectorAll("[data-nav]")) {
    if (element.dataset.nav === page) element.setAttribute("aria-current", "page");
    else element.removeAttribute("aria-current");
  }
  try {
    if (!identity) {
      identity = await request("/api/identity");
      modeLabel.textContent = identity.mode === "demo" ? "Demo warehouse" : "Working warehouse";
      updatePending();
    }
    const url = "/api/" + path + (params.size ? "?" + params : "");
    const needCatalog = ["orders", "catalog", "inventory", "ledger", "dashboard"].includes(page) && page !== "catalog";
    const [data, catalog] = await Promise.all([request(url), needCatalog ? request("/api/catalog") : null]);
    if (sequence !== renderSequence) return;
    let markup;
    if (path === "dashboard") markup = views.dashboard(data, identity.mode);
    else if (path === "catalog") markup = views.masterData(data);
    else if (path === "orders") markup = views.orderList(data, params);
    else if (/^orders\/\d+$/.test(path)) markup = views.orderDetail(data);
    else if (path === "inventory") markup = views.inventory(data, params, catalog);
    else if (/^inventory\/\d+$/.test(path)) markup = views.productDetail(data);
    else if (path === "ledger") markup = views.ledger(data, params, catalog);
    else if (path === "reconcile") markup = views.reconciliation(data);
    else throw new Error("This warehouse page does not exist.");
    content.innerHTML = markup;
    currentData = data;
    currentCatalog = catalog || (path === "catalog" ? data : null);
    if (focus) content.focus({preventScroll: true});
  } catch (error) {
    if (sequence !== renderSequence) return;
    currentData = null;
    currentCatalog = null;
    content.innerHTML = `<section class="panel error-card"><div class="panel-body"><h1>Warehouse page unavailable</h1>
      <p>${views.esc(error.message)}</p>${views.button("refresh", "Try again")}</div></section>`;
  } finally {
    if (sequence === renderSequence) content.removeAttribute("aria-busy");
  }
}

function complete(result, pending) {
  const action = pending.payload.action;
  const verb = {draft: "Draft saved", master: "Record saved", submit: "Order opened", receive: "Receipt posted",
    ship: "Shipment posted", cancel: "Remainder canceled", return: "Return posted", adjust: "Adjustment posted",
    transfer: "Transfer posted"}[action] || `${views.number(result.allocated)} units allocated`;
  message(`${verb} · Operation ${result.operation_id}${result.replayed ? " · Original result confirmed" : ""}`);
  const target = pending.redirect && result.order_id ? views.link(`orders/${result.order_id}`) : location.hash;
  if (target !== location.hash) location.hash = target;
  else render();
}

async function send(pending, editor = null) {
  if (writing) return;
  writing = true;
  const submit = editor?.querySelector("[type=submit]");
  if (submit) submit.disabled = true;
  updatePending();
  try {
    const result = await request("/api/commands", {method: "POST",
      headers: {"Content-Type": "application/json", "Idempotency-Key": pending.key}, body: JSON.stringify(pending.payload)});
    localStorage.removeItem(storageKey(pending));
    closeForm();
    complete(result, pending);
  } catch (error) {
    if (error instanceof ServiceError && error.status >= 400 && error.status < 500) {
      localStorage.removeItem(storageKey(pending));
      if (editor?.isConnected) formError(error.message);
      else message(error.message, true);
    } else {
      const recovery = "The result is unconfirmed. Close the form and retry the saved operation above the page.";
      if (editor?.isConnected) formError(recovery);
      else message(recovery, true);
    }
  } finally {
    writing = false;
    if (submit) submit.disabled = false;
    updatePending();
  }
}

document.addEventListener("submit", event => {
  const form = event.target;
  if (form.dataset.filter) {
    event.preventDefault();
    const params = Object.fromEntries([...new FormData(form)].filter(([, value]) => value !== ""));
    const target = views.link(form.dataset.filter, params);
    if (target !== location.hash) location.hash = target;
    else render({focus: true});
  }
  if (!form.dataset.command) return;
  event.preventDefault();
  if (writing) return;
  formError("");
  try {
    if (getPending()) throw new Error("Close this form and retry the saved operation before posting more changes.");
    const pending = {...readForm(form), key: crypto.randomUUID()};
    localStorage.setItem(storageKey(pending), JSON.stringify(pending));
    send(pending, form);
  } catch (error) {
    formError(error.message);
  }
});

document.addEventListener("click", event => {
  if (event.target.closest(".skip")) {
    event.preventDefault();
    content.focus();
    return;
  }
  const control = event.target.closest("[data-action]");
  if (!control) return;
  const {action, value} = control.dataset;
  if (modifyForm(action, control)) return;
  try {
    if (action === "refresh") render();
    else if (action === "retry") {
      const pending = getPending();
      if (pending) send(pending);
    } else {
      message("");
      if (getPending()) throw new Error("Retry the saved operation before posting another change.");
      openForm(action, value, currentCatalog, currentData);
    }
  } catch (error) {
    message(error.message, true);
  }
});

window.addEventListener("hashchange", () => render({focus: true}));
window.addEventListener("storage", event => {
  if (identity && (event.key === null || event.key.startsWith(storagePrefix()))) updatePending();
});
render();
