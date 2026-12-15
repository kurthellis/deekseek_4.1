"use strict";
// Warehouse-001 (Claude Opus) — dependency-free single-page UI over the JSON API.
// Every write sends an Idempotency-Key created when the form is rendered; a network retry reuses it,
// so a double click or resend never posts twice (the server enforces this, not the button).

const $ = (s, el = document) => el.querySelector(s);
const main = $("#main");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const badge = (s) => `<span class="badge s-${esc(s)}">${esc(String(s).replace(/_/g, " "))}</span>`;
const n = (v) => `<td class="n">${v ?? 0}</td>`;
const key = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now() + "-" + Math.random());
const when = (t) => { if (!t) return ""; const d = new Date(t); return isNaN(d) ? esc(t) : esc(d.toLocaleString(undefined, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })); };
let LOOKUPS = null;

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json", ...(opts.key ? { "Idempotency-Key": opts.key } : {}) },
    method: opts.method || "GET", body: opts.body ? JSON.stringify(opts.body) : undefined });
  const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
  if (!res.ok) { const e = new Error(data.error || `HTTP ${res.status}`); e.status = res.status; throw e; }
  return data;
}

// Post with retry on network failure only (same key => server replays, never double-posts).
async function post(path, body, k, method = "POST") {
  for (let attempt = 0; ; attempt++) {
    try { return await api(path, { method, body, key: k }); }
    catch (e) { if (e.status || attempt >= 2) throw e; await new Promise((r) => setTimeout(r, 400)); }
  }
}

function toast(msg, bad = false) {
  const d = document.createElement("div"); d.textContent = msg; if (bad) d.className = "bad";
  $("#toast").appendChild(d); setTimeout(() => d.remove(), bad ? 7000 : 3500);
}

async function lookups(force) {
  if (!LOOKUPS || force) {
    const [products, locations, suppliers, customers] = await Promise.all(["/api/products", "/api/locations", "/api/suppliers", "/api/customers"].map((u) => api(u)));
    LOOKUPS = { products, locations, suppliers, customers };
  }
  return LOOKUPS;
}
const opts = (list, label, sel) => list.map((x) => `<option value="${x.id}" ${x.id == sel ? "selected" : ""}>${esc(label(x))}</option>`).join("");
const binOpts = (sel) => opts(LOOKUPS.locations, (l) => l.code, sel);
const prodOpts = (sel) => opts(LOOKUPS.products, (p) => `${p.sku} — ${p.name}`, sel);

// Wire a form: collects values via build(form), posts once per key, reloads view on success.
function wire(form, path, build, { method = "POST", confirmMsg, done } = {}) {
  if (!form) return;
  const k = key();
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector("button[type=submit],button:not([type])");
    const errBox = form.querySelector(".err") || form.appendChild(Object.assign(document.createElement("div"), { className: "err", hidden: true }));
    errBox.hidden = true;
    let body;
    try { body = build(form); } catch (e) { errBox.textContent = e.message; errBox.hidden = false; return; }
    if (confirmMsg && !confirm(typeof confirmMsg === "function" ? confirmMsg(body) : confirmMsg)) return;
    if (btn) btn.disabled = true;
    try {
      const r = await post(typeof path === "function" ? path(body) : path, body, k, method);
      toast((r.replayed ? "Already posted (retry replayed): " : "Posted: ") + (r.summary || "op #" + r.op_id));
      LOOKUPS = null;
      if (done) done(r); else route();
    } catch (e) { errBox.textContent = e.message; errBox.hidden = false; if (btn) btn.disabled = false; }
  });
}
const val = (f, name) => f.elements[name]?.value?.trim();
const num = (f, name) => { const v = val(f, name); return v === "" || v == null ? null : Number(v); };

function table(cols, rows, { empty = "Nothing here.", link } = {}) {
  if (!rows.length) return `<div class="empty">${esc(empty)}</div>`;
  return `<table><thead><tr>${cols.map((c) => `<th class="${c.n ? "n" : ""}">${esc(c.h)}</th>`).join("")}</tr></thead><tbody>${rows
    .map((r) => `<tr ${link ? `class="click" data-href="${esc(link(r))}"` : ""}>${cols.map((c) => (c.n ? n(c.f(r)) : `<td>${c.f(r) ?? ""}</td>`)).join("")}</tr>`)
    .join("")}</tbody></table>`;
}
document.addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-href]");
  if (tr && !e.target.closest("a,button,input,select")) location.hash = tr.dataset.href;
});

// ------------------------------------------------------------------ views
const views = {};

