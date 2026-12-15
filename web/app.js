/* Warehouse-002 — Sonnet Rescue · vanilla JS single-page UI (no build step, no external assets) */
'use strict';

const App = { state: { master: null, route: [], query: {}, modal: null } };

const esc = (v) => String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = (n) => Number(n || 0).toLocaleString();
const fmtTime = (iso) => { if (!iso) return '—'; const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString(); };
const fmtDate = (d) => d || '—';
function localDate() {
  const d = new Date();
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}
const STATUS_CLASS = { DRAFT: 'gray', OPEN: 'blue', PARTIALLY_RECEIVED: 'amber', RECEIVED: 'green', FULFILLED: 'green', CANCELED: 'gray' };
const sbadge = (s) => `<span class="badge ${STATUS_CLASS[s] || 'gray'}">${esc(String(s || '').replace(/_/g, ' '))}</span>`;
const MTYPE_CLASS = { OPENING: 'gray', RECEIPT: 'green', SHIPMENT: 'blue', TRANSFER_OUT: 'amber', TRANSFER_IN: 'amber', RETURN: 'purple', ADJUSTMENT: 'teal' };
const mbadge = (t) => `<span class="badge ${MTYPE_CLASS[t] || 'gray'}">${esc(String(t || '').replace(/_/g, ' '))}</span>`;
const signed = (n) => (n > 0 ? '+' : '') + num(n);

async function api(method, path, body) {
  const opts = { method: method, headers: {} };
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(path, opts); }
  catch (e) {
    const err = new Error('Cannot reach the local Warehouse-002 server. Check that it is running, then retry — this action is safe to retry.');
    err.code = 'NETWORK'; throw err;
  }
  let data = null;
  const text = await res.text();
  if (text) { try { data = JSON.parse(text); } catch (e) { data = null; } }
  if (!res.ok) {
    const info = (data && data.error) ? data.error : { code: 'HTTP_' + res.status, message: 'Request failed (' + res.status + ').' };
    const err = new Error(info.message || 'Request failed');
    err.code = info.code; err.details = info.details; err.status = res.status;
    throw err;
  }
  return data;
}

function toast(message, kind) {
  const root = document.getElementById('toast-root');
  const el = document.createElement('div');
  el.className = 'toast ' + (kind || 'ok');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), kind === 'error' ? 6500 : 3800);
}

function pageHead(title, subtitle, actionsHtml) {
  return '<div class="page-head"><div><h2>' + esc(title) + '</h2><p>' + esc(subtitle || '') + '</p></div>' +
    '<div class="actions">' + (actionsHtml || '') + '</div></div>';
}
function emptyState(title, text) {
  return '<div class="empty"><strong>' + esc(title) + '</strong>' + esc(text || '') + '</div>';
}
function field(label, inputHtml, hint) {
  return '<div class="field"><label>' + esc(label) + '</label>' + inputHtml + (hint ? '<span class="hint">' + esc(hint) + '</span>' : '') + '</div>';
}
function productOptions(products, selectedId, includeInactive) {
  return products.filter((p) => includeInactive || p.active || p.id === Number(selectedId)).map((p) =>
    '<option value="' + p.id + '"' + (Number(selectedId) === p.id ? ' selected' : '') + '>' +
    esc(p.sku + ' — ' + p.name + ' (' + p.unit + ')') + '</option>').join('');
}
function locationOptions(locations, selectedId) {
  return locations.filter((l) => l.active).map((l) =>
    '<option value="' + l.id + '"' + (Number(selectedId) === l.id ? ' selected' : '') + '>' + esc(l.code + ' — ' + l.name) + '</option>').join('');
}

function openModal(opts) {
  App.state.modal = opts;
  const key = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : 'k-' + Date.now() + '-' + Math.random().toString(36).slice(2);
  document.getElementById('modal-root').innerHTML =
    '<div class="modal-backdrop" onclick="if(event.target===this)App.closeModal()">' +
    '<div class="modal ' + (opts.wide ? 'wide' : '') + '" role="dialog" aria-modal="true">' +
    '<div class="modal-head"><h3>' + esc(opts.title) + '</h3>' +
    '<button type="button" class="btn sm" onclick="App.closeModal()">Close</button></div>' +
    '<form id="modal-form" data-idem-key="' + esc(key) + '" onsubmit="App.submitModal(event)" novalidate>' +
    '<div class="modal-body"><div id="modal-error" class="form-error" style="display:none"></div>' + opts.body + '</div>' +
    '<div class="modal-foot"><button type="button" class="btn" onclick="App.closeModal()">Cancel</button>' +
    (opts.hideSubmit ? '' : '<button type="submit" id="modal-submit" class="btn primary">' + esc(opts.submitLabel || 'Save') + '</button>') +
    '</div></form></div></div>';
  const first = document.querySelector('#modal-form input:not([type=hidden]), #modal-form select, #modal-form textarea');
  if (first) setTimeout(() => first.focus(), 40);
}
App.closeModal = function () { App.state.modal = null; document.getElementById('modal-root').innerHTML = ''; };
App.submitModal = async function (ev) {
  ev.preventDefault();
  const opts = App.state.modal;
  if (!opts) return;
  const form = document.getElementById('modal-form');
  const errBox = document.getElementById('modal-error');
  const btn = document.getElementById('modal-submit');
  const fd = new FormData(form);
  const key = form.dataset.idemKey;   // kept across failed attempts so retries reuse the same durable key
  errBox.style.display = 'none';
  if (btn) { btn.disabled = true; btn.textContent = 'Working…'; }
  try {
    const result = await opts.onSubmit(fd, key, form);
    App.closeModal();
    if (opts.after) { await opts.after(result); } else { await App.refresh(); }
  } catch (err) {
    errBox.textContent = err.message + (err.code ? '  [' + err.code + ']' : '');
    errBox.style.display = 'block';
    form.dataset.idemKey = key;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = opts.submitLabel || 'Save'; }
  }
};

function lineRowHtml(products, productId, qty) {
  return '<div class="line-row"><select name="line_product" required>' + productOptions(products, productId) + '</select>' +
    '<input type="number" name="line_qty" min="1" step="1" value="' + esc(qty || 1) + '" required aria-label="Quantity">' +
    '<button type="button" class="btn sm danger" onclick="this.parentNode.remove()" aria-label="Remove line">×</button></div>';
}
function linesEditorHtml(products, lines) {
  lines = (lines && lines.length) ? lines : [{ product_id: '', quantity: 1 }];
  return '<div id="line-rows">' + lines.map((l) => lineRowHtml(products, l.product_id, l.quantity)).join('') + '</div>' +
    '<button type="button" class="btn sm" onclick="App.addLineRow()">+ Add line</button>';
}
App.addLineRow = function () {
  const wrap = document.getElementById('line-rows');
  if (!wrap || !App.state.master) return;
  wrap.insertAdjacentHTML('beforeend', lineRowHtml(App.state.master.products, '', 1));
};
function readLines(fd) {
  const products = fd.getAll('line_product');
  const qtys = fd.getAll('line_qty');
  const lines = [];
  for (let i = 0; i < products.length; i++) {
    const pid = products[i];
    const q = qtys[i];
    if (!pid && (!q || q === '1')) continue;
    lines.push({ product_id: Number(pid), quantity: Number(q) });
  }
  return lines;
}
async function master(force) {
  if (!App.state.master || force) { App.state.master = await api('GET', '/api/master'); }
  return App.state.master;
}

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const qIndex = raw.indexOf('?');
  const pathPart = qIndex >= 0 ? raw.slice(0, qIndex) : raw;
  const queryPart = qIndex >= 0 ? raw.slice(qIndex + 1) : '';
  const query = {};
  new URLSearchParams(queryPart).forEach((v, k) => { query[k] = v; });
  return { parts: pathPart.split('/').filter(Boolean), query: query };
}
App.go = function (hash) { location.hash = hash; };
App.refresh = async function () { try { await master(true); } catch (e) { /* keep old master */ } await render(); };

