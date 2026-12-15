/* UI only. Every rule is enforced by the server; this file never decides what is allowed. */
"use strict";

// ---------- safe HTML: every interpolated value is escaped unless it is itself markup ----------
class Markup { constructor(s) { this.s = s; } toString() { return this.s; } }
const escapeText = v => String(v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const part = v => v instanceof Markup ? v.s : Array.isArray(v) ? v.map(part).join("") : v === null || v === undefined || v === false ? "" : escapeText(v);
const html = (strings, ...values) => new Markup(strings.reduce((out, s, i) => out + s + (i < values.length ? part(values[i]) : ""), ""));

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const main = $("#main");
const dialog = $("#dialog");

let workspace = localStorage.getItem("workspace") === "live" ? "live" : "demo";
let actions = {};                 // handlers for data-act buttons on the current screen
const pendingKeys = new Map();    // keys of writes whose outcome is not yet known

// ---------- API ----------
async function get(path) {
  const response = await fetch(`/api/${path}${path.includes("?") ? "&" : "?"}ws=${workspace}`);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}

async function post(url, payload, key) {
  let response, body;
  try {
    response = await fetch(url, { method: "POST", body: JSON.stringify(payload),
      headers: { "Content-Type": "application/json", "X-Warehouse": "1", "Idempotency-Key": key } });
    body = await response.json();
  } catch (e) {
    const error = new Error("No answer from the application, so it is unknown whether this was saved. Check that it is running, then submit again here: retrying will not post twice.");
    error.unknown = true;
    throw error;
  }
  if (!response.ok) {
    const error = new Error(body.error);
    error.unknown = response.status >= 500;
    throw error;
  }
  return { body, replayed: response.headers.get("Idempotency-Replayed") === "true" };
}

async function command(name, payload, key) {
  const signature = `${workspace}|${name}|${JSON.stringify(payload)}`;
  const used = key || pendingKeys.get(signature) || crypto.randomUUID();
  if (!key) pendingKeys.set(signature, used);
  try {
    const result = await post(`/api/commands/${name}?ws=${workspace}`, payload, used);
    pendingKeys.delete(signature);
    return result;
  } catch (error) {
    if (!error.unknown) pendingKeys.delete(signature);
    throw error;
  }
}

function toast(message, bad) {
  const node = document.createElement("div");
  node.textContent = message;
  if (bad) node.className = "bad";
  $("#toast").append(node);
  $$("#toast div").slice(0, -3).forEach(old => old.remove());
  setTimeout(() => node.remove(), bad ? 12000 : 4000);
}

// ---------- small view helpers ----------
const STATUS = {
  draft: ["Draft", ""], awaiting_allocation: ["Awaiting allocation", "info"], allocated: ["Allocated", "info"],
  part_shipped: ["Partly shipped", "info"], backordered: ["Backordered", "bad"], shipped: ["Shipped", "ok"],
  closed_short: ["Closed, balance cancelled", ""], cancelled: ["Cancelled", ""], open: ["Awaiting delivery", "info"],
  part_received: ["Partly received", "warn"], received: ["Received", "ok"],
};
const badge = (label, tone = "") => html`<span class="badge ${tone}">${label}</span>`;
const statusBadge = s => badge(...(STATUS[s] || [s, ""]));
const when = iso => iso ? new Date(iso).toLocaleString() : "";
const so = id => `SO-${String(id).padStart(4, "0")}`;
const po = id => `PO-${String(id).padStart(4, "0")}`;
const soLink = id => html`<a href="#/sales/${id}">${so(id)}</a>`;
const poLink = id => html`<a href="#/purchases/${id}">${po(id)}</a>`;
const act = (name, label, arg = "", cls = "") => html`<button type="button" class="${cls}" data-act="${name}" data-arg="${arg}">${label}</button>`;

/* columns: [title, row => cell, "num"?] */
function table(columns, rows, empty) {
  if (!rows.length) return html`<div class="empty">${empty}</div>`;
  return html`<div class="wrap"><table><thead><tr>${columns.map(c => html`<th class="${c[2]}">${c[0]}</th>`)}</tr></thead>
    <tbody>${rows.map(r => html`<tr>${columns.map(c => html`<td class="${c[2]}">${c[1](r)}</td>`)}</tr>`)}</tbody></table></div>`;
}

const options = (rows, label, selected, placeholder) => html`${placeholder && html`<option value="">${placeholder}</option>`}${rows.map(r => html`<option value="${r.id}" ${r.id === selected ? html`selected` : ""}>${label(r)}</option>`)}`;
const field = (label, control) => html`<label class="field"><span>${label}</span>${control}</label>`;
const number = v => v.trim() === "" ? null : Number(v);

// ---------- dialog: one idempotency key per opened form, so a retry cannot post twice ----------
function form({ title, intro = "", body, submit = "Save", danger = false, build, done }) {
  const key = crypto.randomUUID();
  dialog.innerHTML = html`<form novalidate><h2>${title}</h2>${intro && html`<p class="sub">${intro}</p>`}${body}
    <div class="error" role="alert"></div>
    <div class="bar"><button type="submit" class="${danger ? "danger" : "primary"}">${submit}</button>
    <button type="button" data-close>Close without saving</button></div></form>`.s;
  const f = $("form", dialog);
  f.addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("button[type=submit]", f), problem = $(".error", f);
    button.disabled = true;
    problem.textContent = "";
    try {
      if ($$("input", f).some(i => i.validity.badInput)) throw new Error("One of the numbers or dates is not valid.");
      const [name, payload] = build(f);
      const result = await command(name, payload, key);
      dialog.close();
      await (done ? done(result.body) : render());
      toast(result.replayed ? "Already saved by the earlier attempt; nothing was posted twice." : "Saved.");
    } catch (error) {
      problem.textContent = error.message;
      button.disabled = false;
    }
  });
  $("[data-close]", f).addEventListener("click", () => { dialog.close(); render(); });
  dialog.showModal();
  const first = $("input, select, textarea", f);
  if (first) first.focus();
  return f;
}