views.dashboard = async () => {
  const s = await api("/api/summary");
  const t = s.totals;
  const rec = s.reconciliation.ok ? `<a href="#/reconcile" class="badge s-ok">Ledger reconciled</a>` : `<a href="#/reconcile" class="badge s-bad">Reconciliation: ${s.reconciliation.failed_checks.length} check(s) failing</a>`;
  const so = (r) => [{ h: "Order", f: (o) => `<a href="#/so/${o.id}">${esc(o.number)}</a>` }, { h: "Customer", f: (o) => esc(o.customer) }, { h: "Status", f: (o) => badge(o.status) + (o.late ? " " + badge("late") : "") }, { h: "Due", f: (o) => esc(o.due_date || "") }, { h: r, n: 1, f: (o) => o[r.toLowerCase()] }];
  main.innerHTML = `<h1>Manager summary ${rec}</h1>
  <div class="tiles">
    <a class="tile" href="#/products"><b>${t.on_hand}</b><span>units on hand (${t.skus} SKUs)</span></a>
    <a class="tile" href="#/products"><b>${t.reserved}</b><span>reserved for orders</span></a>
    <a class="tile" href="#/products"><b>${t.available}</b><span>available to promise</span></a>
    <a class="tile" href="#/sales?status=BACKORDERED"><b>${t.unallocated_demand}</b><span>units of unallocated demand</span></a>
    <a class="tile" href="#/purchases?status=ACTIVE"><b>${t.on_order}</b><span>units on open POs</span></a>
  </div>
  <div class="grid">
    <div class="card"><h2>Needs attention: low or short stock</h2>${table([{ h: "SKU", f: (p) => `<a href="#/product/${p.id}">${esc(p.sku)}</a>` }, { h: "Name", f: (p) => esc(p.name) }, { h: "Avail", n: 1, f: (p) => p.available }, { h: "Reorder at", n: 1, f: (p) => p.reorder_point }, { h: "Short", n: 1, f: (p) => p.unallocated_demand }, { h: "On order", n: 1, f: (p) => p.on_order }], s.low_stock, { empty: "No SKU is at or below its reorder point.", link: (p) => `#/product/${p.id}` })}</div>
    <div class="card"><h2>Backordered / unallocated orders</h2>${table(so("Unallocated"), s.backordered, { empty: "No backorders.", link: (o) => `#/so/${o.id}` })}</div>
    <div class="card"><h2>Shipping queue (reserved, ready to pick)</h2>${table(so("Reserved"), s.shipping_queue, { empty: "Nothing reserved to ship.", link: (o) => `#/so/${o.id}` })}</div>
    <div class="card"><h2>Receiving queue</h2>${table([{ h: "PO", f: (o) => `<a href="#/po/${o.id}">${esc(o.number)}</a>` }, { h: "Supplier", f: (o) => esc(o.supplier) }, { h: "Status", f: (o) => badge(o.status) + (o.late ? " " + badge("late") : "") }, { h: "Expected", f: (o) => esc(o.expected_date || "") }, { h: "Outstanding", n: 1, f: (o) => o.outstanding }], s.receiving_queue, { empty: "No open purchase orders.", link: (o) => `#/po/${o.id}` })}</div>
    <div class="card"><h2>Late orders</h2>${table(so("Unallocated"), s.late_sales, { empty: "No sales order is past due.", link: (o) => `#/so/${o.id}` })}${s.late_purchases.length ? "<h3>Late purchase orders</h3>" + table([{ h: "PO", f: (o) => esc(o.number) }, { h: "Expected", f: (o) => esc(o.expected_date) }, { h: "Outstanding", n: 1, f: (o) => o.outstanding }], s.late_purchases, { link: (o) => `#/po/${o.id}` }) : ""}</div>
    <div class="card"><h2>Recent operations</h2>${table([{ h: "#", f: (o) => `<a href="#/op/${o.id}">${o.id}</a>` }, { h: "Kind", f: (o) => esc(o.kind) }, { h: "Summary", f: (o) => esc(o.summary) }, { h: "When", f: (o) => when(o.created_at) }], s.recent_ops, { link: (o) => `#/op/${o.id}` })}</div>
  </div>
  ${s.drafts.sales.length || s.drafts.purchases.length ? `<p class="muted">Drafts awaiting confirmation: ${s.drafts.sales.map((o) => `<a href="#/so/${o.id}">${esc(o.number)}</a>`).concat(s.drafts.purchases.map((o) => `<a href="#/po/${o.id}">${esc(o.number)}</a>`)).join(", ")}</p>` : ""}`;
};

function linesEditor(name, existing) {
  const row = (l = {}) => `<div class="row"><select name="${name}_product">${prodOpts(l.product_id)}</select><input type="number" min="1" step="1" name="${name}_qty" value="${l.qty_ordered ?? ""}" placeholder="Qty" required><button type="button" data-rm>✕</button></div>`;
  return `<div class="lines-editor" data-name="${name}">${(existing?.length ? existing : [{}]).map(row).join("")}<button type="button" data-add>+ line</button></div>`;
}
document.addEventListener("click", (e) => {
  if (e.target.matches("[data-add]")) {
    const ed = e.target.closest(".lines-editor"); const first = ed.querySelector(".row").cloneNode(true);
    first.querySelector("input").value = ""; ed.insertBefore(first, e.target);
  }
  if (e.target.matches("[data-rm]")) { const ed = e.target.closest(".lines-editor"); if (ed.querySelectorAll(".row").length > 1) e.target.closest(".row").remove(); }
});
const readLines = (f, name) => [...f.querySelectorAll(`[data-name=${name}] .row`)].map((r) => ({ product_id: Number(r.querySelector("select").value), qty: Number(r.querySelector("input").value) }));

function listToolbar(base, statuses, args) {
  return `<form class="toolbar" id="filter"><input type="search" name="q" placeholder="Search number, party or SKU  ( / )" value="${esc(args.q || "")}">
    <select name="status"><option value="">All statuses</option>${statuses.map((s) => `<option ${args.status === s ? "selected" : ""}>${s}</option>`).join("")}</select><button>Filter</button></form>`;
}
function wireFilter(base) {
  $("#filter")?.addEventListener("submit", (e) => { e.preventDefault(); const p = new URLSearchParams(new FormData(e.target)); for (const [k, v] of [...p]) if (!v) p.delete(k); location.hash = `${base}?${p}`; });
}

views.sales = async (args) => {
  await lookups();
  const list = await api(`/api/sales-orders?${new URLSearchParams(args)}`);
  main.innerHTML = `<h1>Sales orders</h1>${listToolbar("#/sales", ["ACTIVE", "READY", "DRAFT", "OPEN", "BACKORDERED", "ALLOCATED", "PARTIALLY_SHIPPED", "SHIPPED", "CLOSED", "CANCELED"], args)}
  ${table([{ h: "Order", f: (o) => `<a href="#/so/${o.id}">${esc(o.number)}</a>` }, { h: "Customer", f: (o) => esc(o.customer) }, { h: "Status", f: (o) => badge(o.status) + (o.late ? " " + badge("late") : "") }, { h: "Due", f: (o) => esc(o.due_date || "") },
    { h: "Ordered", n: 1, f: (o) => o.ordered }, { h: "Reserved", n: 1, f: (o) => o.reserved }, { h: "Shipped", n: 1, f: (o) => o.shipped }, { h: "Canceled", n: 1, f: (o) => o.canceled }, { h: "Unallocated", n: 1, f: (o) => o.unallocated }],
    list, { empty: "No sales orders match.", link: (o) => `#/so/${o.id}` })}
  <details ${list.length ? "" : "open"}><summary>New sales order</summary><form id="new" class="card">
    <div class="form inline"><label>Customer<select name="customer_id">${opts(LOOKUPS.customers, (c) => c.name)}</select></label><label>Due date<input type="date" name="due_date"></label><label>Note<input name="note"></label></div>
    ${linesEditor("l")}<div class="actions"><label style="flex-direction:row;gap:6px;align-items:center"><input type="checkbox" name="confirm" checked> Confirm now (otherwise saved as draft)</label><button class="primary">Create order</button></div></form></details>`;
  wireFilter("#/sales");
  wire($("#new"), "/api/sales-orders", (f) => ({ customer_id: Number(val(f, "customer_id")), due_date: val(f, "due_date") || null, note: val(f, "note"), confirm: f.elements.confirm.checked, lines: readLines(f, "l") }),
    { done: (r) => (location.hash = `#/so/${r.id}`) });
};

