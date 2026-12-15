import {button, esc, number, options, ref} from "./views.js";

const dialog = document.querySelector("#editor");
const body = document.querySelector("#dialog-body");
const actionNouns = {product: "product", bin: "storage bin", purchase: "supplier", sale: "customer"};
let formContext;

const input = (label, name, value = "", attributes = "") =>
  `<label>${label}<input name="${name}" value="${esc(value)}" ${attributes}></label>`;
const select = (label, name, choices, value = "", attributes = "") =>
  `<label>${label}<select name="${name}" ${attributes}>${options([["", "Choose…"], ...choices], value)}</select></label>`;
const reason = explanation =>
  `<label>Reason<textarea name="reason" rows="2" required maxlength="240" placeholder="${esc(explanation)}"></textarea></label>`;
const products = catalog => catalog.products.map(p => [p.id, `${p.sku} · ${p.name}`]);
const bins = catalog => catalog.bins.map(b => [b.id, `${b.code} · ${b.name}`]);
const partyChoices = (catalog, kind) => catalog.parties.filter(p => p.kind === kind).map(p => [p.id, p.name]);
const quantity = (value = "", maximum = 1000000000) => input("Units", "qty", value,
  `type="number" inputmode="numeric" min="1" max="${maximum}" step="1"`);

function form(title, description, content, action, caption, context = {}, danger = false) {
  formContext = context;
  body.innerHTML = `<form data-command="${action}">
    <header class="dialog-head"><div><h2 id="dialog-title">${esc(title)}</h2>
      <p class="sub">${esc(description)}</p></div>${button("close-dialog", "Close")}</header>
    <div class="dialog-content"><p class="form-error" role="alert" hidden></p>${content}</div>
    <footer class="dialog-actions">${button("close-dialog", "Back")}
      <button class="${danger ? "danger" : "primary"}" type="submit">${esc(caption)}</button></footer>
  </form>`;
  if (!dialog.open) dialog.showModal();
}

export function formError(message) {
  const alert = body.querySelector(".form-error");
  if (alert) {
    alert.textContent = message;
    alert.hidden = !message;
    if (message) alert.scrollIntoView({block: "nearest"});
  }
}

export function closeForm() {
  if (dialog.open) dialog.close();
}

function draftLine(catalog, item = {}) {
  return `<div class="line-row" data-draft-line>
    ${select("Product", "product", products(catalog), item.product_id, "required")}
    ${input("Units", "qty", item.requested ?? "", 'type="number" min="1" max="1000000000" step="1" required')}
    ${button("remove-line", "Remove")}</div>`;
}

function draftForm(catalog, order, defaultKind) {
  const kind = order?.kind || defaultKind || "sale";
  if (!catalog.products.length || !catalog.parties.length) {
    throw new Error("Add a product and a customer or supplier in Master data before creating an order.");
  }
  const kindField = order ? `<p class="muted">${kind === "sale" ? "Sales order" : "Purchase order"}</p>` :
    `<label>Order type<select name="kind">${options([["sale", "Sales order"], ["purchase", "Purchase order"]], kind)}</select></label>`;
  form(order ? "Edit " + ref(order) : "New order", "Save a draft to review line quantities before opening the order.",
    `<div class="fields">${kindField}
      ${select("Partner", "party", partyChoices(catalog, kind), order?.party_id, "required")}
      ${input("External reference", "reference", order?.reference, 'maxlength="100"')}
      ${input("Due date", "due", order?.due, 'type="date"')}</div>
      <fieldset><legend>Order lines</legend><div id="draft-lines">${(order?.lines || [{}]).map(item =>
        draftLine(catalog, item)).join("")}</div>${button("add-line", "Add line")}</fieldset>
      <p class="sub" id="party-help">${partyChoices(catalog, kind).length ? "" : "Add a suitable partner in Master data."}</p>`,
    "draft", "Save draft", {catalog, order, redirect: true});
}