/* One-click commands (confirm, allocate all). */
async function run(name, payload, message) {
  try {
    const { body } = await command(name, payload);
    await render();
    toast(message(body));
  } catch (error) { toast(error.message, true); }
}

// ---------- order editors (sales and purchase share the shape) ----------
async function editOrder(kind, existing) {
  const master = await get("masterdata");
  const sales = kind === "sales";
  const partners = sales ? master.customers : master.suppliers;
  if (!partners.length || !master.products.length) {
    toast(`Add a ${sales ? "customer" : "supplier"} and a product under Setup first.`, true);
    location.hash = "#/setup";
    return;
  }
  const order = existing ? existing.order : {};
  const dateField = sales ? "due_date" : "expected_date";
  const line = l => html`<div class="bar line">
    <select aria-label="Product">${options(master.products, p => `${p.sku} — ${p.name}`, l.product_id, "Choose product…")}</select>
    <input type="number" min="1" step="1" aria-label="Quantity" placeholder="Qty" value="${l.ordered}">
    <button type="button" data-remove>Remove</button></div>`;
  const f = form({
    title: `${existing ? "Edit" : "New"} ${sales ? "sales" : "purchase"} order`,
    intro: "Saved as a draft. It can be edited until you " + (sales ? "confirm" : "issue") + " it.",
    body: html`${field(sales ? "Customer" : "Supplier", html`<select name="partner">${options(partners, p => p.name, order[sales ? "customer_id" : "supplier_id"])}</select>`)}
      ${field(sales ? "Due date" : "Expected date", html`<input type="date" name="date" value="${order[dateField]}">`)}
      ${field("Note", html`<input name="note" maxlength="300" value="${order.note}">`)}
      <strong>Lines</strong><div id="lines">${(existing ? existing.lines : [{}]).map(line)}</div>
      <button type="button" data-add>Add line</button>`,
    build: f => [`${sales ? "sales" : "purchase"}.save`, {
      ...(existing && { id: order.id, version: order.version }),
      [sales ? "customer_id" : "supplier_id"]: Number(f.elements.partner.value),
      [dateField]: f.elements.date.value, note: f.elements.note.value,
      lines: $$(".line", f).map(row => ({ product_id: number($("select", row).value), quantity: number($("input", row).value) })),
    }],
    done: body => { const to = `#/${kind}/${body.id}`; if (location.hash === to) return render(); location.hash = to; },
  });
  f.addEventListener("click", e => {
    if (e.target.matches("[data-add]")) $("#lines", f).insertAdjacentHTML("beforeend", line({}).s);
    if (e.target.matches("[data-remove]")) e.target.closest(".line").remove();
  });
}

/* A table of per-line quantity inputs; blank or 0 means "not this line". */
function quantityForm({ title, intro, lines, suggest, columns, extraColumn, extraBody, name, orderId, submit, danger, extra }) {
  form({
    title, intro, submit, danger,
    body: html`<div class="wrap"><table><thead><tr><th>Product</th>${columns.map(c => html`<th class="num">${c[0]}</th>`)}<th class="num">Quantity</th>${extraColumn && html`<th>${extraColumn[0]}</th>`}</tr></thead>
      <tbody>${lines.map(l => html`<tr data-line="${l.id}"><td>${l.sku} — ${l.name}</td>${columns.map(c => html`<td class="num">${c[1](l)}</td>`)}
      <td class="num"><input type="number" min="0" step="1" aria-label="Quantity for ${l.sku}" value="${suggest(l)}"></td>${extraColumn && html`<td>${extraColumn[1](l)}</td>`}</tr>`)}</tbody></table></div>${extraBody}`,
    build: f => {
      const entries = $$("tr[data-line]", f).map(tr => {
        const location = $("select", tr);
        return { line_id: Number(tr.dataset.line), quantity: number($("input", tr).value),
                 ...(location && { location_id: number(location.value) }) };
      }).filter(e => e.quantity !== null && e.quantity !== 0);
      return [name, { id: orderId, lines: entries, ...(extra ? extra(f) : {}) }];
    },
  });
}