views.so = async (_, id) => {
  await lookups();
  const o = await api(`/api/sales-orders/${id}`);
  const open = !["DRAFT", "SHIPPED", "CLOSED", "CANCELED"].includes(o.status);
  const resBy = (lid) => o.reservations.filter((r) => r.so_line_id === lid).map((r) => `${esc(r.location)}: ${r.qty}`).join(", ");
  main.innerHTML = `<h1>${esc(o.number)} ${badge(o.status)}</h1>
  <dl class="kv card"><dt>Customer</dt><dd>${esc(o.customer)}</dd><dt>Due</dt><dd>${esc(o.due_date || "—")}</dd><dt>Note</dt><dd>${esc(o.note || "—")}</dd><dt>Created</dt><dd>${when(o.created_at)}</dd></dl>
  <h2>Lines</h2>${table([{ h: "#", f: (l) => l.line_no }, { h: "SKU", f: (l) => `<a href="#/product/${l.product_id}">${esc(l.sku)}</a> ${esc(l.name)}` }, { h: "Ordered", n: 1, f: (l) => l.qty_ordered }, { h: "Reserved", n: 1, f: (l) => l.qty_reserved },
    { h: "Shipped", n: 1, f: (l) => l.qty_shipped }, { h: "Canceled", n: 1, f: (l) => l.qty_canceled }, { h: "Returned", n: 1, f: (l) => l.qty_returned }, { h: "Unallocated (backorder)", n: 1, f: (l) => l.unallocated }, { h: "Reserved in", f: (l) => resBy(l.id) }], o.lines)}
  ${o.status === "DRAFT" ? `<div class="card"><h3>Edit draft</h3><form id="edit">${linesEditor("e", o.lines)}<div class="actions"><button>Save draft</button></div></form>
     <div class="actions"><form id="confirm"><button class="primary">Confirm order</button></form><form id="cancel"><button class="danger">Cancel draft</button></form></div></div>` : ""}
  ${open ? `<div class="grid">
    <div class="card"><h3>Allocate (reserve stock)</h3><form id="alloc"><p class="muted">Reserves available units across bins (largest first). Leave "max" empty to reserve all open demand; shortfall stays backordered.</p>
      ${o.lines.filter((l) => l.unallocated > 0).map((l) => `<label>${esc(l.sku)}: up to <input type="number" min="1" name="max_${l.id}" placeholder="${l.unallocated}"></label>`).join("") || '<p class="muted">All open demand is reserved.</p>'}
      <div class="actions"><button class="primary" ${o.lines.some((l) => l.unallocated > 0) ? "" : "disabled"}>Allocate</button></div></form>
      <form id="release"><button ${o.reservations.length ? "" : "disabled"}>Release all reservations</button></form></div>
    <div class="card"><h3>Ship reserved units</h3><form id="ship">${o.lines.filter((l) => l.qty_reserved > 0).map((l) => `<label>${esc(l.sku)} (reserved ${l.qty_reserved})<input type="number" min="0" max="${l.qty_reserved}" name="ship_${l.id}" value="${l.qty_reserved}"></label>`).join("") || '<p class="muted">Nothing reserved yet: allocate first.</p>'}
      <div class="actions"><button class="primary" ${o.reservations.length ? "" : "disabled"}>Post shipment</button></div></form></div>
    <div class="card"><h3>Cancel unshipped demand</h3><form id="cancel"><p class="muted">Leave blank to cancel the whole open balance of a line. Shipped units are never undone; matching reservations are released.</p>
      ${o.lines.filter((l) => l.open_demand > 0).map((l) => `<label>${esc(l.sku)} (open ${l.open_demand})<input type="number" min="1" max="${l.open_demand}" name="cx_${l.id}" placeholder="all"></label>`).join("")}
      <div class="actions"><button class="danger">Cancel open demand</button></div></form></div></div>` : ""}
  <h2>Shipments</h2>${table([{ h: "Shipment", f: (s) => `#${s.shipment_id} <a href="#/op/${s.op_id}">op ${s.op_id}</a>` }, { h: "When", f: (s) => when(s.created_at) }, { h: "SKU", f: (s) => esc(s.sku) }, { h: "Bin", f: (s) => esc(s.location) }, { h: "Shipped", n: 1, f: (s) => s.qty }, { h: "Returned", n: 1, f: (s) => s.qty_returned },
    { h: "Return", f: (s) => (s.qty > s.qty_returned ? `<form class="inline ret" data-sl="${s.shipment_line_id}"><input type="number" min="1" max="${s.qty - s.qty_returned}" name="qty" placeholder="≤ ${s.qty - s.qty_returned}" required><select name="disposition"><option value="RESTOCK">Restock</option><option value="SCRAP">Scrap (damaged)</option></select><select name="location_id"><option value="">to ${esc(s.location)}</option>${binOpts()}</select><input name="reason" placeholder="Reason" required><button>Return</button></form>` : '<span class="muted">fully returned</span>') }], o.shipments, { empty: "No shipments yet." })}
  ${o.returns.length ? `<h2>Returns</h2>${table([{ h: "Op", f: (r) => `<a href="#/op/${r.op_id}">${r.op_id}</a>` }, { h: "When", f: (r) => when(r.created_at) }, { h: "SKU", f: (r) => esc(r.sku) }, { h: "Qty", n: 1, f: (r) => r.qty }, { h: "Disposition", f: (r) => esc(r.disposition) }, { h: "To bin", f: (r) => esc(r.location || "—") }, { h: "Reason", f: (r) => esc(r.reason) }], o.returns)}<p class="muted">Policy: returns never reopen demand; restocked units become available stock.</p>` : ""}
  <h2>Status history</h2>${table([{ h: "When", f: (h) => when(h.created_at) }, { h: "From", f: (h) => (h.from_status ? badge(h.from_status) : "") }, { h: "To", f: (h) => badge(h.to_status) }, { h: "Operation", f: (h) => `<a href="#/op/${h.op_id}">${esc(h.kind)} #${h.op_id}</a>` }], o.history)}
  <p><a href="#/movements?so_id=${o.id}">All stock movements for this order →</a></p>`;
  const base = `/api/sales-orders/${o.id}`;
  wire($("#edit"), base, (f) => ({ lines: readLines(f, "e") }), { method: "PUT" });
  wire($("#confirm"), `${base}/confirm`, () => ({}));
  wire($("#alloc"), `${base}/allocate`, (f) => { const lines = o.lines.filter((l) => l.unallocated > 0 && num(f, `max_${l.id}`)).map((l) => ({ so_line_id: l.id, max_qty: num(f, `max_${l.id}`) })); return lines.length ? { lines } : {}; });
  wire($("#release"), `${base}/release`, () => ({}), { confirmMsg: "Release all reservations on this order back to available stock?" });
  wire($("#ship"), `${base}/ship`, (f) => { const lines = o.lines.filter((l) => num(f, `ship_${l.id}`) > 0).map((l) => ({ so_line_id: l.id, qty: num(f, `ship_${l.id}`) })); if (!lines.length) throw new Error("Enter a quantity to ship"); return { lines }; },
    { confirmMsg: (b) => `Post shipment of ${b.lines.reduce((a, l) => a + l.qty, 0)} unit(s)? Physical stock leaves the warehouse.` });
  document.querySelectorAll("form#cancel").forEach((f) => wire(f, `${base}/cancel`, (f) => { const lines = o.lines.filter((l) => num(f, `cx_${l.id}`)).map((l) => ({ so_line_id: l.id, qty: num(f, `cx_${l.id}`) })); return lines.length ? { lines } : {}; }, { confirmMsg: "Cancel the selected unshipped demand? This cannot be undone." }));
  document.querySelectorAll("form.ret").forEach((f) => wire(f, "/api/returns", (f) => ({ reason: val(f, "reason"), lines: [{ shipment_line_id: Number(f.dataset.sl), qty: num(f, "qty"), disposition: val(f, "disposition"), location_id: num(f, "location_id") }] })));
};

views.purchases = async (args) => {
  await lookups();
  const list = await api(`/api/purchase-orders?${new URLSearchParams(args)}`);
  main.innerHTML = `<h1>Purchase orders &amp; receiving</h1>${listToolbar("#/purchases", ["ACTIVE", "DRAFT", "OPEN", "PARTIAL", "RECEIVED", "CLOSED", "CANCELED"], args)}
  ${table([{ h: "PO", f: (o) => `<a href="#/po/${o.id}">${esc(o.number)}</a>` }, { h: "Supplier", f: (o) => esc(o.supplier) }, { h: "Status", f: (o) => badge(o.status) + (o.late ? " " + badge("late") : "") }, { h: "Expected", f: (o) => esc(o.expected_date || "") }, { h: "Ordered", n: 1, f: (o) => o.ordered }, { h: "Received", n: 1, f: (o) => o.received }, { h: "Outstanding", n: 1, f: (o) => o.outstanding }],
    list, { empty: "No purchase orders match.", link: (o) => `#/po/${o.id}` })}
  <details ${list.length ? "" : "open"}><summary>New purchase order</summary><form id="new" class="card"><div class="form inline"><label>Supplier<select name="supplier_id">${opts(LOOKUPS.suppliers, (s) => s.name)}</select></label><label>Expected<input type="date" name="expected_date"></label><label>Note<input name="note"></label></div>
    ${linesEditor("l")}<div class="actions"><label style="flex-direction:row;gap:6px;align-items:center"><input type="checkbox" name="issue" checked> Issue now (otherwise draft)</label><button class="primary">Create PO</button></div></form></details>`;
  wireFilter("#/purchases");
  wire($("#new"), "/api/purchase-orders", (f) => ({ supplier_id: Number(val(f, "supplier_id")), expected_date: val(f, "expected_date") || null, note: val(f, "note"), issue: f.elements.issue.checked, lines: readLines(f, "l") }), { done: (r) => (location.hash = `#/po/${r.id}`) });
};