async function render() {
  const parsed = parseHash();
  App.state.route = parsed.parts;
  App.state.query = parsed.query;
  const top = parsed.parts[0] || 'dashboard';
  const navFor = { product: 'inventory', location: 'inventory', 'purchase-order': 'purchasing', 'sales-order': 'sales' }[top] || top;
  document.querySelectorAll('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.view === navFor));
  const el = document.getElementById('view');
  try {
    if (top === 'dashboard') await App.viewDashboard(el);
    else if (top === 'inventory') await App.viewInventory(el, parsed);
    else if (top === 'product') await App.viewProduct(el, Number(parsed.parts[1]));
    else if (top === 'location') await App.viewLocation(el, Number(parsed.parts[1]));
    else if (top === 'purchasing') await App.viewPurchasing(el, parsed.query);
    else if (top === 'purchase-order') await App.viewPurchaseOrder(el, Number(parsed.parts[1]));
    else if (top === 'sales') await App.viewSales(el, parsed.query);
    else if (top === 'sales-order') await App.viewSalesOrder(el, Number(parsed.parts[1]));
    else if (top === 'returns') await App.viewReturns(el);
    else if (top === 'ledger') await App.viewLedger(el, parsed.query);
    else if (top === 'reconciliation') await App.viewReconciliation(el);
    else el.innerHTML = pageHead('Not found', '') + emptyState('Unknown page', 'Use the navigation on the left.');
  } catch (err) {
    el.innerHTML = pageHead('Could not load this view', '') +
      '<div class="banner bad">' + esc(err.message) + (err.code ? ' [' + esc(err.code) + ']' : '') + '</div>' +
      '<button class="btn" onclick="App.refresh()">Retry</button>';
  }
}

function movementRow(m) {
  return '<tr><td class="small muted mono">#' + m.id + '</td><td class="small">' + esc(fmtTime(m.created_at)) + '</td>' +
    '<td>' + mbadge(m.movement_type) + '</td><td><b>' + esc(m.sku) + '</b> <span class="muted">' + esc(m.product_name) + '</span></td>' +
    '<td>' + esc(m.location_code) + '</td><td class="num"><b>' + signed(m.qty_delta) + '</b></td>' +
    '<td class="small">' + esc(m.reference) + '</td><td class="small muted">' + esc(m.note) + '</td></tr>';
}
function movementTable(movements) {
  if (!movements || !movements.length) return emptyState('No stock movements', 'Movements appear here as soon as stock is received, shipped, transferred, returned or adjusted.');
  return '<div class="table-wrap"><table><thead><tr><th>ID</th><th>When</th><th>Type</th><th>Item</th><th>Bin</th><th class="num">Qty Δ</th><th>Reference</th><th>Note</th></tr></thead><tbody>' +
    movements.map(movementRow).join('') + '</tbody></table></div>';
}

App.viewDashboard = async function (el) {
  const s = await api('GET', '/api/summary');
  const inv = s.inventory;
  const rec = s.reconciliation;
  let html = pageHead('Manager dashboard', 'Live stock, urgent exceptions and floor work queues from local SQLite.');
  html += '<div class="grid kpis">' +
    '<div class="kpi"><div class="label">On hand</div><div class="value">' + num(inv.on_hand) + '</div><div class="sub">' + num(inv.products) + ' SKUs · ' + num(inv.locations) + ' bins</div></div>' +
    '<div class="kpi"><div class="label">Reserved</div><div class="value">' + num(inv.reserved) + '</div><div class="sub">owned by open sales orders</div></div>' +
    '<div class="kpi good"><div class="label">Available</div><div class="value">' + num(inv.available) + '</div><div class="sub">on hand − reserved</div></div>' +
    '<div class="kpi ' + (s.backordered_units > 0 ? 'warn' : '') + '"><div class="label">Backordered</div><div class="value">' + num(s.backordered_units) + '</div><div class="sub">' + s.backordered_orders.length + ' open order(s) short</div></div>' +
    '<div class="kpi ' + (s.low_stock_count > 0 ? 'warn' : 'good') + '"><div class="label">Low stock</div><div class="value">' + num(s.low_stock_count) + '</div><div class="sub">on hand ≤ reorder point</div></div>' +
    '<div class="kpi ' + (s.overdue_orders.length + s.overdue_pos.length > 0 ? 'bad' : 'good') + '"><div class="label">Overdue</div><div class="value">' + num(s.overdue_orders.length + s.overdue_pos.length) + '</div><div class="sub">sales + purchase orders</div></div>' +
    '<div class="kpi ' + (rec.ok ? 'good' : 'bad') + '"><div class="label">Reconciliation</div><div class="value">' + (rec.ok ? 'OK' : rec.issue_count + ' issue' + (rec.issue_count === 1 ? '' : 's')) + '</div><div class="sub">projection vs ledger</div></div>' +
    '</div>';
  html += rec.ok
    ? '<div class="banner ok"><b>Ledger reconciled.</b> Stock balances and reservations match the immutable movement and reservation logs. Checked ' + esc(fmtTime(rec.checked_at)) + '.</div>'
    : '<div class="banner bad"><b>Reconciliation found ' + rec.issue_count + ' discrepancy(ies).</b> Open <a href="#/reconciliation">Reconciliation</a> to inspect evidence. Nothing is repaired automatically.</div>';
  if (s.low_stock_count) {
    html += '<div class="card"><div class="card-head"><h3>Low stock</h3><a class="btn sm" href="#/inventory?low=1">Open inventory</a></div>' +
      '<div class="table-wrap"><table><thead><tr><th>SKU</th><th>Product</th><th class="num">On hand</th><th class="num">Reserved</th><th class="num">Available</th><th class="num">Reorder pt</th><th></th></tr></thead><tbody>' +
      s.low_stock.map((p) => '<tr><td><b>' + esc(p.sku) + '</b></td><td>' + esc(p.name) + '</td><td class="num">' + num(p.on_hand) + '</td><td class="num">' + num(p.reserved) + '</td><td class="num">' + num(p.available) + '</td><td class="num">' + num(p.reorder_point) + '</td>' +
        '<td><button class="btn sm" onclick="App.go(\'#/product/' + p.id + '\')">Details</button></td></tr>').join('') +
      '</tbody></table></div></div>';
  }
  el.innerHTML = html + '<div id="dash-queues"></div><div id="dash-recent"></div>';
  renderDashboardQueues(document.getElementById('dash-queues'), s);
  document.getElementById('dash-recent').innerHTML = '<div class="card"><div class="card-head"><h3>Recent stock movements</h3><a class="btn sm" href="#/ledger">Full ledger</a></div>' + movementTable(s.recent_movements) + '</div>';
};

function renderDashboardQueues(el, s) {
  let html = '<div class="grid cols-2">';
  html += '<div class="card"><div class="card-head"><h3>Receiving queue</h3><a class="btn sm" href="#/purchasing?queue=receiving">All open POs</a></div>' +
    (s.receiving_queue.length ? '<div class="table-wrap"><table><thead><tr><th>PO</th><th>Supplier</th><th>Expected</th><th class="num">Outstanding</th><th></th></tr></thead><tbody>' +
      s.receiving_queue.map((p) => '<tr><td><a href="#/purchase-order/' + p.id + '">' + esc(p.po_number) + '</a> ' + (p.overdue ? '<span class="badge red">OVERDUE</span>' : '') + '</td><td>' + esc(p.supplier_name) + '</td><td>' + esc(fmtDate(p.expected_date)) + '</td><td class="num">' + num(p.outstanding) + '</td>' +
        '<td><button class="btn sm primary" onclick="App.openReceiveModal(' + p.id + ')">Receive</button></td></tr>').join('') +
      '</tbody></table></div>' : emptyState('Nothing to receive', 'Purchase orders with outstanding quantities appear here.')) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Shipping queue</h3><a class="btn sm" href="#/sales?queue=shipping">All reserved orders</a></div>' +
    (s.shipping_queue.length ? '<div class="table-wrap"><table><thead><tr><th>Order</th><th>Customer</th><th>Due</th><th class="num">Reserved</th><th></th></tr></thead><tbody>' +
      s.shipping_queue.map((o) => '<tr><td><a href="#/sales-order/' + o.id + '">' + esc(o.order_number) + '</a> ' + (o.overdue ? '<span class="badge red">OVERDUE</span>' : '') + '</td><td>' + esc(o.customer_name) + '</td><td>' + esc(fmtDate(o.due_date)) + '</td><td class="num">' + num(o.reserved) + '</td>' +
        '<td><button class="btn sm primary" onclick="App.openShipModal(' + o.id + ')">Ship</button></td></tr>').join('') +
      '</tbody></table></div>' : emptyState('Nothing reserved to ship', 'Allocate stock to open sales orders to populate this queue.')) + '</div>';
  html += '</div><div class="grid cols-2">';
  html += '<div class="card"><div class="card-head"><h3>Backordered demand</h3><a class="btn sm" href="#/sales?queue=backordered">Open backorders</a></div>' +
    (s.backordered_orders.length ? '<ul class="list-plain">' + s.backordered_orders.map((o) =>
      '<li><span><a href="#/sales-order/' + o.id + '"><b>' + esc(o.order_number) + '</b></a> · ' + esc(o.customer_name) + (o.overdue ? ' <span class="badge red">OVERDUE</span>' : '') + '</span>' +
      '<span><span class="badge amber">' + num(o.backordered) + ' short</span> <span class="muted small">reserved ' + num(o.reserved) + ' / remaining ' + num(o.remaining) + '</span></span></li>').join('') + '</ul>'
      : emptyState('No backorders', 'Every open order line has enough stock reserved.')) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Overdue work</h3></div>' +
    ((s.overdue_orders.length + s.overdue_pos.length) ? '<ul class="list-plain">' +
      s.overdue_orders.map((o) => '<li><span><span class="badge red">SALES</span> <a href="#/sales-order/' + o.id + '">' + esc(o.order_number) + '</a> · ' + esc(o.customer_name) + '</span><span class="muted small">due ' + esc(fmtDate(o.due_date)) + '</span></li>').join('') +
      s.overdue_pos.map((p) => '<li><span><span class="badge red">PURCHASE</span> <a href="#/purchase-order/' + p.id + '">' + esc(p.po_number) + '</a> · ' + esc(p.supplier_name) + '</span><span class="muted small">expected ' + esc(fmtDate(p.expected_date)) + '</span></li>').join('') + '</ul>'
      : emptyState('Nothing overdue', 'Open orders with a past due/expected date appear here.')) + '</div>';
  html += '</div>';
  el.innerHTML = html;
}

App.searchInventory = function (ev) {
  ev.preventDefault();
  const q = document.getElementById('inv-search').value.trim();
  const tab = App.state.query.tab || 'products';
  App.go('#/inventory?tab=' + tab + (q ? '&search=' + encodeURIComponent(q) : ''));
};
App.viewInventory = async function (el, parsed) {
  const q = parsed.query;
  const tab = q.tab === 'locations' ? 'locations' : 'products';
  const search = q.search || '';
  const lowOnly = q.low === '1';
  let products = [];
  if (tab === 'products') {
    const qs = new URLSearchParams();
    if (search) qs.set('search', search);
    if (lowOnly) qs.set('low', '1');
    products = await api('GET', '/api/products' + (qs.toString() ? '?' + qs.toString() : ''));
  }
  const locations = await api('GET', '/api/locations');
  let html = pageHead('Inventory', 'Stock by SKU and bin, with reservations and physical balances.',
    '<button class="btn" onclick="App.openProductModal()">+ New product</button>' +
    '<button class="btn" onclick="App.openLocationModal()">+ New bin location</button>' +
    '<button class="btn" onclick="App.openTransferModal()">Transfer stock</button>' +
    '<button class="btn" onclick="App.openAdjustModal()">Adjust quantity</button>');
  html += '<div class="tabs"><a class="tab ' + (tab === 'products' ? 'active' : '') + '" href="#/inventory?tab=products' + (search ? '&search=' + encodeURIComponent(search) : '') + '">Products (' + (tab === 'products' ? products.length : '…') + ')</a>' +
    '<a class="tab ' + (tab === 'locations' ? 'active' : '') + '" href="#/inventory?tab=locations">Bin locations (' + locations.length + ')</a></div>';
  if (tab === 'products') {
    html += '<div class="card"><form class="actions" onsubmit="App.searchInventory(event)" style="margin-bottom:12px">' +
      '<input id="inv-search" type="search" placeholder="Search SKU or product name…" value="' + esc(search) + '" style="padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;min-width:240px">' +
      '<button class="btn" type="submit">Search</button>' +
      '<a class="btn" href="#/inventory?tab=products' + (search ? '&search=' + encodeURIComponent(search) : '') + '&low=1">' + (lowOnly ? 'Showing low stock ✓' : 'Low stock only') + '</a>' +
      (search || lowOnly ? '<a class="btn" href="#/inventory?tab=products">Clear filters</a>' : '') + '</form>' +
      (products.length ? '<div class="table-wrap"><table><thead><tr><th>SKU</th><th>Product</th><th>Unit</th><th class="num">On hand</th><th class="num">Reserved</th><th class="num">Available</th><th class="num">Reorder pt</th><th>Status</th><th></th></tr></thead><tbody>' +
        products.map((p) => '<tr><td><b>' + esc(p.sku) + '</b></td><td>' + esc(p.name) + '</td><td>' + esc(p.unit) + '</td>' +
          '<td class="num">' + num(p.on_hand) + '</td><td class="num">' + num(p.reserved) + '</td><td class="num">' + num(p.available) + '</td><td class="num">' + num(p.reorder_point) + '</td>' +
          '<td>' + (p.stockout ? '<span class="badge red">STOCKOUT</span> ' : '') + (p.low_stock ? '<span class="badge amber">LOW STOCK</span>' : (p.stockout ? '' : '<span class="badge green">OK</span>')) + '</td>' +
          '<td><button class="btn sm" onclick="App.go(\'#/product/' + p.id + '\')">Open</button> ' +
          '<button class="btn sm" onclick="App.openAdjustModal(' + p.id + ')">Adjust</button></td></tr>').join('') +
        '</tbody></table></div>' : emptyState(search || lowOnly ? 'No matching products' : 'No products yet', search || lowOnly ? 'Try a different SKU/name or clear the filter.' : 'Create a product to get started.')) + '</div>';
  } else {
    html += '<div class="card">' + (locations.length ? '<div class="table-wrap"><table><thead><tr><th>Bin</th><th>Name</th><th>Description</th><th class="num">On hand</th><th class="num">Reserved</th><th class="num">Available</th><th class="num">Stocked SKUs</th><th></th></tr></thead><tbody>' +
      locations.map((l) => '<tr><td><b>' + esc(l.code) + '</b></td><td>' + esc(l.name) + '</td><td class="muted">' + esc(l.description) + '</td><td class="num">' + num(l.on_hand) + '</td><td class="num">' + num(l.reserved) + '</td><td class="num">' + num(l.available) + '</td><td class="num">' + num(l.stocked_skus) + '</td>' +
        '<td><button class="btn sm" onclick="App.go(\'#/location/' + l.id + '\')">Open</button> ' +
        '<button class="btn sm" onclick="App.openTransferModal(null, ' + l.id + ')">Transfer</button></td></tr>').join('') +
      '</tbody></table></div>' : emptyState('No bin locations', 'Create a bin location to store stock.')) + '</div>';
  }
  el.innerHTML = html;
};

App.viewProduct = async function (el, id) {
  const p = await api('GET', '/api/products/' + id);
  const movements = await api('GET', '/api/movements?limit=60&product_id=' + id);
  let html = pageHead(p.sku + ' — ' + p.name, 'Unit: ' + p.unit + ' · reorder point ' + p.reorder_point +
    (p.low_stock ? ' · LOW STOCK' : '') + (p.stockout ? ' · STOCKOUT' : ''),
    '<a class="btn" href="#/inventory">← Inventory</a>' +
    '<button class="btn" onclick="App.openProductModal(' + p.id + ')">Edit product</button>' +
    '<button class="btn" onclick="App.openAdjustModal(' + p.id + ')">Adjust quantity</button>' +
    '<button class="btn" onclick="App.openTransferModal(' + p.id + ')">Transfer stock</button>');
  html += '<div class="summary-strip">' +
    '<span class="chip">On hand <b>' + num(p.on_hand) + '</b></span>' +
    '<span class="chip">Reserved <b>' + num(p.reserved) + '</b></span>' +
    '<span class="chip">Available <b>' + num(p.available) + '</b></span>' +
    '<span class="chip">Reorder point <b>' + num(p.reorder_point) + '</b></span>' +
    (p.low_stock ? '<span class="badge amber">LOW STOCK</span>' : '') + (p.stockout ? '<span class="badge red">STOCKOUT</span>' : '') + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Stock by bin</h3></div><div class="table-wrap"><table><thead><tr><th>Bin</th><th>Name</th><th class="num">On hand</th><th class="num">Reserved</th><th class="num">Available</th><th></th></tr></thead><tbody>' +
    p.stock_by_location.map((s) => '<tr><td><b>' + esc(s.location_code) + '</b></td><td>' + esc(s.location_name) + '</td><td class="num">' + num(s.on_hand) + '</td><td class="num">' + num(s.reserved) + '</td><td class="num">' + num(s.available) + '</td>' +
      '<td><button class="btn sm" onclick="App.openTransferModal(' + p.id + ', ' + s.location_id + ')">Transfer from here</button></td></tr>').join('') +
    '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Active reservations (where this stock is reserved)</h3></div>' +
    (p.active_allocations.length ? '<div class="table-wrap"><table><thead><tr><th>Order</th><th>Customer</th><th>Line</th><th>Bin</th><th class="num">Reserved qty</th></tr></thead><tbody>' +
      p.active_allocations.map((a) => '<tr><td><a href="#/sales-order/' + a.order_id + '">' + esc(a.order_number) + '</a></td><td>' + esc(a.customer_name) + '</td><td class="num">' + a.order_line_id + '</td><td>' + esc(a.location_code) + '</td><td class="num"><b>' + num(a.qty) + '</b></td></tr>').join('') +
      '</tbody></table></div>' : emptyState('No active reservations', 'Unreserved units are available for allocation or transfer.')) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Stock movement history for ' + esc(p.sku) + '</h3><a class="btn sm" href="#/ledger">Open ledger</a></div>' + movementTable(movements) + '</div>';
  el.innerHTML = html;
};

App.viewLocation = async function (el, id) {
  const l = await api('GET', '/api/locations/' + id);
  const movements = await api('GET', '/api/movements?limit=60&location_id=' + id);
  let html = pageHead(l.code + ' — ' + l.name, l.description || 'Bin location detail',
    '<a class="btn" href="#/inventory?tab=locations">← Bin locations</a>' +
    '<button class="btn" onclick="App.openTransferModal(null, ' + l.id + ')">Transfer from here</button>');
  html += '<div class="summary-strip"><span class="chip">On hand <b>' + num(l.on_hand) + '</b></span><span class="chip">Reserved <b>' + num(l.reserved) + '</b></span><span class="chip">Available <b>' + num(l.available) + '</b></span></div>';
  html += '<div class="card"><div class="card-head"><h3>Stock stored here</h3></div><div class="table-wrap"><table><thead><tr><th>SKU</th><th>Product</th><th>Unit</th><th class="num">On hand</th><th class="num">Reserved</th><th class="num">Available</th><th></th></tr></thead><tbody>' +
    l.stock.map((s) => '<tr><td><b>' + esc(s.sku) + '</b></td><td>' + esc(s.name) + '</td><td>' + esc(s.unit) + '</td><td class="num">' + num(s.on_hand) + '</td><td class="num">' + num(s.reserved) + '</td><td class="num">' + num(s.available) + '</td>' +
      '<td><button class="btn sm" onclick="App.go(\'#/product/' + s.product_id + '\')">Open SKU</button></td></tr>').join('') +
    '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Movements at ' + esc(l.code) + '</h3></div>' + movementTable(movements) + '</div>';
  el.innerHTML = html;
};

App.openProductModal = async function (id) {
  const m = await master(true);
  const p = id ? m.products.find((x) => x.id === Number(id)) : null;
  openModal({
    title: p ? ('Edit product ' + p.sku) : 'New product', submitLabel: p ? 'Save product' : 'Create product',
    body: '<div class="form-grid">' +
      field('SKU *', '<input name="sku" required maxlength="64" value="' + esc(p ? p.sku : '') + '" placeholder="e.g. W-100">') +
      field('Name *', '<input name="name" required maxlength="120" value="' + esc(p ? p.name : '') + '">') +
      field('Unit *', '<input name="unit" required maxlength="24" value="' + esc(p ? p.unit : 'each') + '">') +
      field('Reorder point', '<input name="reorder_point" type="number" min="0" step="1" value="' + (p ? p.reorder_point : 0) + '">', 'Low stock when total on hand ≤ this value (0 disables).') +
      '</div>',
    onSubmit: async (fd, key) => {
      const body = { sku: fd.get('sku'), name: fd.get('name'), unit: fd.get('unit'), reorder_point: Number(fd.get('reorder_point') || 0) };
      if (p) return api('PUT', '/api/products/' + p.id, body);
      return api('POST', '/api/products', body);
    },
    after: async (res) => { toast('Product ' + res.sku + ' saved.', 'ok'); await App.refresh(); }
  });
};

App.openLocationModal = async function () {
  openModal({
    title: 'New bin location', submitLabel: 'Create bin',
    body: '<div class="form-grid">' +
      field('Bin code *', '<input name="code" required maxlength="32" placeholder="e.g. D-01">') +
      field('Name *', '<input name="name" required maxlength="120" placeholder="Aisle D — Reserve">') +
      field('Description', '<input name="description" maxlength="300">') +
      '</div>',
    onSubmit: async (fd) => api('POST', '/api/locations', { code: fd.get('code'), name: fd.get('name'), description: fd.get('description') }),
    after: async (res) => { toast('Bin location ' + res.code + ' created.', 'ok'); await App.refresh(); }
  });
};

App.openTransferModal = async function (productId, fromId) {
  const m = await master(true);
  openModal({
    title: 'Transfer available stock between bins', submitLabel: 'Post transfer',
    body: '<div class="banner info">Only unreserved stock can move. Reserved units keep their bin and order ownership.</div><div class="form-grid">' +
      field('Product *', '<select name="product_id" required>' + productOptions(m.products, productId) + '</select>') +
      field('From bin *', '<select name="from_location_id" required>' + locationOptions(m.locations, fromId) + '</select>') +
      field('To bin *', '<select name="to_location_id" required>' + locationOptions(m.locations, null) + '</select>') +
      field('Quantity *', '<input name="quantity" type="number" min="1" step="1" required value="1">') +
      field('Reason', '<input name="reason" maxlength="500" placeholder="e.g. rebalance for picking">') +
      '</div><p class="hint">The two ledger entries (TRANSFER_OUT / TRANSFER_IN) are posted atomically and conserve total physical stock.</p>',
    onSubmit: async (fd, key, form) => api('POST', '/api/transfers', {
      idempotency_key: key, product_id: Number(fd.get('product_id')),
      from_location_id: Number(fd.get('from_location_id')), to_location_id: Number(fd.get('to_location_id')),
      quantity: Number(fd.get('quantity')), reason: fd.get('reason')
    }),
    after: async (res) => { toast('Transfer ' + res.transfer.transfer_no + ' posted.', 'ok'); await App.refresh(); }
  });
};

App.openAdjustModal = async function (productId, locationId) {
  const m = await master(true);
  openModal({
    title: 'Adjust stock quantity', submitLabel: 'Post adjustment',
    body: '<div class="banner warn">Adjustments require a reason and can never push on-hand below reserved units or below zero. Each one posts an auditable ADJUSTMENT movement.</div><div class="form-grid">' +
      field('Product *', '<select name="product_id" required>' + productOptions(m.products, productId) + '</select>') +
      field('Bin *', '<select name="location_id" required>' + locationOptions(m.locations, locationId) + '</select>') +
      field('Quantity change *', '<input name="qty_delta" type="number" step="1" required placeholder="positive or negative, not 0">', 'Use +N for found stock, −N for shrinkage/damage.') +
      field('Reason *', '<input name="reason" required maxlength="500" placeholder="e.g. cycle count correction">') +
      '</div>',
    onSubmit: async (fd, key) => api('POST', '/api/adjustments', {
      idempotency_key: key, product_id: Number(fd.get('product_id')), location_id: Number(fd.get('location_id')),
      qty_delta: Number(fd.get('qty_delta')), reason: fd.get('reason')
    }),
    after: async (res) => {
      toast('Adjustment ' + res.adjustment.adjustment_no + ' posted (' + signed(res.adjustment.qty_delta) + ').', 'ok');
      await App.refresh();
    }
  });
};

App.viewPurchasing = async function (el, query) {
  const qs = new URLSearchParams();
  if (query.queue) qs.set('queue', query.queue);
  if (query.status) qs.set('status', query.status);
  const pos = await api('GET', '/api/purchase-orders' + (qs.toString() ? '?' + qs.toString() : ''));
  const active = query.queue === 'receiving' ? 'receiving' : (query.status || 'all');
  const chip = (key, label, href) => '<a class="tab ' + (active === key ? 'active' : '') + '" href="' + href + '">' + label + '</a>';
  let html = pageHead('Purchasing', 'Purchase orders, outstanding quantities and receiving history.',
    '<button class="btn" onclick="App.openSupplierModal()">+ New supplier</button>' +
    '<button class="btn primary" onclick="App.openPOModal()">+ New purchase order</button>');
  html += '<div class="tabs">' + chip('all', 'All', '#/purchasing') + chip('receiving', 'Receiving queue', '#/purchasing?queue=receiving') +
    chip('DRAFT', 'Drafts', '#/purchasing?status=DRAFT') + chip('OPEN', 'Open', '#/purchasing?status=OPEN') +
    chip('RECEIVED', 'Received', '#/purchasing?status=RECEIVED') + chip('CANCELED', 'Canceled', '#/purchasing?status=CANCELED') + '</div>';
  html += '<div class="card">' + (pos.length ? '<div class="table-wrap"><table><thead><tr><th>PO</th><th>Supplier</th><th>Status</th><th>Expected</th><th class="num">Lines</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Outstanding</th><th></th></tr></thead><tbody>' +
    pos.map((p) => '<tr><td><a href="#/purchase-order/' + p.id + '"><b>' + esc(p.po_number) + '</b></a></td><td>' + esc(p.supplier_name) + '</td><td>' + sbadge(p.status) + '</td>' +
      '<td class="small">' + esc(fmtDate(p.expected_date)) + (p.overdue ? ' <span class="badge red">OVERDUE</span>' : '') + '</td>' +
      '<td class="num">' + num(p.line_count) + '</td><td class="num">' + num(p.ordered) + '</td><td class="num">' + num(p.received) + '</td><td class="num"><b>' + num(p.outstanding) + '</b></td>' +
      '<td><button class="btn sm" onclick="App.go(\'#/purchase-order/' + p.id + '\')">Open</button>' +
      ((p.status === 'OPEN' || p.status === 'PARTIALLY_RECEIVED') && p.outstanding > 0 ? ' <button class="btn sm primary" onclick="App.openReceiveModal(' + p.id + ')">Receive</button>' : '') + '</td></tr>').join('') +
    '</tbody></table></div>' : emptyState('No purchase orders in this filter', 'Create a purchase order or switch the filter.')) + '</div>';
  el.innerHTML = html;
};

App.postPurchaseOrder = async function (id) {
  try {
    const po = await api('POST', '/api/purchase-orders/' + id + '/post', {});
    toast('Purchase order ' + po.po_number + ' posted to OPEN.', 'ok');
    await App.refresh();
  } catch (err) { toast(err.message + (err.code ? ' [' + err.code + ']' : ''), 'error'); }
};
App.viewPurchaseOrder = async function (el, id) {
  const po = await api('GET', '/api/purchase-orders/' + id);
  const receivable = (po.status === 'OPEN' || po.status === 'PARTIALLY_RECEIVED') && po.totals.outstanding > 0;
  let actions = '<a class="btn" href="#/purchasing">← Purchasing</a>';
  if (po.status === 'DRAFT') {
    actions += '<button class="btn" onclick="App.openPOModal(' + po.id + ')">Edit draft</button>' +
      '<button class="btn primary" onclick="App.postPurchaseOrder(' + po.id + ')">Post purchase order</button>';
  }
  if (receivable) actions += '<button class="btn primary" onclick="App.openReceiveModal(' + po.id + ')">Receive stock</button>';
  if (po.status !== 'RECEIVED' && po.status !== 'CANCELED') actions += '<button class="btn danger" onclick="App.openCancelPOModal(' + po.id + ')">Cancel PO</button>';
  let html = pageHead(po.po_number + ' — ' + po.supplier_name, 'Purchase order · ' + po.supplier_code, actions);
  if (po.status === 'CANCELED') html += '<div class="banner warn"><b>Canceled.</b> ' + esc(po.cancel_reason || 'No reason recorded.') + ' Received stock stays in inventory.</div>';
  if (po.overdue) html += '<div class="banner bad"><b>Overdue.</b> Expected ' + esc(po.expected_date) + ' and ' + num(po.totals.outstanding) + ' unit(s) still outstanding.</div>';
  html += '<div class="card"><dl class="kv">' +
    '<dt>Status</dt><dd>' + sbadge(po.status) + '</dd>' +
    '<dt>Supplier</dt><dd>' + esc(po.supplier_name) + ' (' + esc(po.supplier_code) + ')</dd>' +
    '<dt>Expected date</dt><dd>' + esc(fmtDate(po.expected_date)) + '</dd>' +
    '<dt>Notes</dt><dd>' + esc(po.notes || '—') + '</dd>' +
    '<dt>Created</dt><dd>' + esc(fmtTime(po.created_at)) + '</dd></dl>' +
    '<div class="summary-strip" style="margin-top:12px"><span class="chip">Ordered <b>' + num(po.totals.ordered) + '</b></span><span class="chip">Received <b>' + num(po.totals.received) + '</b></span><span class="chip">Outstanding <b>' + num(po.totals.outstanding) + '</b></span></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Order lines</h3></div><div class="table-wrap"><table><thead><tr><th>#</th><th>SKU</th><th>Product</th><th class="num">Ordered</th><th class="num">Received</th><th class="num">Outstanding</th></tr></thead><tbody>' +
    po.lines.map((l) => '<tr><td>' + l.line_no + '</td><td><a href="#/product/' + l.product_id + '"><b>' + esc(l.sku) + '</b></a></td><td>' + esc(l.product_name) + ' <span class="muted">(' + esc(l.unit) + ')</span></td>' +
      '<td class="num">' + num(l.qty_ordered) + '</td><td class="num">' + num(l.qty_received) + '</td><td class="num"><b>' + num(l.qty_outstanding) + '</b></td></tr>').join('') + '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Receipt history</h3></div>' +
    (po.receipts.length ? po.receipts.map((r) => '<div class="section-title">' + esc(r.receipt_no) + ' · ' + esc(fmtTime(r.created_at)) + (r.note ? ' · ' + esc(r.note) : '') + '</div>' +
      '<div class="table-wrap"><table><thead><tr><th>PO line</th><th>SKU</th><th>Product</th><th>Bin</th><th class="num">Qty received</th></tr></thead><tbody>' +
      r.lines.map((x) => '<tr><td>' + x.line_no + '</td><td><b>' + esc(x.sku) + '</b></td><td>' + esc(x.product_name) + '</td><td>' + esc(x.location_code) + '</td><td class="num">+' + num(x.qty) + '</td></tr>').join('') +
      '</tbody></table></div>').join('') : emptyState('No receipts yet', 'Use “Receive stock” to record a full or partial receipt into a chosen bin.')) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Status history</h3></div><ul class="list-plain">' +
    po.events.map((e) => '<li><span><span class="badge teal">' + esc(e.event_type) + '</span> ' + esc(e.details) + '</span><span class="muted small">' + esc(fmtTime(e.created_at)) + '</span></li>').join('') + '</ul></div>';
  el.innerHTML = html;
};

App.openPOModal = async function (id) {
  const m = await master(true);
  const po = id ? await api('GET', '/api/purchase-orders/' + id) : null;
  const lines = po ? po.lines.map((l) => ({ product_id: l.product_id, quantity: l.qty_ordered })) : null;
  const suppliers = m.suppliers.filter((s) => s.active).map((s) =>
    '<option value="' + s.id + '"' + (po && po.supplier_id === s.id ? ' selected' : '') + '>' + esc(s.code + ' — ' + s.name) + '</option>').join('');
  openModal({
    wide: true, title: po ? 'Edit draft ' + po.po_number : 'New purchase order', submitLabel: po ? 'Save draft' : 'Save purchase order',
    body: '<div class="form-grid">' +
      field('Supplier *', '<select name="supplier_id" required>' + suppliers + '</select>') +
      field('Expected date', '<input type="date" name="expected_date" value="' + esc(po && po.expected_date ? po.expected_date : '') + '">') +
      '</div>' + field('Notes', '<textarea name="notes" rows="2" maxlength="1000">' + esc(po ? po.notes : '') + '</textarea>') +
      '<div class="section-title">Order lines</div>' + linesEditorHtml(m.products, lines) +
      (po ? '' : '<label style="display:flex;gap:8px;align-items:center;margin-top:12px"><input type="checkbox" name="post_now" checked style="width:auto"> Post immediately (draft → OPEN, ready to receive)</label>'),
    onSubmit: async (fd, key) => {
      const body = { supplier_id: Number(fd.get('supplier_id')), expected_date: fd.get('expected_date') || null, notes: fd.get('notes') || '', lines: readLines(fd) };
      if (!body.lines.length) throw new Error('Add at least one order line.');
      if (po) return api('PUT', '/api/purchase-orders/' + po.id, body);
      body.post_now = !!fd.get('post_now');
      body.idempotency_key = key;
      return api('POST', '/api/purchase-orders', body);
    },
    after: async (res) => {
      toast('Purchase order ' + res.po_number + ' saved (' + res.status + ').', 'ok');
      if (po) await App.refresh(); else App.go('#/purchase-order/' + res.id);
    }
  });
};

App.openReceiveModal = async function (id) {
  const po = await api('GET', '/api/purchase-orders/' + id);
  const m = await master(true);
  const openLines = po.lines.filter((l) => l.qty_outstanding > 0);
  if (!openLines.length) { toast('Nothing is outstanding on ' + po.po_number + '.', 'error'); return; }
  const rows = openLines.map((l) =>
    '<tr><td><b>' + esc(l.sku) + '</b><br><span class="muted small">' + esc(l.product_name) + '</span></td>' +
    '<td class="num">' + num(l.qty_outstanding) + '</td>' +
    '<td><input type="number" name="qty_' + l.id + '" min="0" max="' + l.qty_outstanding + '" step="1" value="0" style="width:90px;padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px" aria-label="Receive quantity"></td>' +
    '<td><select name="loc_' + l.id + '" style="padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px">' + locationOptions(m.locations, null) + '</select></td></tr>').join('');
  openModal({
    wide: true, title: 'Receive stock against ' + po.po_number, submitLabel: 'Post receipt',
    body: '<div class="banner info">Enter received quantities (0 = skip line). Receiving more than the outstanding quantity is rejected and the whole receipt rolls back. Receipts are idempotent: retrying after a failure cannot double-post.</div>' +
      '<div class="table-wrap"><table><thead><tr><th>SKU / product</th><th class="num">Outstanding</th><th>Receive qty</th><th>Into bin</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      field('Receipt note', '<input name="note" maxlength="500" placeholder="e.g. delivery note / pallet ref">'),
    onSubmit: async (fd, key) => {
      const lines = [];
      for (const l of openLines) {
        const qty = Number(fd.get('qty_' + l.id) || 0);
        if (qty > 0) lines.push({ po_line_id: l.id, quantity: qty, location_id: Number(fd.get('loc_' + l.id)) });
      }
      if (!lines.length) throw new Error('Enter a quantity greater than 0 for at least one line.');
      return api('POST', '/api/purchase-orders/' + id + '/receive', { idempotency_key: key, lines: lines, note: fd.get('note') || '' });
    },
    after: async (res) => {
      const qty = res.receipt.lines.reduce((a, x) => a + x.qty, 0);
      toast('Receipt ' + res.receipt.receipt_no + ' posted: ' + qty + ' unit(s) received. PO is ' + res.order.status + '.', 'ok');
      await App.refresh();
    }
  });
};

App.openCancelPOModal = async function (id) {
  const po = await api('GET', '/api/purchase-orders/' + id);
  openModal({
    title: 'Cancel ' + po.po_number, submitLabel: 'Cancel purchase order',
    body: '<div class="banner warn">The outstanding balance will be canceled. Stock already received remains in inventory and its receipts stay in history. This cannot be undone.</div>' +
      field('Reason', '<input name="reason" maxlength="500" placeholder="optional reason">'),
    onSubmit: async (fd, key) => api('POST', '/api/purchase-orders/' + id + '/cancel', { idempotency_key: key, reason: fd.get('reason') || '' }),
    after: async (res) => { toast('Purchase order ' + res.order.po_number + ' canceled.', 'ok'); await App.refresh(); }
  });
};

App.openSupplierModal = function () {
  openModal({
    title: 'New supplier', submitLabel: 'Create supplier',
    body: '<div class="form-grid">' +
      field('Supplier code *', '<input name="code" required maxlength="32" placeholder="e.g. SUP-003">') +
      field('Name *', '<input name="name" required maxlength="120" placeholder="Supplier legal name">') +
      field('Email', '<input name="email" type="email" maxlength="200" placeholder="orders@example.test">') +
      '</div>',
    onSubmit: async (fd) => api('POST', '/api/suppliers', { code: fd.get('code'), name: fd.get('name'), email: fd.get('email') || '' }),
    after: async (res) => { toast('Supplier ' + res.code + ' created.', 'ok'); await App.refresh(); }
  });
};

App.openCustomerModal = function () {
  openModal({
    title: 'New customer', submitLabel: 'Create customer',
    body: '<div class="form-grid">' +
      field('Customer code *', '<input name="code" required maxlength="32" placeholder="e.g. CUST-003">') +
      field('Name *', '<input name="name" required maxlength="120" placeholder="Customer legal name">') +
      field('Email', '<input name="email" type="email" maxlength="200" placeholder="buying@example.test">') +
      '</div>',
    onSubmit: async (fd) => api('POST', '/api/customers', { code: fd.get('code'), name: fd.get('name'), email: fd.get('email') || '' }),
    after: async (res) => { toast('Customer ' + res.code + ' created.', 'ok'); await App.refresh(); }
  });
};

App.viewSales = async function (el, query) {
  const qs = new URLSearchParams();
  if (query.queue) qs.set('queue', query.queue);
  if (query.status) qs.set('status', query.status);
  const orders = await api('GET', '/api/sales-orders' + (qs.toString() ? '?' + qs.toString() : ''));
  const active = query.queue || query.status || 'all';
  const chip = (key, label, href) => '<a class="tab ' + (active === key ? 'active' : '') + '" href="' + href + '">' + label + '</a>';
  let html = pageHead('Sales orders', 'Demand, reservations, shipments and cancellations.',
    '<button class="btn" onclick="App.openCustomerModal()">+ New customer</button>' +
    '<button class="btn primary" onclick="App.openSOModal()">+ New sales order</button>');
  html += '<div class="tabs">' + chip('all', 'All', '#/sales') + chip('shipping', 'Shipping queue', '#/sales?queue=shipping') +
    chip('backordered', 'Backordered', '#/sales?queue=backordered') + chip('OPEN', 'Open', '#/sales?status=OPEN') +
    chip('DRAFT', 'Drafts', '#/sales?status=DRAFT') + chip('FULFILLED', 'Fulfilled', '#/sales?status=FULFILLED') +
    chip('CANCELED', 'Canceled', '#/sales?status=CANCELED') + '</div>';
  html += '<div class="card">' + (orders.length ? '<div class="table-wrap"><table><thead><tr><th>Order</th><th>Customer</th><th>Status</th><th>Due</th><th class="num">Ordered</th><th class="num">Reserved</th><th class="num">Shipped</th><th class="num">Canceled</th><th class="num">Remaining</th><th class="num">Backordered</th><th></th></tr></thead><tbody>' +
    orders.map((o) => '<tr><td><a href="#/sales-order/' + o.id + '"><b>' + esc(o.order_number) + '</b></a></td><td>' + esc(o.customer_name) + '</td><td>' + sbadge(o.status) + '</td>' +
      '<td class="small">' + esc(fmtDate(o.due_date)) + (o.overdue ? ' <span class="badge red">OVERDUE</span>' : '') + '</td>' +
      '<td class="num">' + num(o.ordered) + '</td><td class="num">' + num(o.reserved) + '</td><td class="num">' + num(o.shipped) + '</td><td class="num">' + num(o.canceled) + '</td>' +
      '<td class="num">' + num(o.remaining) + '</td><td class="num">' + (o.backordered > 0 ? '<span class="badge amber">' + num(o.backordered) + ' short</span>' : '<span class="muted">0</span>') + '</td>' +
      '<td><button class="btn sm" onclick="App.go(\'#/sales-order/' + o.id + '\')">Open</button>' +
      (o.status === 'OPEN' && o.reserved > 0 ? ' <button class="btn sm primary" onclick="App.openShipModal(' + o.id + ')">Ship</button>' : '') + '</td></tr>').join('') +
    '</tbody></table></div>' : emptyState('No sales orders in this filter', 'Create a sales order or switch the filter.')) + '</div>';
  el.innerHTML = html;
};

const pendingActionKeys = {};
function actionKey(name) {
  if (!pendingActionKeys[name]) {
    pendingActionKeys[name] = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : 'k-' + Date.now() + '-' + Math.random().toString(36).slice(2);
  }
  return pendingActionKeys[name];
}
App.allocateOrder = async function (id) {
  const name = 'allocate:' + id;
  const key = actionKey(name);
  try {
    const res = await api('POST', '/api/sales-orders/' + id + '/allocate', { idempotency_key: key });
    delete pendingActionKeys[name];
    toast('Reserved ' + res.allocated_total + ' unit(s); ' + res.backordered_total + ' unit(s) remain backordered.', res.allocated_total > 0 ? 'ok' : 'error');
    await App.refresh();
  } catch (err) {
    toast(err.message + (err.code ? ' [' + err.code + ']' : '') + ' Retry is safe: the same operation key is reused.', 'error');
  }
};

App.viewSalesOrder = async function (el, id) {
  const o = await api('GET', '/api/sales-orders/' + id);
  let actions = '<a class="btn" href="#/sales">← Sales orders</a>';
  if (o.status === 'DRAFT') {
    actions += '<button class="btn" onclick="App.openSOModal(' + o.id + ')">Edit draft</button>' +
      '<button class="btn primary" onclick="App.postSalesOrder(' + o.id + ')">Post sales order</button>';
  }
  if (o.status === 'OPEN') {
    if (o.totals.backordered > 0) actions += '<button class="btn primary" onclick="App.allocateOrder(' + o.id + ')">Allocate available stock</button>';
    if (o.totals.reserved > 0) actions += '<button class="btn primary" onclick="App.openShipModal(' + o.id + ')">Ship reserved…</button>';
    actions += '<button class="btn danger" onclick="App.openCancelSOModal(' + o.id + ')">Cancel unshipped balance…</button>';
  }
  let html = pageHead(o.order_number + ' — ' + o.customer_name, 'Sales order · ' + o.customer_code, actions);
  if (o.status === 'CANCELED') html += '<div class="banner warn"><b>Canceled.</b> ' + esc(o.cancel_reason || 'No reason recorded.') + ' Completed shipments and their returns remain in history.</div>';
  if (o.overdue) html += '<div class="banner bad"><b>Overdue.</b> Due ' + esc(o.due_date) + ' with ' + num(o.totals.remaining) + ' unit(s) still unshipped.</div>';
  if (o.backordered) html += '<div class="banner warn"><b>Backordered.</b> ' + num(o.totals.backordered) + ' unit(s) of demand have no stock reserved yet.</div>';
  html += '<div class="card"><dl class="kv">' +
    '<dt>Status</dt><dd>' + sbadge(o.status) + '</dd>' +
    '<dt>Customer</dt><dd>' + esc(o.customer_name) + ' (' + esc(o.customer_code) + ')</dd>' +
    '<dt>Due date</dt><dd>' + esc(fmtDate(o.due_date)) + '</dd>' +
    '<dt>Notes</dt><dd>' + esc(o.notes || '—') + '</dd>' +
    '<dt>Created</dt><dd>' + esc(fmtTime(o.created_at)) + '</dd></dl>' +
    '<div class="summary-strip" style="margin-top:12px">' +
    '<span class="chip">Ordered <b>' + num(o.totals.ordered) + '</b></span>' +
    '<span class="chip">Reserved <b>' + num(o.totals.reserved) + '</b></span>' +
    '<span class="chip">Shipped <b>' + num(o.totals.shipped) + '</b></span>' +
    '<span class="chip">Canceled <b>' + num(o.totals.canceled) + '</b></span>' +
    '<span class="chip">Remaining demand <b>' + num(o.totals.remaining) + '</b></span>' +
    '<span class="chip">Backordered <b>' + num(o.totals.backordered) + '</b></span></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Line accounting</h3></div><div class="table-wrap"><table><thead><tr><th>#</th><th>SKU</th><th>Product</th><th class="num">Ordered</th><th class="num">Reserved</th><th class="num">Shipped</th><th class="num">Canceled</th><th class="num">Remaining</th><th class="num">Backordered</th></tr></thead><tbody>' +
    o.lines.map((l) => '<tr><td>' + l.line_no + '</td><td><a href="#/product/' + l.product_id + '"><b>' + esc(l.sku) + '</b></a></td><td>' + esc(l.product_name) + ' <span class="muted">(' + esc(l.unit) + ')</span></td>' +
      '<td class="num">' + num(l.qty_ordered) + '</td><td class="num">' + num(l.qty_reserved) + '</td><td class="num">' + num(l.qty_shipped) + '</td><td class="num">' + num(l.qty_canceled) + '</td>' +
      '<td class="num"><b>' + num(l.qty_remaining) + '</b></td><td class="num">' + (l.qty_backordered > 0 ? '<span class="badge amber">' + num(l.qty_backordered) + '</span>' : '0') + '</td></tr>').join('') +
    '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Active reservations by bin</h3></div>' +
    (o.allocations.length ? '<div class="table-wrap"><table><thead><tr><th>Line</th><th>SKU</th><th>Bin</th><th class="num">Reserved qty</th><th>Updated</th></tr></thead><tbody>' +
      o.allocations.map((a) => '<tr><td>' + a.line_no + '</td><td><b>' + esc(a.sku) + '</b></td><td>' + esc(a.location_code) + '</td><td class="num"><b>' + num(a.qty) + '</b></td><td class="small muted">' + esc(fmtTime(a.updated_at)) + '</td></tr>').join('') +
      '</tbody></table></div>' : emptyState('No active reservations', 'Reserved stock is held per bin until it is shipped or the order balance is canceled.')) + '</div>';
  el.innerHTML = html + salesOrderShipmentsHtml(o);
};

function salesOrderShipmentsHtml(o) {
  let html = '<div class="card"><div class="card-head"><h3>Shipments and returns</h3></div>';
  if (!o.shipments.length) {
    html += emptyState('No shipments yet', 'Allocate stock and use “Ship reserved” to create a shipment.');
  } else {
    html += o.shipments.map((s) =>
      '<div class="section-title">' + esc(s.shipment_no) + ' · ' + esc(fmtTime(s.created_at)) +
      (s.note ? ' · ' + esc(s.note) : '') + ' · shipped ' + num(s.totals.shipped) +
      ' · returned ' + num(s.totals.returned) + '</div>' +
      '<div class="table-wrap"><table><thead><tr><th>Line</th><th>SKU</th><th>Product</th><th>Bin</th><th class="num">Shipped</th><th class="num">Returned</th><th class="num">Returnable</th><th></th></tr></thead><tbody>' +
      s.lines.map((sl) => '<tr><td>' + sl.line_no + '</td><td><b>' + esc(sl.sku) + '</b></td><td>' + esc(sl.product_name) + '</td><td>' + esc(sl.location_code) + '</td>' +
        '<td class="num">' + num(sl.qty) + '</td><td class="num">' + num(sl.qty_returned) + '</td><td class="num"><b>' + num(sl.qty_returnable) + '</b></td>' +
        '<td>' + (sl.qty_returnable > 0 ? '<button class="btn sm" onclick="App.openReturnModal(' + s.id + ')">Return…</button>' : '') + '</td></tr>').join('') +
      '</tbody></table></div>').join('');
  }
  html += '</div>';
  html += '<div class="card"><div class="card-head"><h3>Order history</h3></div><ul class="list-plain">' +
    o.events.map((e) => '<li><span><span class="badge teal">' + esc(e.event_type) + '</span> ' + esc(e.details) + '</span><span class="muted small">' + esc(fmtTime(e.created_at)) + '</span></li>').join('') + '</ul></div>';
  return html;
}

App.postSalesOrder = async function (id) {
  try {
    const o = await api('POST', '/api/sales-orders/' + id + '/post', {});
    toast('Sales order ' + o.order_number + ' posted to OPEN.', 'ok');
    await App.refresh();
  } catch (err) { toast(err.message + (err.code ? ' [' + err.code + ']' : ''), 'error'); }
};

App.openSOModal = async function (id) {
  const m = await master(true);
  const o = id ? await api('GET', '/api/sales-orders/' + id) : null;
  const lines = o ? o.lines.map((l) => ({ product_id: l.product_id, quantity: l.qty_ordered })) : null;
  const customers = m.customers.filter((c) => c.active).map((c) =>
    '<option value="' + c.id + '"' + (o && o.customer_id === c.id ? ' selected' : '') + '>' + esc(c.code + ' — ' + c.name) + '</option>').join('');
  openModal({
    wide: true, title: o ? 'Edit draft ' + o.order_number : 'New sales order', submitLabel: o ? 'Save draft' : 'Save sales order',
    body: '<div class="form-grid">' +
      field('Customer *', '<select name="customer_id" required>' + customers + '</select>') +
      field('Due date', '<input type="date" name="due_date" value="' + esc(o && o.due_date ? o.due_date : '') + '">') +
      '</div>' + field('Notes', '<textarea name="notes" rows="2" maxlength="1000">' + esc(o ? o.notes : '') + '</textarea>') +
      '<div class="section-title">Order lines</div>' + linesEditorHtml(m.products, lines) +
      (o ? '' : '<label style="display:flex;gap:8px;align-items:center;margin-top:12px"><input type="checkbox" name="post_now" checked style="width:auto"> Post immediately (draft → OPEN, ready to allocate)</label>') +
      '<p class="hint">Posting freezes quantities. Allocation is a separate explicit step so backorders and reservation order stay under your control.</p>',
    onSubmit: async (fd, key) => {
      const body = { customer_id: Number(fd.get('customer_id')), due_date: fd.get('due_date') || null, notes: fd.get('notes') || '', lines: readLines(fd) };
      if (!body.lines.length) throw new Error('Add at least one order line.');
      if (o) return api('PUT', '/api/sales-orders/' + o.id, body);
      body.post_now = !!fd.get('post_now');
      body.idempotency_key = key;
      return api('POST', '/api/sales-orders', body);
    },
    after: async (res) => {
      toast('Sales order ' + res.order_number + ' saved (' + res.status + ').', 'ok');
      if (o) await App.refresh(); else App.go('#/sales-order/' + res.id);
    }
  });
};

App.openShipModal = async function (id) {
  const o = await api('GET', '/api/sales-orders/' + id);
  const shipLines = o.lines.filter((l) => l.qty_reserved > 0);
  if (!shipLines.length || o.status !== 'OPEN') { toast('No reserved units are available to ship on ' + o.order_number + '.', 'error'); return; }
  const rows = shipLines.map((l) =>
    '<tr><td><b>' + esc(l.sku) + '</b><br><span class="muted small">' + esc(l.product_name) + '</span></td>' +
    '<td class="num">' + num(l.qty_reserved) + '</td>' +
    '<td><input type="number" name="qty_' + l.id + '" min="0" max="' + l.qty_reserved + '" step="1" value="' + l.qty_reserved + '" style="width:90px;padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px" aria-label="Ship quantity"></td></tr>').join('');
  openModal({
    wide: true, title: 'Ship reserved stock · ' + o.order_number, submitLabel: 'Post shipment',
    body: '<div class="banner info">Only reserved quantities can ship. Units are consumed from reservation bins (lowest bin code first) and physical stock decreases with the reservation. Set a line to 0 to leave it for a later shipment. Retrying cannot double-ship.</div>' +
      '<div class="table-wrap"><table><thead><tr><th>SKU / product</th><th class="num">Reserved</th><th>Ship qty</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      field('Shipment note', '<input name="note" maxlength="500" placeholder="e.g. carrier / parcel ref">'),
    onSubmit: async (fd, key) => {
      const lines = [];
      for (const l of shipLines) {
        const qty = Number(fd.get('qty_' + l.id) || 0);
        if (qty > 0) lines.push({ order_line_id: l.id, quantity: qty });
      }
      if (!lines.length) throw new Error('Enter a shipment quantity greater than 0 for at least one line.');
      return api('POST', '/api/sales-orders/' + id + '/ship', { idempotency_key: key, lines: lines, note: fd.get('note') || '' });
    },
    after: async (res) => {
      toast('Shipment ' + res.shipment.shipment_no + ' posted: ' + res.shipment.totals.shipped + ' unit(s). Order is ' + res.order.status + '.', 'ok');
      await App.refresh();
    }
  });
};

App.openCancelSOModal = async function (id) {
  const o = await api('GET', '/api/sales-orders/' + id);
  if (o.status !== 'OPEN') { toast('Only OPEN orders can have their unshipped balance canceled.', 'error'); return; }
  openModal({
    title: 'Cancel unshipped balance · ' + o.order_number, submitLabel: 'Cancel unshipped balance',
    body: '<div class="banner warn">This cancels <b>' + num(o.totals.remaining) + '</b> unshipped unit(s) and releases <b>' + num(o.totals.reserved) + '</b> reserved unit(s). Already shipped quantities (' + num(o.totals.shipped) + ') stay in history and are not reversed. This cannot be undone.</div>' +
      field('Reason', '<input name="reason" maxlength="500" placeholder="e.g. customer reduced order">'),
    onSubmit: async (fd, key) => api('POST', '/api/sales-orders/' + id + '/cancel', { idempotency_key: key, reason: fd.get('reason') || '' }),
    after: async (res) => {
      toast('Canceled ' + res.canceled_units + ' unit(s); released ' + res.released_reserved + ' reserved unit(s).', 'ok');
      await App.refresh();
    }
  });
};

App.openReturnModal = async function (shipmentId) {
  const s = await api('GET', '/api/shipments/' + shipmentId);
  const m = await master(true);
  const returnable = s.lines.filter((l) => l.qty_returnable > 0);
  if (!returnable.length) { toast('Nothing is returnable on ' + s.shipment_no + '.', 'error'); return; }
  const rows = returnable.map((l) =>
    '<tr><td><b>' + esc(l.sku) + '</b><br><span class="muted small">' + esc(l.product_name) + '</span></td>' +
    '<td class="num">' + num(l.qty) + '</td><td class="num">' + num(l.qty_returned) + '</td><td class="num"><b>' + num(l.qty_returnable) + '</b></td>' +
    '<td><input type="number" name="retqty_' + l.id + '" min="0" max="' + l.qty_returnable + '" step="1" value="0" style="width:90px;padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px" aria-label="Return quantity"></td></tr>').join('');
  openModal({
    wide: true, title: 'Record return against ' + s.shipment_no + ' · ' + s.order_number, submitLabel: 'Post return',
    body: '<div class="banner info"><b>Disposition policy:</b> accepted returns are restocked as available inventory in the selected bin. Demand is <b>not</b> reopened — the order stays fulfilled/canceled. Returns are limited to each original shipment line; excess and duplicate returns are rejected.</div>' +
      '<div class="table-wrap"><table><thead><tr><th>SKU / product</th><th class="num">Shipped</th><th class="num">Returned</th><th class="num">Returnable</th><th>Return qty</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div class="form-grid">' + field('Restock into bin *', '<select name="location_id" required>' + locationOptions(m.locations, null) + '</select>') +
      field('Return note', '<input name="note" maxlength="500" placeholder="e.g. customer return, units resalable">') + '</div>',
    onSubmit: async (fd, key) => {
      const lines = [];
      for (const l of returnable) {
        const qty = Number(fd.get('retqty_' + l.id) || 0);
        if (qty > 0) lines.push({ shipment_line_id: l.id, quantity: qty });
      }
      if (!lines.length) throw new Error('Enter a return quantity greater than 0 for at least one line.');
      return api('POST', '/api/returns', { idempotency_key: key, shipment_id: shipmentId, location_id: Number(fd.get('location_id')), lines: lines, note: fd.get('note') || '' });
    },
    after: async (res) => {
      toast('Return ' + res.return.return_no + ' posted: ' + res.return.total_qty + ' unit(s) restocked at ' + res.return.location_code + '; demand not reopened.', 'ok');
      await App.refresh();
    }
  });
};

App.viewReturns = async function (el) {
  const eligible = await api('GET', '/api/shipments?returnable=1');
  const list = await api('GET', '/api/returns');
  const m = await master();
  let html = pageHead('Returns', 'Returns are recorded against original shipment lines, restocked as available stock, and never reopen order demand.', '');
  html += '<div class="banner info"><b>Return policy:</b> ' + esc(m.return_policy) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Shipments eligible for return</h3></div>' +
    (eligible.length ? '<div class="table-wrap"><table><thead><tr><th>Shipment</th><th>Order</th><th>Customer</th><th class="num">Shipped</th><th class="num">Returned</th><th class="num">Returnable</th><th></th></tr></thead><tbody>' +
      eligible.map((s) => '<tr><td><b>' + esc(s.shipment_no) + '</b><div class="muted small">' + esc(fmtTime(s.created_at)) + '</div></td>' +
        '<td><a href="#/sales-order/' + s.order_id + '">' + esc(s.order_number) + '</a> <span class="muted small">' + esc(s.order_status) + '</span></td><td>' + esc(s.customer_name) + '</td>' +
        '<td class="num">' + num(s.totals.shipped) + '</td><td class="num">' + num(s.totals.returned) + '</td><td class="num"><b>' + num(s.totals.returnable) + '</b></td>' +
        '<td><button class="btn sm primary" onclick="App.openReturnModal(' + s.id + ')">Record return…</button></td></tr>').join('') +
      '</tbody></table></div>' : emptyState('No returnable shipments', 'Ship reserved stock first; shipped units remain returnable until fully returned.')) + '</div>';
  html += '<div class="card"><div class="card-head"><h3>Return history</h3></div>' +
    (list.length ? '<div class="table-wrap"><table><thead><tr><th>Return</th><th>Shipment</th><th>Order</th><th>Customer</th><th>Restocked bin</th><th class="num">Qty</th><th>Note</th><th>When</th></tr></thead><tbody>' +
      list.map((r) => '<tr><td><b>' + esc(r.return_no) + '</b></td><td>' + esc(r.shipment_no) + '</td><td><a href="#/sales-order/' + r.order_id + '">' + esc(r.order_number) + '</a></td><td>' + esc(r.customer_name) + '</td><td>' + esc(r.location_code) + '</td><td class="num">+' + num(r.total_qty) + '</td><td class="small muted">' + esc(r.note || '—') + '</td><td class="small">' + esc(fmtTime(r.created_at)) + '</td></tr>').join('') +
      '</tbody></table></div>' : emptyState('No returns recorded', 'Use “Record return…” on an eligible shipment.')) + '</div>';
  el.innerHTML = html;
};

App.filterLedger = function (ev) {
  ev.preventDefault();
  const p = document.getElementById('led-product').value;
  const l = document.getElementById('led-location').value;
  const t = document.getElementById('led-type').value;
  const qs = new URLSearchParams();
  if (p) qs.set('product_id', p);
  if (l) qs.set('location_id', l);
  if (t) qs.set('type', t);
  App.go('#/ledger' + (qs.toString() ? '?' + qs.toString() : ''));
};
App.viewLedger = async function (el, query) {
  const m = await master();
  const qs = new URLSearchParams();
  if (query.product_id) qs.set('product_id', query.product_id);
  if (query.location_id) qs.set('location_id', query.location_id);
  if (query.type) qs.set('type', query.type);
  qs.set('limit', '300');
  const movements = await api('GET', '/api/movements?' + qs.toString());
  const types = ['OPENING', 'RECEIPT', 'SHIPMENT', 'TRANSFER_OUT', 'TRANSFER_IN', 'RETURN', 'ADJUSTMENT'];
  let html = pageHead('Stock ledger', 'Append-only audit history of every physical stock movement. Newest first (up to 300 rows).',
    '<a class="btn" href="/api/export/stock.csv">Export stock CSV</a>' +
    '<a class="btn" href="/api/export/movements.csv">Export ledger CSV</a>');
  html += '<div class="card"><form class="actions" onsubmit="App.filterLedger(event)">' +
    '<select id="led-product" style="padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px"><option value="">All products</option>' +
    m.products.map((p) => '<option value="' + p.id + '"' + (String(query.product_id) === String(p.id) ? ' selected' : '') + '>' + esc(p.sku + ' — ' + p.name) + '</option>').join('') + '</select>' +
    '<select id="led-location" style="padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px"><option value="">All bins</option>' +
    m.locations.map((l) => '<option value="' + l.id + '"' + (String(query.location_id) === String(l.id) ? ' selected' : '') + '>' + esc(l.code + ' — ' + l.name) + '</option>').join('') + '</select>' +
    '<select id="led-type" style="padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px"><option value="">All types</option>' +
    types.map((t) => '<option value="' + t + '"' + (query.type === t ? ' selected' : '') + '>' + esc(t.replace('_', ' ')) + '</option>').join('') + '</select>' +
    '<button class="btn primary" type="submit">Apply filters</button>' +
    '<a class="btn" href="#/ledger">Clear</a></form></div>';
  html += '<div class="card">' + movementTable(movements) + '</div>';
  el.innerHTML = html;
};

App.viewReconciliation = async function (el) {
  const rec = await api('GET', '/api/reconcile');
  let html = pageHead('Reconciliation', 'Read-only comparison of stock projections and reservations with authoritative ledgers. Nothing is repaired automatically.',
    '<button class="btn" onclick="App.refresh()">Re-run check</button>');
  if (rec.ok) {
    html += '<div class="banner ok"><b>All checks passed.</b> ' + num(rec.stock_checks.length) + ' stock rows match the movement ledger and active allocations. Checked ' + esc(fmtTime(rec.checked_at)) + '.</div>';
  } else {
    html += '<div class="banner bad"><b>' + rec.issue_count + ' discrepancy(ies) found.</b> Investigate the evidence below; reconciliation never modifies data. Checked ' + esc(fmtTime(rec.checked_at)) + '.</div>' +
      '<div class="card"><div class="card-head"><h3>Discrepancies</h3></div><div class="table-wrap"><table><thead><tr><th>Code</th><th>Scope</th><th>Detail</th></tr></thead><tbody>' +
      rec.issues.map((i) => '<tr><td><span class="badge red">' + esc(i.code) + '</span></td><td>' + esc([i.sku, i.location].filter(Boolean).join(' @ ') || '—') + '</td><td>' + esc(i.message) + '</td></tr>').join('') +
      '</tbody></table></div></div>';
  }
  html += '<div class="card"><div class="card-head"><h3>Totals from independent sources</h3></div><div class="table-wrap"><table><thead><tr><th>Measure</th><th class="num">Projection (stock / allocations)</th><th class="num">Ledger</th><th class="num">Difference</th></tr></thead><tbody>' +
    '<tr><td>Physical on hand</td><td class="num">' + num(rec.totals.on_hand) + '</td><td class="num">' + num(rec.totals.ledger_on_hand) + '</td><td class="num"><b>' + signed(rec.totals.on_hand - rec.totals.ledger_on_hand) + '</b></td></tr>' +
    '<tr><td>Reserved</td><td class="num">' + num(rec.totals.reserved) + '</td><td class="num">' + num(rec.totals.ledger_reserved) + '</td><td class="num"><b>' + signed(rec.totals.reserved - rec.totals.ledger_reserved) + '</b></td></tr>' +
    '<tr><td>Available (derived)</td><td class="num">' + num(rec.totals.available) + '</td><td class="num">—</td><td class="num">—</td></tr>' +
    '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Stock rows checked</h3></div><div class="table-wrap"><table><thead><tr><th>SKU</th><th>Bin</th><th class="num">On hand</th><th class="num">Ledger on hand</th><th class="num">Diff</th><th class="num">Reserved</th><th class="num">Allocated</th><th class="num">Diff</th><th>Status</th></tr></thead><tbody>' +
    rec.stock_checks.map((c) => '<tr><td><b>' + esc(c.sku) + '</b> <span class="muted">' + esc(c.product_name) + '</span></td><td>' + esc(c.location_code) + '</td>' +
      '<td class="num">' + num(c.on_hand) + '</td><td class="num">' + num(c.ledger_on_hand) + '</td><td class="num">' + (c.on_hand_diff ? '<b>' + signed(c.on_hand_diff) + '</b>' : '0') + '</td>' +
      '<td class="num">' + num(c.reserved) + '</td><td class="num">' + num(c.ledger_reserved) + '</td><td class="num">' + (c.reserved_diff ? '<b>' + signed(c.reserved_diff) + '</b>' : '0') + '</td>' +
      '<td>' + (c.ok ? '<span class="badge green">OK</span>' : '<span class="badge red">MISMATCH</span>') + '</td></tr>').join('') +
    '</tbody></table></div></div>';
  html += '<div class="card"><div class="card-head"><h3>Exports</h3></div><p class="muted small">Use CSV exports for offline analysis or evidence attachment. Stock report covers every SKU/bin; ledger report includes the full audit trail.</p>' +
    '<div class="actions"><a class="btn" href="/api/export/stock.csv">Download stock CSV</a><a class="btn" href="/api/export/movements.csv">Download movements CSV</a></div></div>';
  el.innerHTML = html;
};

App.openResetModal = function () {
  openModal({
    title: 'Reset to demo fixture (destructive)', submitLabel: 'Reset to demo data',
    body: '<div class="banner warn"><b>This wipes live working data.</b> All orders, receipts, shipments, returns, adjustments, movements and custom products are removed and replaced with the deterministic demo fixture (W-100 60 @ A-01 + 40 @ B-01, G-200 20 @ A-01, extra demo SKUs, one open PO). A timestamped backup of the current SQLite database is written to <span class="mono">data/backups/</span> first.</div>' +
      '<p>Type <b class="mono">RESET DEMO</b> to confirm.</p>' +
      field('Confirmation phrase *', '<input name="confirm" autocomplete="off" placeholder="RESET DEMO">'),
    onSubmit: async (fd) => api('POST', '/api/reset-demo', { confirm: fd.get('confirm') }),
    after: async (res) => {
      toast('Demo fixture restored. Backup saved as ' + res.backup_file + '.', 'ok');
      delete App.state.master;
      await App.refresh();
      if (location.hash !== '#/dashboard') App.go('#/dashboard');
    }
  });
};

async function init() {
  const search = document.getElementById('global-search');
  search.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      const q = search.value.trim();
      App.go('#/inventory?tab=products' + (q ? '&search=' + encodeURIComponent(q) : ''));
    }
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') { if (App.state.modal) App.closeModal(); return; }
    if (ev.key === '/' && !App.state.modal) {
      const tag = (document.activeElement && document.activeElement.tagName) || '';
      if (['INPUT', 'TEXTAREA', 'SELECT'].indexOf(tag) === -1) { ev.preventDefault(); search.focus(); }
    }
  });
  function tick() {
    const el = document.getElementById('clock');
    if (el) el.textContent = new Date().toLocaleString();
  }
  tick(); setInterval(tick, 1000);
  try {
    const h = await api('GET', '/api/health');
    window.__warehouseHealth = h;
    document.getElementById('conn-dot').className = 'dot ok';
    document.getElementById('conn-label').textContent = 'Server ready';
    document.getElementById('app-meta').textContent = 'SQLite · schema v' + h.schema_version + ' · port ' + h.port + ' · ' + h.model;
    document.title = h.title || 'Warehouse-002 — Sonnet Rescue';
  } catch (err) {
    document.getElementById('conn-dot').className = 'dot bad';
    document.getElementById('conn-label').textContent = 'Server unreachable';
    document.getElementById('app-meta').textContent = 'Restart the launcher, then reload.';
  }
  window.addEventListener('hashchange', render);
  if (!location.hash) history.replaceState(null, '', '#/dashboard');
  await render();
}
window.addEventListener('DOMContentLoaded', init);