// ---------- screens ----------
const screens = {};

screens.dashboard = async () => {
  const d = await get("dashboard");
  const card = (count, label, href, attention) => html`<a class="card ${attention && count ? "attn" : ""}" href="${href}"><b>${count}</b>${label}</a>`;
  const orderColumns = [["Order", r => soLink(r.id)], ["Customer", r => r.customer], ["SKUs", r => r.skus],
    ["Due", r => r.due_date], ["Status", r => html`${statusBadge(r.status)} ${r.late && badge("Late", "bad")}`],
    ["Reserved", r => r.reserved, "num"], ["Unallocated", r => r.unallocated, "num"]];
  const poColumns = [["Order", r => poLink(r.id)], ["Supplier", r => r.supplier], ["SKUs", r => r.skus],
    ["Expected", r => html`${r.expected_date} ${r.late && badge("Late", "bad")}`], ["Outstanding", r => r.outstanding, "num"]];
  return html`<h1>Today</h1><p class="sub">${d.totals.on_hand} units on hand · ${d.totals.reserved} reserved · ${d.totals.available} available · ${d.totals.unallocated} ordered but unallocated</p>
  <div class="cards">
    ${card(d.to_receive.length, "purchase orders to receive", "#/purchases?status=receivable")}
    ${card(d.to_ship.length, "orders ready to ship", "#/sales?status=to_ship")}
    ${card(d.to_allocate.length, "orders needing stock", "#/sales?status=to_allocate")}
    ${card(d.backordered.length, "backordered", "#/sales?status=backordered", true)}
    ${card(d.late_sales.length, "late sales orders", "#/sales?status=late", true)}
    ${card(d.late_purchases.length, "late deliveries", "#/purchases?status=late", true)}
    ${card(d.low_stock.length, "low-stock products", "#/stock?status=low", true)}
  </div>
  <h2>Shipping queue</h2>${table(orderColumns, d.to_ship, "Nothing is reserved and waiting to ship.")}
  <h2>Receiving queue</h2>${table(poColumns, d.to_receive, "No purchase orders are awaiting delivery.")}
  <h2>Waiting for stock or allocation</h2>${table(orderColumns, d.to_allocate, "All confirmed demand is allocated.")}
  <h2>Late sales orders</h2>${table(orderColumns, d.late_sales, "No sales order is past its due date.")}
  <h2>Low stock</h2>${table([["SKU", p => html`<a href="#/stock/${p.product_id}">${p.sku}</a>`], ["Name", p => p.name],
    ["Available", p => p.available, "num"], ["Reorder point", p => p.reorder_point, "num"], ["Incoming", p => p.incoming, "num"]],
    d.low_stock, "No product is below its reorder point.")}`;
};

function filterBar(choices, params, report) {
  return html`<div class="bar"><input id="filter" type="search" placeholder="Filter (press /)" aria-label="Filter rows" value="${params.get("q")}">
    ${choices && html`<select id="status" aria-label="Show">${choices.map(([v, label]) => html`<option value="${v}" ${params.get("status") === v ? html`selected` : ""}>${label}</option>`)}</select>`}
    ${report && html`<a class="button end" href="/api/export/${report}.csv?ws=${workspace}" download>Export CSV</a>`}</div>`;
}

const listRows = (rows, params, tests) => { const t = tests[params.get("status")]; return t ? rows.filter(t) : rows; };

screens.sales = async (id, params) => {
  if (id) return salesDetail(id);
  const rows = listRows(await get("sales"), params, {
    open: r => r.remaining > 0, to_ship: r => r.state === "confirmed" && r.reserved > 0,
    to_allocate: r => r.state === "confirmed" && r.unallocated > 0, backordered: r => r.status === "backordered",
    late: r => r.late, draft: r => r.status === "draft" });
  actions = { new: () => editOrder("sales") };
  return html`<h1>Sales orders</h1><div class="bar">${act("new", "New sales order", "", "primary")}</div>
  ${filterBar([["", "All orders"], ["open", "Open"], ["draft", "Drafts"], ["to_allocate", "Need allocation"], ["to_ship", "Ready to ship"], ["backordered", "Backordered"], ["late", "Late"]], params, "open-demand")}
  ${table([["Order", r => soLink(r.id)], ["Customer", r => r.customer], ["SKUs", r => r.skus], ["Due", r => r.due_date],
    ["Status", r => html`${statusBadge(r.status)} ${r.late && badge("Late", "bad")}`], ["Ordered", r => r.ordered, "num"],
    ["Reserved", r => r.reserved, "num"], ["Shipped", r => r.shipped, "num"], ["Cancelled", r => r.cancelled, "num"],
    ["Unallocated", r => r.unallocated, "num"]], rows, "No sales orders match. Press n to create one.")}`;
};

const historyTable = history => table([["When", h => when(h.created_at)], ["Action", h => h.action],
  ["Status after", h => statusBadge(h.status_after)], ["Detail", h => h.detail], ["Operation", h => `#${h.operation_id}`]], history, "No history.");