views.po = async (_, id) => {
  await lookups();
  const o = await api(`/api/purchase-orders/${id}`);
  const receivable = ["OPEN", "PARTIAL"].includes(o.status);
  main.innerHTML = `<h1>${esc(o.number)} ${badge(o.status)}</h1>
  <dl class="kv card"><dt>Supplier</dt><dd>${esc(o.supplier)}</dd><dt>Expected</dt><dd>${esc(o.expected_date || "—")}</dd><dt>Note</dt><dd>${esc(o.note || "—")}</dd></dl>
  <h2>Lines</h2>${table([{ h: "#", f: (l) => l.line_no }, { h: "SKU", f: (l) => `<a href="#/product/${l.product_id}">${esc(l.sku)}</a> ${esc(l.name)}` }, { h: "Ordered", n: 1, f: (l) => l.qty_ordered }, { h: "Received", n: 1, f: (l) => l.qty_received }, { h: "Closed short", n: 1, f: (l) => l.qty_closed }, { h: "Outstanding", n: 1, f: (l) => l.outstanding }], o.lines)}
  ${o.status === "DRAFT" ? `<div class="card"><h3>Edit draft</h3><form id="edit">${linesEditor("e", o.lines)}<div class="actions"><button>Save draft</button></div></form><div class="actions"><form id="issue"><button class="primary">Issue PO</button></form><form id="close"><button class="danger">Cancel draft</button></form></div></div>` : ""}
  ${receivable ? `<div class="card"><h3>Receive</h3><form id="recv"><p class="muted">Enter quantities actually received now (partial is fine) and the bin they were put away to. Over-receipt is rejected.</p>
    ${o.lines.filter((l) => l.outstanding > 0).map((l) => `<div class="form inline"><label>${esc(l.sku)} (outstanding ${l.outstanding})<input type="number" min="0" max="${l.outstanding}" name="q_${l.id}" placeholder="0"></label><label>Put away to<select name="b_${l.id}">${binOpts()}</select></label></div>`).join("")}
    <div class="actions"><button class="primary">Post receipt</button></div></form>
    <form id="close"><button class="danger">Close remaining balance short</button></form></div>` : ""}
  <h2>Receipts</h2>${table([{ h: "Receipt", f: (r) => `#${r.receipt_id} <a href="#/op/${r.op_id}">op ${r.op_id}</a>` }, { h: "When", f: (r) => when(r.created_at) }, { h: "SKU", f: (r) => esc(r.sku) }, { h: "Bin", f: (r) => esc(r.location) }, { h: "Qty", n: 1, f: (r) => r.qty }], o.receipts, { empty: "Nothing received yet." })}
  <h2>Status history</h2>${table([{ h: "When", f: (h) => when(h.created_at) }, { h: "From", f: (h) => (h.from_status ? badge(h.from_status) : "") }, { h: "To", f: (h) => badge(h.to_status) }, { h: "Operation", f: (h) => `<a href="#/op/${h.op_id}">${esc(h.kind)} #${h.op_id}</a>` }], o.history)}`;
  const base = `/api/purchase-orders/${o.id}`;
  wire($("#edit"), base, (f) => ({ lines: readLines(f, "e") }), { method: "PUT" });
  wire($("#issue"), `${base}/issue`, () => ({}));
  wire($("#close"), `${base}/close`, () => ({}), { confirmMsg: "Close this PO's unreceived balance? Received history is kept." });
  wire($("#recv"), `${base}/receive`, (f) => { const lines = o.lines.filter((l) => num(f, `q_${l.id}`) > 0).map((l) => ({ po_line_id: l.id, qty: num(f, `q_${l.id}`), location_id: num(f, `b_${l.id}`) })); if (!lines.length) throw new Error("Enter at least one received quantity"); return { lines }; });
};

views.products = async (args) => {
  await lookups();
  const [list, stock] = await Promise.all([api(`/api/products?q=${encodeURIComponent(args.q || "")}`), api(`/api/stock?q=${encodeURIComponent(args.q || "")}`)]);
  main.innerHTML = `<h1>Inventory</h1><form class="toolbar" id="filter"><input type="search" name="q" placeholder="Search SKU, name or bin  ( / )" value="${esc(args.q || "")}"><button>Search</button>
    <a href="/api/export/stock.csv">Export stock by bin (CSV)</a> · <a href="/api/export/backorders.csv">Backorder report (CSV)</a></form>
  ${table([{ h: "SKU", f: (p) => `<a href="#/product/${p.id}">${esc(p.sku)}</a>` }, { h: "Name", f: (p) => esc(p.name) }, { h: "Unit", f: (p) => esc(p.unit) }, { h: "On hand", n: 1, f: (p) => p.on_hand }, { h: "Reserved", n: 1, f: (p) => p.reserved }, { h: "Available", n: 1, f: (p) => p.available }, { h: "Unallocated demand", n: 1, f: (p) => p.unallocated_demand }, { h: "On order", n: 1, f: (p) => p.on_order }, { h: "Reorder at", n: 1, f: (p) => p.reorder_point }, { h: "", f: (p) => (p.active && p.available <= p.reorder_point ? badge("late").replace("late", "low") : "") }],
    list, { empty: "No products match. Add one under Setup.", link: (p) => `#/product/${p.id}` })}
  <h2>Stock by bin</h2>${table([{ h: "SKU", f: (s) => esc(s.sku) }, { h: "Bin", f: (s) => `<a href="#/location/${s.location_id}">${esc(s.location)}</a>` }, { h: "On hand", n: 1, f: (s) => s.on_hand }, { h: "Reserved", n: 1, f: (s) => s.reserved }, { h: "Available", n: 1, f: (s) => s.available }], stock, { empty: "No stock matches.", link: (s) => `#/product/${s.product_id}` })}`;
  wireFilter("#/products");
};

views.product = async (_, id) => {
  await lookups();
  const p = await api(`/api/products/${id}`);
  main.innerHTML = `<h1>${esc(p.sku)} — ${esc(p.name)}</h1>
  <div class="tiles"><div class="tile"><b>${p.on_hand}</b><span>on hand</span></div><div class="tile"><b>${p.reserved}</b><span>reserved</span></div><div class="tile"><b>${p.available}</b><span>available</span></div><div class="tile"><b>${p.unallocated_demand}</b><span>unallocated demand</span></div><div class="tile"><b>${p.on_order}</b><span>on open POs</span></div></div>
  <div class="grid"><div class="card"><h3>By bin</h3>${table([{ h: "Bin", f: (b) => `<a href="#/location/${b.location_id}">${esc(b.code)}</a>` }, { h: "On hand", n: 1, f: (b) => b.on_hand }, { h: "Reserved", n: 1, f: (b) => b.reserved }, { h: "Available", n: 1, f: (b) => b.available }], p.bins, { empty: "No stock in any bin." })}</div>
  <div class="card"><h3>Reservations (who owns reserved units)</h3>${table([{ h: "Order", f: (r) => `<a href="#/so/${r.so_id}">${esc(r.number)}</a>` }, { h: "Customer", f: (r) => esc(r.customer) }, { h: "Bin", f: (r) => esc(r.code) }, { h: "Qty", n: 1, f: (r) => r.qty }], p.reservations, { empty: "Nothing reserved." })}</div>
  <div class="card"><h3>Transfer available units</h3><form id="xfer" class="inline"><label>From<select name="from">${binOpts()}</select></label><label>To<select name="to">${binOpts(LOOKUPS.locations[1]?.id)}</select></label><label>Qty<input type="number" min="1" name="qty" required></label><label>Note<input name="reason"></label><button class="primary">Move</button></form><p class="muted">Only unreserved units can move; release a reservation first to move reserved stock.</p></div>
  <div class="card"><h3>Adjust / cycle count</h3><form id="adj" class="inline"><label>Bin<select name="loc">${binOpts()}</select></label><label>Counted qty<input type="number" min="0" name="counted" placeholder="or"></label><label>Change ±<input type="number" name="delta"></label><label>Reason (required)<input name="reason" required></label><button class="primary">Post</button></form><p class="muted">Cannot go below zero or below units reserved in that bin.</p></div></div>
  <h2>Open demand</h2>${table([{ h: "Order", f: (d) => `<a href="#/so/${d.so_id}">${esc(d.number)}</a>` }, { h: "Customer", f: (d) => esc(d.customer) }, { h: "Status", f: (d) => badge(d.status) }, { h: "Ordered", n: 1, f: (d) => d.qty_ordered }, { h: "Reserved", n: 1, f: (d) => d.qty_reserved }, { h: "Shipped", n: 1, f: (d) => d.qty_shipped }, { h: "Unallocated", n: 1, f: (d) => d.unallocated }], p.open_demand, { empty: "No open demand.", link: (d) => `#/so/${d.so_id}` })}
  <h2>Inbound</h2>${table([{ h: "PO", f: (d) => `<a href="#/po/${d.po_id}">${esc(d.number)}</a>` }, { h: "Status", f: (d) => badge(d.status) }, { h: "Expected", f: (d) => esc(d.expected_date || "") }, { h: "Outstanding", n: 1, f: (d) => d.outstanding }], p.inbound, { empty: "Nothing on order.", link: (d) => `#/po/${d.po_id}` })}
  <h2>Movement history <a href="/api/export/movements.csv?product_id=${p.id}" class="muted">(CSV)</a></h2>${movTable(p.movements)}
  <details><summary>Edit product</summary><form id="edit" class="inline card"><label>Name<input name="name" value="${esc(p.name)}"></label><label>Unit<input name="unit" value="${esc(p.unit)}"></label><label>Reorder point<input type="number" min="0" name="rp" value="${p.reorder_point}"></label><button>Save</button></form></details>`;
  wire($("#xfer"), "/api/transfers", (f) => ({ product_id: p.id, from_location_id: num(f, "from"), to_location_id: num(f, "to"), qty: num(f, "qty"), reason: val(f, "reason") }));
  wire($("#adj"), "/api/adjustments", (f) => { const b = { product_id: p.id, location_id: num(f, "loc"), reason: val(f, "reason") }; if (val(f, "counted")) b.counted = num(f, "counted"); else if (val(f, "delta")) b.delta = num(f, "delta"); else throw new Error("Enter a counted quantity or a change"); return b; });
  wire($("#edit"), `/api/products/${p.id}`, (f) => ({ name: val(f, "name"), unit: val(f, "unit"), reorder_point: num(f, "rp") }), { method: "PUT" });
};

function movTable(list) {
  return table([{ h: "When", f: (m) => when(m.created_at) }, { h: "Op", f: (m) => `<a href="#/op/${m.op_id}">${m.op_id}</a>` }, { h: "Kind", f: (m) => esc(m.kind) }, { h: "SKU", f: (m) => `<a href="#/product/${m.product_id}">${esc(m.sku)}</a>` }, { h: "Bin", f: (m) => `<a href="#/location/${m.location_id}">${esc(m.location)}</a>` }, { h: "Qty", n: 1, f: (m) => (m.qty > 0 ? "+" : "") + m.qty },
    { h: "Source", f: (m) => (m.so_id ? `<a href="#/so/${m.so_id}">${esc(m.so_number)}</a>` : m.po_id ? `<a href="#/po/${m.po_id}">${esc(m.po_number)}</a>` : "") }, { h: "Reason", f: (m) => esc(m.reason) }], list, { empty: "No movements recorded." });
}

views.locations = async () => {
  const list = await api("/api/locations");
  main.innerHTML = `<h1>Bins</h1>${table([{ h: "Bin", f: (l) => `<a href="#/location/${l.id}">${esc(l.code)}</a>` }, { h: "Description", f: (l) => esc(l.description) }, { h: "SKUs", n: 1, f: (l) => l.skus }, { h: "On hand", n: 1, f: (l) => l.on_hand }, { h: "Reserved", n: 1, f: (l) => l.reserved }], list, { link: (l) => `#/location/${l.id}`, empty: "No bins. Add one under Setup." })}`;
};
views.location = async (_, id) => {
  const l = await api(`/api/locations/${id}`);
  main.innerHTML = `<h1>Bin ${esc(l.code)} <span class="muted">${esc(l.description)}</span></h1>${table([{ h: "SKU", f: (s) => `<a href="#/product/${s.product_id}">${esc(s.sku)}</a>` }, { h: "Name", f: (s) => esc(s.name) }, { h: "On hand", n: 1, f: (s) => s.on_hand }, { h: "Reserved", n: 1, f: (s) => s.reserved }, { h: "Available", n: 1, f: (s) => s.available }], l.stock, { empty: "Bin is empty.", link: (s) => `#/product/${s.product_id}` })}<h2>Movements</h2>${movTable(l.movements)}`;
};

views.movements = async (args) => {
  await lookups();
  const list = await api(`/api/movements?${new URLSearchParams(args)}`);
  const kinds = ["OPENING", "RECEIPT", "SHIPMENT", "TRANSFER_OUT", "TRANSFER_IN", "RETURN", "ADJUSTMENT"];
  main.innerHTML = `<h1>Audit: stock movements</h1><form class="toolbar" id="filter"><input type="search" name="q" placeholder="SKU, bin, order or reason  ( / )" value="${esc(args.q || "")}">
    <select name="kind"><option value="">All kinds</option>${kinds.map((k) => `<option ${args.kind === k ? "selected" : ""}>${k}</option>`).join("")}</select>
    <select name="product_id"><option value="">All SKUs</option>${opts(LOOKUPS.products, (p) => p.sku, args.product_id)}</select>
    <select name="location_id"><option value="">All bins</option>${opts(LOOKUPS.locations, (l) => l.code, args.location_id)}</select>
    ${args.so_id ? `<input type="hidden" name="so_id" value="${esc(args.so_id)}"><span class="badge">order filter</span>` : ""}<button>Filter</button>
    <a href="/api/export/movements.csv?${new URLSearchParams(args)}">Export CSV</a> · <a href="#/ops">Operation log →</a></form>${movTable(list)}`;
  wireFilter("#/movements");
};

views.ops = async () => {
  const list = await api("/api/ops?limit=500");
  main.innerHTML = `<h1>Operation log</h1><p class="muted">Every posted write, in order. Each has a durable id and (when sent) its idempotency key.</p>${table([{ h: "#", f: (o) => o.id }, { h: "When", f: (o) => when(o.created_at) }, { h: "Kind", f: (o) => esc(o.kind) }, { h: "Summary", f: (o) => esc(o.summary) }, { h: "Idempotency key", f: (o) => `<span class="muted">${esc(o.idem_key || "")}</span>` }], list, { link: (o) => `#/op/${o.id}` })}`;
};
views.op = async (_, id) => {
  const o = await api(`/api/ops/${id}`);
  const ref = o.ref_type === "so" ? `#/so/${o.ref_id}` : o.ref_type === "po" ? `#/po/${o.ref_id}` : o.ref_type === "product" ? `#/product/${o.ref_id}` : null;
  main.innerHTML = `<h1>Operation #${o.id} <span class="badge">${esc(o.kind)}</span></h1><dl class="kv card"><dt>Summary</dt><dd>${esc(o.summary)}</dd><dt>When</dt><dd>${when(o.created_at)}</dd><dt>Idempotency key</dt><dd>${esc(o.idem_key || "—")}</dd><dt>Source</dt><dd>${ref ? `<a href="${ref}">open</a>` : "—"}</dd></dl>
  <h2>Stock movements</h2>${movTable(o.movements)}<h2>Reservation events</h2>${table([{ h: "Kind", f: (e) => esc(e.kind) }, { h: "Order", f: (e) => `<a href="#/so/${e.so_id}">${esc(e.so_number)}</a>` }, { h: "SKU", f: (e) => esc(e.sku) }, { h: "Bin", f: (e) => esc(e.location) }, { h: "Qty", n: 1, f: (e) => e.qty }], o.reservation_events, { empty: "None." })}
  <h2>Status changes</h2>${table([{ h: "Entity", f: (s) => `${esc(s.entity)} ${s.entity_id}` }, { h: "From", f: (s) => esc(s.from_status || "") }, { h: "To", f: (s) => badge(s.to_status) }], o.status_changes, { empty: "None." })}`;
};

