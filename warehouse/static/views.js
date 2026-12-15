const escapeMap = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
export const esc = (value = "") => String(value ?? "").replace(/[&<>"']/g, char => escapeMap[char]);
export const number = value => Number(value).toLocaleString();
export const signed = value => value > 0 ? "+" + number(value) : number(value);
export const when = value => new Date(value).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"});
export const label = kind => ({purchase: "Purchase", sale: "Sales", draft: "Save draft", submit: "Open order",
  receive: "Receive", allocate: "Allocate", ship: "Ship", cancel: "Cancel remainder", return: "Accept return",
  adjust: "Adjust", transfer: "Transfer", opening: "Opening stock", master: "Save record"})[kind] || kind;
export const ref = order => (order.kind === "purchase" ? "PO-" : "SO-") + String(order.id).padStart(4, "0");
export const link = (path, params = {}) => "#" + path + (Object.keys(params).length ? "?" + new URLSearchParams(params) : "");
export const anchor = (path, name, params, classes = "") =>
  `<a class="${classes}" href="${esc(link(path, params))}">${esc(name)}</a>`;
export const orderLink = order => anchor(`orders/${order.id}`, ref(order));
export const productLink = product => anchor(`inventory/${product.id}`, product.sku);
export const button = (action, name, classes = "", value = "") =>
  `<button type="button" class="${classes}" data-action="${action}" data-value="${esc(value)}">${esc(name)}</button>`;
export const options = (choices, selected = "") => choices.map(([value, text]) =>
  `<option value="${esc(value)}"${String(selected) === String(value) ? " selected" : ""}>${esc(text)}</option>`).join("");
export const pill = name => {
  const tone = /Ready|Received|^Shipped$|Balanced/.test(name) ? "ok" :
    /Partial|Awaiting|Backorder|Late/.test(name) ? "warn" : /Discrepanc/.test(name) ? "bad" : "";
  return `<span class="pill ${tone}">${esc(name)}</span>`;
};
const numeric = value => ({content: number(value), className: "num"});
const nowrap = content => ({content, className: "nowrap"});
const text = value => esc(value);
const none = "—";
const empty = message => `<p class="empty">${esc(message)}</p>`;

export function table(title, columns, records, rowValues, emptyMessage) {
  if (!records.length) return empty(emptyMessage);
  return `<div class="scroll"><table><caption>${esc(title)}</caption><thead><tr>${columns.map(column =>
    `<th scope="col">${esc(column)}</th>`).join("")}</tr></thead><tbody>${records.map(record =>
    "<tr>" + rowValues(record).map(cell => typeof cell === "object" ?
      `<td class="${cell.className}">${cell.content}</td>` : `<td>${cell}</td>`).join("") + "</tr>").join("")}
    </tbody></table></div>`;
}

function head(title, description, actions = "", crumb = "") {
  return `<header class="page-head"><div>${crumb}<h1>${esc(title)}</h1><p class="sub">${esc(description)}</p></div>
    ${actions ? `<div class="actions">${actions}</div>` : ""}</header>`;
}

function panel(title, content, action = "") {
  return `<section class="panel"><div class="panel-head"><h2>${esc(title)}</h2>${action}</div>${content}</section>`;
}

function paginator(path, params, more) {
  const offset = Number(params.get("offset") || 0);
  if (!offset && !more) return "";
  const target = at => ({...Object.fromEntries(params), offset: at});
  return `<div class="paginate">${offset ? anchor(path, "Previous", target(Math.max(0, offset - 50)), "button") : ""}
    <span class="muted">Page ${Math.floor(offset / 50) + 1}</span>
    ${more ? anchor(path, "Next", target(offset + 50), "button") : ""}</div>`;
}

export const stages = [["all", "All stages"], ["open", "Open orders"], ["receiving", "Receiving queue"],
  ["shipping", "Shipping queue"], ["backordered", "Backorders"], ["late", "Past due"],
  ["draft", "Drafts"], ["closed", "Closed orders"]];
const moves = ["opening", "receive", "allocate", "ship", "cancel", "return", "transfer", "adjust"];
const search = (name, placeholder, params) => `<label>${name}<input name="q" type="search" maxlength="100"
  value="${esc(params.get("q"))}" placeholder="${placeholder}"></label>`;
const select = (name, title, choices, params) =>
  `<label>${title}<select name="${name}">${options(choices, params.get(name) || "")}</select></label>`;
const filters = (page, contents) => `<form data-filter="${page}" class="filters">${contents}<button>Apply filters</button></form>`;
const binChoices = catalog => [["", "All bins"], ...catalog.bins.map(bin => [bin.id, bin.code + " · " + bin.name])];

function orderTable(records, emptyMessage) {
  return table("Orders", ["Order", "Partner", "Due", "Stage", "Remaining", "Reserved", "Backorder"], records, row => [
    nowrap(orderLink(row) + (row.reference ? `<br><small>${esc(row.reference)}</small>` : "")),
    text(row.party), nowrap(text(row.due || none)), pill(row.status),
    numeric(row.remaining), row.kind === "sale" ? numeric(row.reserved) : none,
    row.kind === "sale" && row.submitted ? numeric(row.remaining - row.reserved) : none
  ], emptyMessage);
}

function movementTable(records, emptyMessage) {
  return table("Stock movements", ["Movement", "Time", "Action", "SKU / bin", "Physical Δ", "Reserved Δ", "Source", "Reason"],
    records, row => [
      nowrap(`#${row.id}<br><small>Op ${row.operation_id}</small>`), nowrap(text(when(row.created))),
      nowrap(text(label(row.kind))), nowrap(anchor(`inventory/${row.product_id}`, row.sku) + "<br>" + text(row.code)),
      {content: signed(row.on_hand_delta), className: "num"}, {content: signed(row.reserved_delta), className: "num"},
      row.order_id ? orderLink({id: row.order_id, kind: row.order_kind}) +
        (row.shipment_id ? `<br><small>Shipment #${row.shipment_id}</small>` : "") : none,
      text(row.reason || none)
    ], emptyMessage);
}

export function dashboard(data, mode) {
  const counts = data.counts;
  const cards = [
    ["Open orders", "open_orders", "orders", {stage: "open"}],
    ["Awaiting receipt", "receiving", "orders", {stage: "receiving"}],
    ["Ready to pick", "shipping", "orders", {stage: "shipping"}],
    ["Low-stock SKUs", "low", "inventory", {low: 1}],
    ["Backordered orders", "backordered", "orders", {stage: "backordered"}],
    ["Past due", "late", "orders", {stage: "late"}],
    ["Reserved units", "reserved", "inventory", {}],
    ["Available units", "available", "inventory", {}],
  ];
  const metrics = cards.map(([title, key, path, params]) =>
    `<a class="metric ${["late", "low", "backordered"].includes(key) && counts[key] ? "alert" : ""}"
        href="${esc(link(path, params))}"><span class="label">${title}</span>
        <span class="value">${number(counts[key])}</span></a>`).join("");
  const setup = counts.skus === 0 ? panel("Set up this working warehouse",
    `<div class="panel-body"><p>Add a SKU, a bin, and your trading partners. Open a purchase order or post a
      reasoned opening adjustment to bring stock in.</p>${anchor("catalog", "Open master data", {}, "button primary")}</div>`) : "";
  return head("Warehouse overview", mode === "demo" ? "Training warehouse with fictional data." :
    "Monitor stock commitments, receiving, and shipping.", button("new-order", "New order", "primary")) +
    `<div class="cards">${metrics}</div>` + setup +
    panel("Open work", orderTable(data.work, "No open orders. Drafts appear here after they are opened."),
      anchor("orders", "View orders", {stage: "open"})) +
    panel("Recent stock activity", movementTable(data.recent, "Stock activity appears here after your first posted movement."),
      anchor("ledger", "Open movement ledger"));
}

export function orderList(data, params) {
  return head("Orders", "Create drafts, receive purchase orders, and allocate or ship sales orders.",
    button("new-order", "New order", "primary", params.get("kind") || "")) +
    `<section class="panel">${filters("orders", search("Find orders", "Order ID, SKU, partner or reference", params) +
      select("kind", "Order type", [["", "All types"], ["purchase", "Purchase"], ["sale", "Sales"]], params) +
      select("stage", "Stage", stages, params)) + orderTable(data.rows, "No orders match these filters.") +
      paginator("orders", params, data.more)}</section>`;
}

function eventDetails(event) {
  const detail = JSON.parse(event.detail);
  if (detail.allocated !== undefined) return `${number(detail.allocated)} units reserved`;
  if (detail.canceled_by_line) return `${number(Object.values(detail.canceled_by_line).reduce((a, b) => a + b, 0))} units canceled`;
  if (detail.returned_movements) return `Movements ${detail.returned_movements.map(id => "#" + id).join(", ")}`;
  if (detail.requested_by_product) return `${Object.keys(detail.requested_by_product).length} draft lines`;
  return none;
}

export function orderDetail(order) {
  const sales = order.kind === "sale";
  const active = order.submitted && order.remaining > 0;
  const actions = [];
  if (order.status === "Draft") actions.push(button("edit-order", "Edit draft"), button("submit", "Open order", "primary"));
  if (active && !sales) actions.push(button("receive", "Post receipt", "primary"));
  if (active && sales && order.remaining > order.reserved) actions.push(button("allocate", "Allocate stock", "primary"));
  if (active && sales && order.reserved) actions.push(button("ship", "Post shipment", "primary"));
  if (sales && order.shipments.some(item => item.qty > item.returned)) actions.push(button("return", "Accept return"));
  if (order.remaining) actions.push(button("cancel", order.submitted ? "Cancel remainder" : "Cancel draft", "danger"));
  const cols = ["SKU", "Requested", sales ? "Shipped" : "Received", "Canceled", "Remaining"];
  if (sales) cols.push("Reserved", "Backorder");
  const lines = table("Order lines", cols, order.lines, row => [
    productLink({id: row.product_id, sku: row.sku}) + `<br><small>${esc(row.name)} · ${esc(row.unit)}</small>`,
    numeric(row.requested), numeric(row.fulfilled), numeric(row.canceled), numeric(row.remaining),
    ...(sales ? [numeric(row.reserved), order.submitted ? numeric(row.remaining - row.reserved) : none] : [])
  ], "No lines on this order.");
  const picks = order.picks.length ? panel("Pick list by bin", table("Pick list", ["SKU", "Bin", "Reserved"],
    order.picks, row => [text(row.sku), text(row.code), numeric(row.qty)], "No reserved units.")) : "";
  const shipments = order.shipments.length ? panel("Shipments and returnable units",
    table("Shipment movements", ["Movement", "SKU", "Pick bin", "Shipped", "Returned", "Returnable"],
      order.shipments, row => [`#${row.id}`, text(row.sku), text(row.code), numeric(row.qty), numeric(row.returned),
        numeric(row.qty - row.returned)], "No shipments.")) : "";
  const history = panel("Order history", table("Order history", ["Time", "Action", "Status after action", "Detail", "Reason"],
    order.history, row => [nowrap(text(when(row.created))), text(label(row.kind)), pill(row.status),
      text(eventDetails(row)), text(row.reason || none)], "No history."));
  return head(ref(order) + (order.reference ? " · " + order.reference : ""),
    `${label(order.kind)} order · ${order.party} · ${order.due ? "Due " + order.due : "No due date"}`,
    actions.join(""), anchor("orders", "← Orders", {}, "crumb")) +
    panel("Order lines", lines, pill(order.status)) + picks + shipments + history +
    panel("Recent order movements", movementTable(order.movements, "No inventory movements for this order."),
      anchor("ledger", "All movements for this order", {order: order.id}));
}

export function inventory(data, params, catalog) {
  const low = params.get("low") === "1";
  return head("Inventory", "Find SKUs and compare physical, reserved, and available units.",
    button("adjust", "Adjust stock") + button("transfer", "Transfer") + '<a class="button" href="/api/inventory.csv">Export CSV</a>') +
    `<section class="panel">${filters("inventory", search("Find SKU", "SKU or product name", params) +
      select("bin", "Location", binChoices(catalog), params) +
      `<label class="check"><input type="checkbox" name="low" value="1"${low ? " checked" : ""}>At or below reorder point</label>`) +
      table("Inventory", ["SKU", "Product", "Unit", "Physical", "Reserved", "Available", "Reorder point"],
        data.rows, row => [productLink(row), text(row.name), text(row.unit), numeric(row.on_hand), numeric(row.reserved),
          numeric(row.available), numeric(row.reorder_point)], "No products match these filters.") +
      paginator("inventory", params, data.more)}</section>`;
}

export function productDetail(product) {
  return head(product.sku + " · " + product.name, `Unit ${product.unit} · Reorder point ${number(product.reorder_point)}`,
    button("adjust", "Adjust stock", "", product.id) + button("transfer", "Transfer", "", product.id),
    anchor("inventory", "← Inventory", {}, "crumb")) +
    panel("Stock by location", table("Stock by bin", ["Bin", "Location", "Physical", "Reserved", "Available"],
      product.bins, row => [anchor("inventory", row.code, {bin: row.id, q: product.sku}), text(row.name),
        numeric(row.on_hand), numeric(row.reserved), numeric(row.available)], "No bins have been created."),
      anchor("ledger", "View SKU movements", {product: product.id})) +
    panel("Open reservations", table("Reservations", ["Bin", "Sales order", "Customer", "Units"],
      product.reservations, row => [text(row.code), orderLink({id: row.order_id, kind: "sale"}), text(row.party),
        numeric(row.qty)], "No active reservations for this SKU."));
}

export function ledger(data, params, catalog) {
  const stored = ["product", "order"].map(key => params.has(key) ?
    `<input type="hidden" name="${key}" value="${esc(params.get(key))}">` : "").join("");
  return head("Movement ledger", "Trace physical stock and reservation changes to the operation that posted them.",
    stored ? anchor("ledger", "Clear drill-down", {}, "button") : "") +
    `<section class="panel">${filters("ledger", search("Find movement", "SKU, bin, operation ID or reason", params) +
      select("kind", "Movement type", [["", "All movements"], ...moves.map(kind => [kind, label(kind)])], params) +
      select("bin", "Location", binChoices(catalog), params) + stored) +
      movementTable(data.rows, "No movements match these filters.") + paginator("ledger", params, data.more)}</section>`;
}

export function reconciliation(data) {
  const stock = new Set(data.stock_errors.map(row => row.sku + "/" + row.code));
  return head("Reconciliation", "Compare current balances, allocation records, and order progress against posted history.",
    button("refresh", "Run comparison")) +
    panel("Stock and reservation totals", table("Stock reconciliation",
      ["SKU", "Bin", "Physical", "Ledger physical", "Reserved", "Ledger reserved", "Allocated", "Result"],
      data.comparisons, row => [text(row.sku), text(row.code), numeric(row.physical), numeric(row.ledger_physical),
        numeric(row.reserved), numeric(row.ledger_reserved), numeric(row.allocation_reserved),
        pill(stock.has(row.sku + "/" + row.code) ? "Discrepancy" : "Balanced")],
      "No balances or movements to compare."), pill(data.balanced ? "Balanced" : "Discrepancies found")) +
    panel("Reservation discrepancies by order line", table("Reservation discrepancies", ["Order", "SKU", "Bin", "Actual", "Ledger"],
      data.reservation_errors, row => [orderLink({id: row.order_id, kind: "sale"}), text(row.sku), text(row.code),
        numeric(row.actual), numeric(row.expected)], "All line and bin reservations match the ledger.")) +
    panel("Order progress discrepancies", table("Order progress discrepancies",
      ["Order ID", "SKU", "Fulfilled", "Ledger fulfilled", "Canceled", "Audit canceled", "Reserved", "Remaining"],
      data.line_errors, row => [anchor(`orders/${row.order_id}`, "#" + row.order_id), text(row.sku), numeric(row.fulfilled),
        numeric(row.ledger_fulfilled), numeric(row.canceled), numeric(row.audit_canceled), numeric(row.reserved),
        numeric(row.remaining)], "Order progress matches posted movements and cancellation events.")) +
    panel("Reference integrity", table("Reference integrity failures", ["Table", "Row", "Missing parent", "Constraint"],
      data.foreign_key_errors, row => [text(row.table), text(row.rowid), text(row.parent), text(row.fkid)],
      "No broken foreign key references."));
}

export function masterData(data) {
  const groups = [
    ["product", "Products", data.products, ["SKU", "Name", "Unit", "Reorder point"],
      row => [productLink(row), text(row.name), text(row.unit), numeric(row.reorder_point)]],
    ["bin", "Storage bins", data.bins, ["Bin", "Name"], row => [text(row.code), text(row.name)]],
    ["purchase", "Suppliers", data.parties.filter(p => p.kind === "purchase"), ["Name"], row => [text(row.name)]],
    ["sale", "Customers", data.parties.filter(p => p.kind === "sale"), ["Name"], row => [text(row.name)]],
  ];
  const noun = {product: "product", bin: "bin", purchase: "supplier", sale: "customer"};
  return head("Master data", "Manage the products, locations, and partners used in warehouse operations.") +
    groups.map(([kind, title, records, columns, values]) =>
      panel(title, table(title, [...columns, "Action"], records,
        row => [...values(row), button("edit-master", "Edit " + noun[kind], "", kind + "/" + row.id)],
        "No " + title.toLowerCase() + " added yet."), button("new-master", "Add " + noun[kind], "", kind))).join("");
}