async function salesDetail(id) {
  const d = await get(`sales/${id}`);
  const o = d.order, open = d.lines.some(l => l.remaining > 0), confirmed = o.state === "confirmed";
  const has = key => d.lines.some(l => l[key] > 0);
  const base = [["Ordered", l => l.ordered], ["Reserved", l => l.reserved], ["Unallocated", l => l.unallocated]];
  actions = {
    edit: () => editOrder("sales", d),
    confirm: () => run("sales.confirm", { id: o.id }, () => "Order confirmed. Allocate stock next."),
    allocateAll: () => run("sales.allocate", { id: o.id }, r => `Reserved ${r.allocated}; ${r.short} backordered.`),
    allocate: () => quantityForm({ title: `Allocate ${so(o.id)}`, intro: "Reserves available stock, lowest bin code first. If less is available than requested, the rest stays backordered.",
      lines: d.lines.filter(l => l.unallocated > 0), columns: [...base, ["Available", l => l.available]],
      suggest: l => Math.min(l.unallocated, l.available), name: "sales.allocate", orderId: o.id, submit: "Reserve" }),
    ship: () => quantityForm({ title: `Ship ${so(o.id)}`, intro: "Only reserved units can ship. All lines post together.",
      lines: d.lines.filter(l => l.reserved > 0), columns: [...base, ["Pick from", l => l.bins.map(b => `${b.code}: ${b.quantity}`).join(", ")]],
      suggest: l => l.reserved, name: "sales.ship", orderId: o.id, submit: "Post shipment" }),
    release: () => quantityForm({ title: `Release reservations on ${so(o.id)}`, intro: "Frees stock without cancelling the demand.",
      lines: d.lines.filter(l => l.reserved > 0), columns: base, suggest: () => "", name: "sales.release", orderId: o.id, submit: "Release" }),
    cancel: () => quantityForm({ title: `Cancel unshipped demand on ${so(o.id)}`, intro: "Shipped units are unaffected. Matching reservations are released. This cannot be undone.",
      lines: d.lines.filter(l => l.remaining > 0), columns: [...base, ["Unshipped", l => l.remaining]], suggest: l => l.remaining,
      extraBody: field("Reason (required)", html`<input name="reason" maxlength="300">`), extra: f => ({ reason: f.elements.reason.value }),
      name: "sales.cancel", orderId: o.id, submit: "Cancel these units", danger: true }),
    return: async lineId => {
      const source = d.shipment_lines.find(s => s.id === Number(lineId));
      const master = await get("masterdata");
      form({ title: `Return against shipment ${source.shipment_id}, ${source.sku}`,
        intro: `${source.quantity} shipped from ${source.bin}, ${source.returned} already returned. Returns do not reopen the order's demand.`,
        body: html`${field("Quantity", html`<input type="number" name="quantity" min="1" max="${source.quantity - source.returned}">`)}
          ${field("Condition", html`<select name="disposition"><option value="restock">Acceptable: put back into available stock</option><option value="scrap">Damaged: record it, add no stock</option></select>`)}
          ${field("Put into bin (acceptable goods)", html`<select name="location">${options(master.locations, l => l.code, source.location_id)}</select>`)}
          ${field("Reason (required)", html`<input name="reason" maxlength="300">`)}`,
        submit: "Record return",
        build: f => { const e = f.elements; return ["sales.return", { shipment_line_id: source.id, quantity: number(e.quantity.value), disposition: e.disposition.value,
          ...(e.disposition.value === "restock" && { location_id: Number(e.location.value) }), reason: e.reason.value }]; } });
    },
  };
  return html`<p><a href="#/sales">← Sales orders</a></p><h1>${so(o.id)} · ${o.customer} ${statusBadge(o.status)}</h1>
  <p class="sub">Due ${o.due_date || "not set"} · created ${when(o.created_at)} ${o.note && html`· ${o.note}`}</p>
  <div class="bar">
    ${o.state === "draft" && open && html`${act("confirm", "Confirm order", "", "primary")}${act("edit", "Edit draft")}`}
    ${confirmed && has("unallocated") && html`${act("allocateAll", "Allocate all available", "", "primary")}${act("allocate", "Allocate quantities…")}`}
    ${confirmed && has("reserved") && html`${act("ship", "Ship…", "", "primary")}${act("release", "Release reservations…")}`}
    ${open && act("cancel", "Cancel demand…", "", "danger")}
  </div>
  ${table([["SKU", l => html`<a href="#/stock/${l.product_id}">${l.sku}</a>`], ["Product", l => l.name], ["Ordered", l => l.ordered, "num"],
    ["Remaining", l => l.remaining, "num"], ["Reserved", l => l.reserved, "num"], ["Shipped", l => l.shipped, "num"],
    ["Cancelled", l => l.cancelled, "num"], ["Unallocated", l => l.unallocated, "num"],
    ["Reserved in", l => l.bins.map(b => `${b.code}: ${b.quantity}`).join(", ")], ["Free stock now", l => l.available, "num"]], d.lines, "No lines.")}
  <h2>Shipments</h2>${table([["Shipment", s => s.shipment_id], ["When", s => when(s.created_at)], ["SKU", s => s.sku], ["From bin", s => s.bin],
    ["Shipped", s => s.quantity, "num"], ["Returned", s => s.returned, "num"],
    ["", s => s.returned < s.quantity ? act("return", "Record return…", s.id) : badge("Fully returned")]], d.shipment_lines, "Nothing has shipped yet.")}
  <h2>Returns</h2>${table([["When", r => when(r.created_at)], ["Shipment", r => r.shipment_id], ["SKU", r => r.sku], ["Quantity", r => r.quantity, "num"],
    ["Condition", r => r.disposition === "restock" ? `Restocked to ${r.bin}` : "Scrapped"], ["Reason", r => r.reason]], d.returns, "No returns.")}
  <h2>Status history</h2>${historyTable(d.history)}`;
}