views.reconcile = async () => {
  const r = await api("/api/reconciliation");
  main.innerHTML = `<h1>Reconciliation ${r.ok ? badge("ok").replace(">ok<", ">All checks pass<") : '<span class="badge s-bad">Discrepancies found</span>'}</h1>
  <p class="muted">Read-only. Recomputes stock, reservations and order quantities from the authoritative ledgers and documents, and lists every difference. Nothing is repaired automatically; correct a real discrepancy with an explicit adjustment.</p>
  <dl class="kv card"><dt>On hand (projection / ledger)</dt><dd>${r.totals.on_hand} / ${r.totals.ledger_on_hand}</dd><dt>Reserved (projection / ledger)</dt><dd>${r.totals.reserved} / ${r.totals.ledger_reserved}</dd><dt>Movements · operations</dt><dd>${r.totals.movements} · ${r.totals.ops}</dd></dl>
  ${r.checks.map((c) => `<div class="card" style="margin-top:8px"><b>${c.ok ? "✔" : "✖"} ${esc(c.name)}</b> ${c.ok ? "" : `<span class="badge s-bad">${c.count}</span>`}${c.ok ? "" : table(Object.keys(c.discrepancies[0]).map((k) => ({ h: k, f: (row) => esc(row[k]) })), c.discrepancies)}</div>`).join("")}`;
};