function masterForm(catalog, value) {
  const [kind, rawId] = value.split("/");
  const id = Number(rawId);
  const records = kind === "product" ? catalog.products : kind === "bin" ? catalog.bins : catalog.parties;
  const record = id ? records.find(item => item.id === id) : undefined;
  const noun = actionNouns[kind];
  let fields = input("Name", "name", record?.name, 'maxlength="100" required');
  if (kind === "product") {
    fields = (record ? "" : input("SKU", "sku", "", 'maxlength="40" required')) + fields +
      input("Unit of measure", "unit", record?.unit || "ea", 'maxlength="24" required') +
      input("Reorder point", "reorder_point", record?.reorder_point ?? 0, 'type="number" min="0" max="1000000000" required');
  }
  if (kind === "bin" && !record) fields = input("Bin code", "code", "", 'maxlength="40" required') + fields;
  form((record ? "Edit " : "Add ") + noun,
    record && (kind === "product" || kind === "bin") ? "The existing code remains the identifier in warehouse history." : "",
    `<div class="fields">${fields}</div>`, "master", "Save " + noun, {kind, id});
}

function stockForm(catalog, action, product) {
  if (!catalog.products.length || catalog.bins.length < (action === "transfer" ? 2 : 1)) {
    throw new Error(action === "transfer" ? "Create a product and two bins before transferring stock." :
      "Create a product and bin before adjusting stock.");
  }
  const transfer = action === "transfer";
  const fields = select("Product", "product", products(catalog), product, "required") +
    select(transfer ? "From bin" : "Bin", "bin", bins(catalog), "", "required") +
    (transfer ? select("To bin", "to_bin", bins(catalog), "", "required") + input("Units", "qty", "",
      'type="number" min="1" max="1000000000" required') : input("Signed change in units", "qty", "",
      'type="number" min="-1000000000" max="1000000000" required placeholder="e.g. -3 or 12"'));
  form(transfer ? "Transfer available stock" : "Adjust physical stock",
    transfer ? "Move available units between two bins. Reservations stay in their original bins." :
      "Enter the change from the current count. Physical units must still cover active reservations.",
    `<div class="fields">${fields}</div>` + reason(transfer ? "Why is it moving?" : "What caused the count to change?"),
    action, transfer ? "Post transfer" : "Post adjustment");
}

function workRow(item, action, catalog) {
  const showBin = action !== "ship";
  const max = item.remaining ?? item.qty;
  const detail = action === "receive" ? `${number(max)} outstanding` :
    action === "ship" ? `${number(max)} reserved in ${item.code}` :
      `${number(max)} returnable · originally picked from ${item.code}`;
  const title = action === "return" ? `${item.sku} · Shipment #${item.id}` : item.sku;
  return `<div class="work-row ${showBin ? "" : "simple"}" data-work-line="${item.line_id || item.id}"
      data-bin="${action === "ship" ? item.bin_id : ""}">
    <div><strong>${esc(title)}</strong><br><small>${esc(detail)}</small>
    ${action === "receive" ? " " + button("split-receipt", "Add bin", "compact", item.id) : ""}</div>
    ${quantity("", max)}${showBin ? select("Destination bin", "bin", bins(catalog)) : ""}</div>`;
}

function operationForm(action, order, catalog) {
  const titles = {
    submit: "Open order", allocate: "Allocate available stock", cancel: "Cancel unfulfilled units",
    receive: "Post receipt", ship: "Post shipment", return: "Accept return",
  };
  const descriptions = {
    submit: "Opening the order locks its draft. You can then post receipts or allocate stock.",
    allocate: "Reserve up to the remaining demand, drawing from available bins in bin-code order.",
    cancel: "Release active reservations and close the remaining quantities. Completed receipts or shipments stay posted.",
    receive: "Enter received units and destination bins. You can post the rest in another receipt.",
    ship: "Confirm the units you physically picked from each reserved bin. Leave other quantities blank.",
    return: "Accept resellable units against a specific shipment. Returned units become available. Sales demand stays closed or open as before.",
  };
  const context = {order, catalog};
  let content = "";
  if (action === "cancel") content = reason("Why is the remaining order being canceled?");
  if (action === "receive" || action === "ship" || action === "return") {
    if (action !== "ship" && !catalog.bins.length) throw new Error("Create a destination bin in Master data first.");
    let records = order.lines.filter(row => row.remaining > 0);
    if (action === "ship") records = order.picks;
    if (action === "return") records = order.shipments.filter(row => row.qty > row.returned)
      .map(row => ({...row, remaining: row.qty - row.returned}));
    content = `<fieldset><legend>${action === "ship" ? "Pick confirmations" : "Line quantities"}</legend>
      <div id="work-lines">${records.map(record => workRow(record, action, catalog)).join("")}</div></fieldset>`;
    if (action === "return") content += reason("Why were the units accepted back into stock?");
  }
  form(titles[action] + " · " + ref(order), descriptions[action], content,
    action, titles[action], context, action === "cancel");
}