screens.purchases = async (id, params) => {
  if (id) return purchaseDetail(id);
  const rows = listRows(await get("purchases"), params, {
    receivable: r => r.state === "confirmed" && r.outstanding > 0, late: r => r.late, draft: r => r.status === "draft" });
  actions = { new: () => editOrder("purchases") };
  return html`<h1>Purchase orders</h1><div class="bar">${act("new", "New purchase order", "", "primary")}</div>
  ${filterBar([["", "All orders"], ["receivable", "Awaiting delivery"], ["draft", "Drafts"], ["late", "Late"]], params)}
  ${table([["Order", r => poLink(r.id)], ["Supplier", r => r.supplier], ["SKUs", r => r.skus],
    ["Expected", r => html`${r.expected_date} ${r.late && badge("Late", "bad")}`], ["Status", r => statusBadge(r.status)],
    ["Ordered", r => r.ordered, "num"], ["Received", r => r.received, "num"], ["Cancelled", r => r.cancelled, "num"],
    ["Outstanding", r => r.outstanding, "num"]], rows, "No purchase orders match. Press n to create one.")}`;
};

async function purchaseDetail(id) {
  const d = await get(`purchases/${id}`);
  const o = d.order, outstanding = d.lines.some(l => l.outstanding > 0);
  actions = {
    edit: () => editOrder("purchases", d),
    confirm: () => run("purchase.confirm", { id: o.id }, () => "Purchase order issued."),
    receive: async () => {
      const master = await get("masterdata");
      quantityForm({ title: `Receive ${po(o.id)}`, intro: "Enter only what arrived. The rest stays outstanding. More than outstanding is rejected.",
        lines: d.lines.filter(l => l.outstanding > 0), columns: [["Ordered", l => l.ordered], ["Outstanding", l => l.outstanding]], suggest: () => "",
        extraColumn: ["Into bin", l => html`<select aria-label="Bin for ${l.sku}">${options(master.locations, x => x.code, null, "Choose…")}</select>`],
        extraBody: field("Delivery note / reference", html`<input name="reference" maxlength="300">`), extra: f => ({ reference: f.elements.reference.value }),
        name: "purchase.receive", orderId: o.id, submit: "Post receipt" });
    },
    cancel: () => form({ title: `Cancel outstanding on ${po(o.id)}`, intro: "Receipts already posted stay. This cannot be undone.",
      body: field("Reason (required)", html`<input name="reason" maxlength="300">`), submit: "Cancel outstanding", danger: true,
      build: f => ["purchase.cancel", { id: o.id, reason: f.elements.reason.value }] }),
  };
  return html`<p><a href="#/purchases">← Purchase orders</a></p><h1>${po(o.id)} · ${o.supplier} ${statusBadge(o.status)}</h1>
  <p class="sub">Expected ${o.expected_date || "not set"} · created ${when(o.created_at)} ${o.note && html`· ${o.note}`}</p>
  <div class="bar">
    ${o.state === "draft" && outstanding && html`${act("confirm", "Issue to supplier", "", "primary")}${act("edit", "Edit draft")}`}
    ${o.state === "confirmed" && outstanding && act("receive", "Receive goods…", "", "primary")}
    ${outstanding && act("cancel", "Cancel outstanding…", "", "danger")}
  </div>
  ${table([["SKU", l => html`<a href="#/stock/${l.product_id}">${l.sku}</a>`], ["Product", l => l.name], ["Ordered", l => l.ordered, "num"],
    ["Received", l => l.received, "num"], ["Cancelled", l => l.cancelled, "num"], ["Outstanding", l => l.outstanding, "num"]], d.lines, "No lines.")}
  <h2>Receipts</h2>${table([["When", m => when(m.created_at)], ["SKU", m => m.sku], ["Into bin", m => m.bin], ["Quantity", m => m.quantity, "num"],
    ["Reference", m => m.reason], ["Operation", m => `#${m.operation_id}`]], d.receipts, "Nothing received yet.")}
  <h2>Status history</h2>${historyTable(d.history)}`;
}

// ---------- stock movements entered by hand ----------
async function stockForm(type, productId, locationId) {
  const [master, stock] = await Promise.all([get("masterdata"), get("stock")]);
  if (!master.products.length || !master.locations.length) { toast("Add a product and a bin under Setup first.", true); return; }
  const balance = (p, l) => (stock.find(s => s.product_id === p)?.bins.find(b => b.location_id === l)) || { on_hand: 0, reserved: 0 };
  const product = html`<select name="product">${options(master.products, p => `${p.sku} — ${p.name}`, productId)}</select>`;
  const bin = (name, selected) => html`<select name="${name}">${options(master.locations, l => l.code, selected)}</select>`;
  const reason = label => field(label, html`<input name="reason" maxlength="300">`);
  const quantity = label => field(label, html`<input type="number" step="1" name="quantity">`);
  const info = html`<p class="sub" data-balance></p>`;
  const config = {
    transfer: { title: "Move stock between bins", intro: "Only unreserved units can move. Release a reservation first if reserved stock must move.",
      body: html`${field("Product", product)}${field("From bin", bin("source", locationId))}${info}${field("To bin", bin("target", master.locations.find(l => l.id !== (locationId || master.locations[0].id))?.id))}${quantity("Quantity")}${reason("Note (optional)")}`,
      build: ({ elements: e }) => ["stock.transfer", { product_id: +e.product.value, from_location_id: +e.source.value, to_location_id: +e.target.value, quantity: number(e.quantity.value), reason: e.reason.value }] },
    adjust: { title: "Adjust stock", intro: "For damage, loss, finds or a physical count. Cannot go below what is reserved.",
      body: html`${field("Product", product)}${field("Bin", bin("source", locationId))}${info}
        ${field("Method", html`<select name="method"><option value="delta">Add or remove units (use a minus sign to remove)</option><option value="counted">I counted the bin: set the total</option></select>`)}
        ${quantity("Quantity")}${reason("Reason (required)")}`,
      build: ({ elements: e }) => ["stock.adjust", { product_id: +e.product.value, location_id: +e.source.value, reason: e.reason.value,
        ...(e.method.value === "counted" ? { counted: number(e.quantity.value), expected: balance(+e.product.value, +e.source.value).on_hand }
                                          : { delta: number(e.quantity.value) }) }] },
    opening: { title: "Record opening balance", intro: "First-time stock for a product in a bin, before any other movement there.",
      body: html`${field("Product", product)}${field("Bin", bin("source", locationId))}${info}${quantity("Quantity on hand")}`,
      build: ({ elements: e }) => ["stock.opening", { product_id: +e.product.value, location_id: +e.source.value, quantity: number(e.quantity.value) }] },
  }[type];
  const f = form({ ...config, submit: "Post" });
  const show = () => { const b = balance(+f.elements.product.value, +f.elements.source.value);
    $("[data-balance]", f).textContent = `In this bin: ${b.on_hand} on hand, ${b.reserved} reserved, ${b.on_hand - b.reserved} available.`; };
  f.addEventListener("change", show);
  show();
}

screens.stock = async (id, params) => {
  if (id) return productDetail(id);
  const all = await get("stock");
  const rows = listRows(all, params, { low: p => p.low, short: p => p.unallocated > 0 });
  const byBin = rows.flatMap(p => p.bins.map(b => ({ ...b, sku: p.sku, name: p.name })))
    .sort((x, y) => x.code.localeCompare(y.code) || x.sku.localeCompare(y.sku));
  actions = { transfer: () => stockForm("transfer"), adjust: () => stockForm("adjust"), opening: () => stockForm("opening") };
  return html`<h1>Stock</h1><div class="bar">${act("transfer", "Move between bins…")}${act("adjust", "Adjust…")}${act("opening", "Opening balance…")}</div>
  ${filterBar([["", "All products"], ["low", "Low stock"], ["short", "With unallocated demand"]], params, "stock")}
  ${table([["SKU", p => html`<a href="#/stock/${p.product_id}">${p.sku}</a>`], ["Name", p => html`${p.name} ${p.low && badge("Low", "warn")}`],
    ["Bins (on hand)", p => p.bins.map(b => `${b.code}: ${b.on_hand}`).join(", ") || "—"], ["On hand", p => p.on_hand, "num"],
    ["Reserved", p => p.reserved, "num"], ["Available", p => p.available, "num"], ["Unallocated demand", p => p.unallocated, "num"],
    ["Incoming", p => p.incoming, "num"], ["Unit", p => p.unit]], rows, "No products match. Add products under Setup.")}
  <h2>What is in each bin</h2>${table([["Bin", b => b.code], ["SKU", b => html`<a href="#/stock/${b.product_id}">${b.sku}</a>`], ["Name", b => b.name],
    ["On hand", b => b.on_hand, "num"], ["Reserved", b => b.reserved, "num"], ["Available", b => b.on_hand - b.reserved, "num"]], byBin, "All bins are empty.")}`;
};

const KINDS = { opening: "Opening", receipt: "Receipt", shipment: "Shipment", transfer_out: "Transfer out", transfer_in: "Transfer in", return: "Return", adjustment: "Adjustment" };
const movementTable = rows => table([["When", m => when(m.created_at)], ["Type", m => KINDS[m.kind]],
  ["SKU", m => html`<a href="#/stock/${m.product_id}">${m.sku}</a>`], ["Bin", m => m.bin],
  ["Change", m => html`<span class="${m.quantity > 0 ? "pos" : "neg"}">${m.quantity > 0 ? "+" : ""}${m.quantity}</span>`, "num"],
  ["Source", m => m.purchase_order ? html`${poLink(m.purchase_order)} line ${m.po_line_id}` : m.sales_order ? html`${soLink(m.sales_order)} line ${m.so_line_id}` : "—"],
  ["Reason / reference", m => m.reason], ["Operation", m => `#${m.operation_id}`]], rows, "No movements recorded.");

async function productDetail(id) {
  const d = await get(`stock/${id}`);
  const p = d.product;
  actions = { transfer: bin => stockForm("transfer", p.product_id, Number(bin) || undefined),
              adjust: bin => stockForm("adjust", p.product_id, Number(bin) || undefined),
              opening: () => stockForm("opening", p.product_id) };
  return html`<p><a href="#/stock">← Stock</a></p><h1>${p.sku} · ${p.name}</h1>
  <p class="sub">${p.on_hand} on hand · ${p.reserved} reserved · ${p.available} available · ${p.unallocated} unallocated demand · ${p.incoming} incoming · reorder point ${p.reorder_point} (${p.unit})</p>
  <div class="bar">${act("transfer", "Move…")}${act("adjust", "Adjust…")}${act("opening", "Opening balance…")}</div>
  ${table([["Bin", b => b.code], ["On hand", b => b.on_hand, "num"], ["Reserved", b => b.reserved, "num"], ["Available", b => b.on_hand - b.reserved, "num"],
    ["", b => html`${act("transfer", "Move…", b.location_id)} ${act("adjust", "Adjust…", b.location_id)}`]], p.bins, "No stock on hand.")}
  <h2>Who holds reservations</h2>${table([["Order", r => soLink(r.order_id)], ["Customer", r => r.customer], ["Bin", r => r.code], ["Quantity", r => r.quantity, "num"]], d.reservations, "Nothing reserved.")}
  <h2>Movements</h2>${movementTable(d.movements)}`;
}

screens.history = async (id, params) => {
  const rows = await get(`movements?kind=${encodeURIComponent(params.get("status") || "")}&q=${encodeURIComponent(params.get("q") || "")}`);
  return html`<h1>Movement history</h1><p class="sub">Posted movements are permanent; corrections are new entries. Newest 500 matches shown; the export has all. Press Enter in the filter to search all history by SKU, bin or reason.</p>
  ${filterBar([["", "All types"], ...Object.entries(KINDS)], params, "movements")}${movementTable(rows)}`;
};

screens.reconcile = async () => {
  const report = await get("reconcile");
  actions = { again: () => render() };
  return html`<h1>Reconciliation ${report.ok ? badge("All checks agree", "ok") : badge("Discrepancies found", "bad")}</h1>
  <p class="sub">Compares current balances with the permanent ledgers. Read-only: nothing is repaired automatically.</p>
  <div class="bar">${act("again", "Run again")}</div>
  ${table([["Check", c => c.check], ["Result", c => c.ok ? badge("OK", "ok") : badge("Mismatch", "bad")],
    ["Evidence", c => c.discrepancies.map(d => html`<div>${Object.entries(d).map(([k, v]) => `${k}: ${v}`).join(" · ")}</div>`)]], report.checks, "No checks.")}`;
};

const MASTER = {
  product: { list: "products", fields: [["sku", "SKU"], ["name", "Name"], ["unit", "Unit"], ["reorder_point", "Reorder point", "number"]] },
  location: { list: "locations", fields: [["code", "Bin code"], ["description", "Description"]] },
  supplier: { list: "suppliers", fields: [["name", "Name"], ["contact", "Contact"]] },
  customer: { list: "customers", fields: [["name", "Name"], ["contact", "Contact"]] },
};

screens.setup = async () => {
  const data = await get("masterdata");
  const edit = arg => {
    const [kind, ident] = arg.split(":");
    const spec = MASTER[kind];
    const current = data[spec.list].find(r => r.id === Number(ident)) || { reorder_point: 0, unit: "each" };
    form({ title: `${current.id ? "Edit" : "New"} ${kind}`,
      body: html`${spec.fields.map(([name, label, type]) => field(label, html`<input name="${name}" type="${type || "text"}" value="${current[name]}" maxlength="300">`))}`,
      build: f => [`${kind}.save`, { ...(current.id && { id: current.id }),
        ...Object.fromEntries(spec.fields.map(([name, , type]) => [name, type === "number" ? number(f.elements[name].value) : f.elements[name].value])) }] });
  };
  const reset = () => {
    dialog.innerHTML = html`<form novalidate><h2>Reset the demo workspace</h2><p>All demo orders and history are replaced by the sample data. A copy of the current demo database is kept as data/demo-before-reset.db (one generation). Live data is not touched.</p>
      ${field("Type RESET DEMO to confirm", html`<input name="confirm" autocomplete="off">`)}<div class="error" role="alert"></div>
      <div class="bar"><button type="submit" class="danger">Reset demo data</button><button type="button" data-close>Keep my demo data</button></div></form>`.s;
    const f = $("form", dialog);
    f.addEventListener("submit", async e => {
      e.preventDefault();
      try { await post("/api/demo/reset", { confirm: f.elements.confirm.value }, crypto.randomUUID()); dialog.close(); await render(); toast("Demo data reset."); }
      catch (error) { $(".error", f).textContent = error.message; }
    });
    $("[data-close]", f).addEventListener("click", () => dialog.close());
    dialog.showModal();
    $("input", f).focus();
  };
  actions = { edit, reset };
  const section = (kind, title) => html`<h2>${title}</h2><div class="bar">${act("edit", `Add ${kind}`, `${kind}:`)}</div>
    ${table([...MASTER[kind].fields.map(([name, label]) => [label, r => r[name]]), ["", r => act("edit", "Edit", `${kind}:${r.id}`)]], data[MASTER[kind].list], `No ${title.toLowerCase()} yet.`)}`;
  return html`<h1>Setup</h1><p class="sub">Master data for the ${workspace} workspace. Records are never deleted, so history keeps its references.</p>
  ${section("product", "Products")}${section("location", "Bin locations")}${section("supplier", "Suppliers")}${section("customer", "Customers")}
  ${workspace === "demo" && html`<h2>Demo data</h2>${act("reset", "Reset demo data…", "", "danger")}`}`;
};

// ---------- routing, filtering, keyboard ----------
function route() {
  const [path, query] = location.hash.replace(/^#\//, "").split("?");
  const [name, id] = path.split("/");
  return { name: screens[name] ? name : "dashboard", id: Number(id) || null, params: new URLSearchParams(query) };
}

// Screens install their button handlers while loading, so renders must not overlap: a slow older
// screen could otherwise leave its handlers (for another order) behind the newer page. Renders run
// one after another, and the page ignores input until the newest one has drawn.
let renderCount = 0;
let renderQueue = Promise.resolve();
function render() {
  const mine = ++renderCount;
  main.inert = true;
  renderQueue = renderQueue.then(() => draw(mine));
  return renderQueue;
}

async function draw(mine) {
  if (mine !== renderCount) return;   // already superseded
  const hash = location.hash;
  const { name, id, params } = route();
  actions = {};
  document.body.classList.toggle("live", workspace === "live");
  $("#ws-banner").textContent = workspace === "live" ? "LIVE DATA" : "DEMO DATA";
  $("#workspace").value = workspace;
  $$("nav a").forEach(a => a.dataset.nav === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  try {
    const view = await screens[name](id, params);
    if (mine !== renderCount) return;   // a newer navigation won
    main.innerHTML = view.s;
    applyFilter();
  } catch (error) {
    if (mine !== renderCount) return;
    main.innerHTML = html`<h1>Could not load this screen</h1><div class="error">${error.message}</div>`.s;
  }
  main.dataset.route = hash;
  main.inert = false;
}

function applyFilter() {
  const input = $("#filter", main);
  if (!input) return;
  const needle = input.value.trim().toLowerCase();
  $$("tbody tr", main).forEach(tr => tr.hidden = needle !== "" && !tr.textContent.toLowerCase().includes(needle));
}

main.addEventListener("click", e => {
  const button = e.target.closest("[data-act]");
  if (button && actions[button.dataset.act]) {
    Promise.resolve(actions[button.dataset.act](button.dataset.arg)).catch(error => toast(error.message, true));
  }
});
main.addEventListener("input", e => { if (e.target.id === "filter") applyFilter(); });
main.addEventListener("change", e => {
  // On the history screen, committing the filter searches the whole ledger on the server.
  if (e.target.id !== "status" && !(e.target.id === "filter" && route().name === "history")) return;
  const params = new URLSearchParams({ status: $("#status", main).value, q: $("#filter", main).value });
  location.hash = `#/${route().name}?${params}`;
});
$("#workspace").addEventListener("change", e => {
  workspace = e.target.value;
  localStorage.setItem("workspace", workspace);
  if (route().id) location.hash = `#/${route().name}`; else render();
});

let chord = false;
document.addEventListener("keydown", e => {
  if (main.inert && e.key === "n") return;
  if (dialog.open || e.ctrlKey || e.altKey || e.metaKey || e.target.matches("input, select, textarea")) return;
  if (chord) {
    chord = false;
    const to = { d: "dashboard", s: "sales", p: "purchases", k: "stock", h: "history", r: "reconcile", u: "setup" }[e.key];
    if (to) { location.hash = `#/${to}`; e.preventDefault(); }
  } else if (e.key === "g") { chord = true; setTimeout(() => chord = false, 1200); }
  else if (e.key === "/") { const f = $("#filter", main); if (f) { f.focus(); e.preventDefault(); } }
  else if (e.key === "n" && actions.new) { actions.new(); e.preventDefault(); }
});

window.addEventListener("hashchange", () => { if (dialog.open) dialog.close(); render(); });
render();