views.setup = async () => {
  await lookups(true);
  const id = await api("/api/identity");
  main.innerHTML = `<h1>Setup</h1><div class="grid">
  <div class="card"><h3>New product</h3><form id="p" class="inline"><label>SKU<input name="sku" required></label><label>Name<input name="name" required></label><label>Unit<input name="unit" value="ea" size="4"></label><label>Reorder point<input type="number" min="0" name="rp" value="0"></label><button class="primary">Add</button></form></div>
  <div class="card"><h3>New bin</h3><form id="l" class="inline"><label>Code<input name="code" required></label><label>Description<input name="description"></label><button class="primary">Add</button></form>${LOOKUPS.locations.map((l) => esc(l.code)).join(", ")}</div>
  <div class="card"><h3>New supplier</h3><form id="s" class="inline"><label>Name<input name="name" required></label><label>Contact<input name="contact"></label><button class="primary">Add</button></form>${LOOKUPS.suppliers.map((l) => esc(l.name)).join(", ")}</div>
  <div class="card"><h3>New customer</h3><form id="c" class="inline"><label>Name<input name="name" required></label><label>Contact<input name="contact"></label><button class="primary">Add</button></form>${LOOKUPS.customers.map((l) => esc(l.name)).join(", ")}</div>
  <div class="card"><h3>Workspace</h3><p>You are in the <span class="badge ws-${esc(id.workspace)}">${esc(id.workspace)}</span> workspace (port ${id.port}, schema v${id.schema_version}).</p>
   <p class="muted">Demo and live data are separate database files. Start live with <code>--workspace live</code> (see README). Live data is never seeded or reset by the app.</p>
   ${id.workspace === "demo" ? `<form id="reset"><label>Type RESET DEMO to erase the demo database and reload the fixture<input name="confirm" autocomplete="off"></label><div class="actions"><button class="danger">Reset demo data</button></div></form>` : ""}</div></div>`;
  wire($("#p"), "/api/products", (f) => ({ sku: val(f, "sku"), name: val(f, "name"), unit: val(f, "unit"), reorder_point: num(f, "rp") }));
  wire($("#l"), "/api/locations", (f) => ({ code: val(f, "code"), description: val(f, "description") }));
  wire($("#s"), "/api/suppliers", (f) => ({ name: val(f, "name"), contact: val(f, "contact") }));
  wire($("#c"), "/api/customers", (f) => ({ name: val(f, "name"), contact: val(f, "contact") }));
  wire($("#reset"), "/api/admin/reset", (f) => ({ confirm: val(f, "confirm") }), { confirmMsg: "Erase ALL demo data and restore the fixture?" });
};