export function openForm(action, value, catalog, data) {
  if (action === "new-order" || action === "edit-order") {
    draftForm(catalog, action === "edit-order" ? data : null, value);
  } else if (action === "new-master" || action === "edit-master") {
    masterForm(catalog, value);
  } else if (action === "transfer" || action === "adjust") {
    stockForm(catalog, action, value);
  } else {
    operationForm(action, data, catalog);
  }
}

export function modifyForm(action, source) {
  if (action === "close-dialog") {
    closeForm();
    return true;
  }
  if (action === "add-line") {
    const target = body.querySelector("#draft-lines");
    if (target.children.length >= 100) return true;
    target.insertAdjacentHTML("beforeend", draftLine(formContext.catalog));
    target.lastElementChild.querySelector("select").focus();
    return true;
  }
  if (action === "remove-line") {
    const row = source.closest("[data-draft-line]");
    if (row.parentElement.children.length > 1) {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      next.querySelector("select").focus();
    }
    return true;
  }
  if (action === "split-receipt") {
    const row = source.closest("[data-work-line]");
    if (row.parentElement.children.length >= 100) return true;
    const record = formContext.order.lines.find(line => line.id === Number(source.dataset.value));
    row.insertAdjacentHTML("afterend", workRow(record, "receive", formContext.catalog));
    row.nextElementSibling.querySelector("input").focus();
    return true;
  }
  return false;
}

dialog.addEventListener("change", event => {
  if (event.target.name !== "kind" || !event.target.closest("[data-command=draft]")) return;
  const choices = partyChoices(formContext.catalog, event.target.value);
  body.querySelector("[name=party]").innerHTML = options([["", "Choose…"], ...choices]);
  body.querySelector("#party-help").textContent = choices.length ? "" : "Add a suitable partner in Master data.";
});

export function readForm(formNode) {
  const fields = new FormData(formNode);
  const action = formNode.dataset.command;
  const {order, kind, id} = formContext;
  const payload = {action};
  if (fields.has("reason")) payload.reason = fields.get("reason");
  if (order) payload.order_id = order.id;
  if (action === "draft") {
    const lines = [...formNode.querySelectorAll("[data-draft-line]")].map(row => ({
      product_id: Number(row.querySelector("[name=product]").value), qty: Number(row.querySelector("[name=qty]").value),
    }));
    Object.assign(payload, {kind: order?.kind || fields.get("kind"), party_id: Number(fields.get("party")),
      reference: fields.get("reference"), due: fields.get("due"), lines});
    if (order) payload.revision = order.revision;
  } else if (action === "submit") {
    payload.revision = order.revision;
  } else if (action === "master") {
    Object.assign(payload, {kind, name: fields.get("name")});
    if (id) payload.id = id;
    for (const field of ["unit", "sku", "code"]) {
      if (fields.has(field)) payload[field] = fields.get(field);
    }
    if (fields.has("reorder_point")) payload.reorder_point = Number(fields.get("reorder_point"));
  } else if (action === "adjust" || action === "transfer") {
    Object.assign(payload, {product_id: Number(fields.get("product")), bin_id: Number(fields.get("bin")),
      qty: Number(fields.get("qty"))});
    if (action === "transfer") payload.to_bin_id = Number(fields.get("to_bin"));
  } else if (["receive", "ship", "return"].includes(action)) {
    const lines = [];
    for (const row of formNode.querySelectorAll("[data-work-line]")) {
      const qty = row.querySelector("[name=qty]").value;
      if (!qty) continue;
      const bin = row.dataset.bin || row.querySelector("[name=bin]")?.value;
      if (!bin) throw new Error("Select a destination bin for every entered quantity.");
      lines.push({[action === "return" ? "shipment_id" : "line_id"]: Number(row.dataset.workLine),
        qty: Number(qty), bin_id: Number(bin)});
    }
    if (!lines.length) throw new Error("Enter at least one quantity.");
    payload.lines = lines;
  }
  return {payload, redirect: formContext.redirect === true};
}