// ------------------------------------------------------------------ router & keyboard
const ROUTES = [[/^\/?$/, "dashboard"], [/^\/sales$/, "sales"], [/^\/so\/(\d+)$/, "so"], [/^\/purchases$/, "purchases"], [/^\/po\/(\d+)$/, "po"], [/^\/products$/, "products"], [/^\/product\/(\d+)$/, "product"],
  [/^\/locations$/, "locations"], [/^\/location\/(\d+)$/, "location"], [/^\/movements$/, "movements"], [/^\/ops$/, "ops"], [/^\/op\/(\d+)$/, "op"], [/^\/reconcile$/, "reconcile"], [/^\/setup$/, "setup"]];

async function route() {
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const args = Object.fromEntries(new URLSearchParams(qs || ""));
  for (const a of document.querySelectorAll("nav a")) a.classList.toggle("active", a.getAttribute("href").slice(1).split("?")[0] === path || (path.startsWith("/so") && a.getAttribute("href") === "#/sales") || (path.startsWith("/po") && a.getAttribute("href") === "#/purchases") || (path.startsWith("/product") && a.getAttribute("href") === "#/products"));
  for (const [rx, name] of ROUTES) {
    const m = path.match(rx);
    if (m) {
      try { await views[name](args, m[1]); }
      catch (e) { main.innerHTML = `<div class="err">Could not load this page: ${esc(e.message)}</div><p><a href="#/">Back to dashboard</a></p>`; }
      return;
    }
  }
  main.innerHTML = `<div class="empty">Unknown page. <a href="#/">Dashboard</a></div>`;
}
window.addEventListener("hashchange", route);

let gPending = false;
document.addEventListener("keydown", (e) => {
  if (e.target.matches("input,textarea,select")) { if (e.key === "Escape") e.target.blur(); return; }
  if (e.key === "/") { const s = $("input[type=search]"); if (s) { e.preventDefault(); s.focus(); } return; }
  if (e.key === "g") { gPending = true; setTimeout(() => (gPending = false), 1200); return; }
  if (gPending) { const a = $(`nav a[data-k="${e.key}"]`); if (a) location.hash = a.getAttribute("href"); gPending = false; }
});

api("/api/identity").then((id) => { const w = $("#ws"); w.textContent = id.workspace + " data"; w.className = `badge ws-${id.workspace}`; }).catch(() => {});
route();
