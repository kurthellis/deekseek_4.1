const result = document.createElement("output");
result.id = "smoke-result";
result.dataset.result = "running";
document.body.append(result);

function require(condition, message) {
  if (!condition) throw new Error(message);
}

async function until(predicate, description) {
  for (let attempt = 0; attempt < 200; attempt++) {
    const found = predicate();
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  throw new Error("Timed out waiting for " + description);
}

const control = (name, scope = document) => scope.querySelector(`[data-action="${name}"]`);
const field = (name, scope = document) => scope.querySelector(`[name="${name}"]`);
const heading = () => document.querySelector("#content h1")?.textContent;
const notice = () => document.querySelector("#notice")?.textContent || "";
const editor = () => document.querySelector("dialog[open] form");

function choose(name, value, scope) {
  const input = field(name, scope);
  require(input, "Missing input " + name);
  input.value = String(value);
  input.dispatchEvent(new Event("change", {bubbles: true}));
}

function submit(form) {
  require(form.checkValidity(), "Browser rejected the form");
  form.requestSubmit();
}

async function draft(kind, partner, qty, title) {
  control("new-order").click();
  const form = await until(editor, "draft form");
  choose("kind", kind, form);
  choose("party", partner, form);
  choose("reference", title, form);
  choose("product", 1, form);
  choose("qty", qty, form);
  submit(form);
  await until(() => heading()?.includes(title) && !editor(), "saved draft " + title);
  control("submit").click();
  submit(await until(editor, "open order confirmation"));
  await until(() => notice().includes("Order opened") && !editor(), "opened order");
}

try {
  await until(() => heading() === "Warehouse overview", "warehouse overview");
  require(document.querySelector("#mode").textContent === "Demo warehouse", "Expected fictional data");
  await draft("purchase", 1, 30, "Smoke purchase");
  (await until(() => control("receive"), "receive button")).click();
  const receipt = await until(editor, "receipt form");
  choose("qty", 10, receipt);
  choose("bin", 2, receipt);
  submit(receipt);
  await until(() => notice().includes("Receipt posted") && !editor(), "posted receipt");
  await until(() => document.querySelector(".pill")?.textContent === "Partially received", "partial receipt status");

  document.querySelector("[data-nav=orders]").click();
  await until(() => heading() === "Orders", "orders list");
  await draft("sale", 2, 75, "Smoke sale");
  (await until(() => control("allocate"), "allocation button")).click();
  submit(await until(editor, "allocate confirmation"));
  await until(() => notice().includes("75 units allocated") && !editor(), "allocation confirmation");
  (await until(() => control("ship"), "ship button")).click();
  const shipment = await until(editor, "shipping form");
  choose("qty", 20, shipment);
  submit(shipment);
  await until(() => shipment.querySelector(".form-error").textContent.includes("unconfirmed"), "loss recovery message");
  control("close-dialog", shipment).click();
  control("retry").click();
  await until(() => notice().includes("Shipment posted") && notice().includes("Original result confirmed"),
    "durable shipment retry confirmation");
  await until(() => document.body.textContent.includes("Shipments and returnable units"), "shipment evidence");
  const shipmentTable = [...document.querySelectorAll("caption")].find(node => node.textContent === "Shipment movements");
  const shipmentRows = shipmentTable?.parentNode.querySelectorAll("tbody tr");
  require(shipmentRows?.length === 1 && shipmentRows[0].children[3].textContent === "20",
    "A retry must leave exactly one shipment of 20");
  control("return").click();
  const returned = await until(editor, "return form");
  choose("qty", 5, returned);
  choose("bin", 1, returned);
  choose("reason", "Accepted unused test stock", returned);
  submit(returned);
  await until(() => notice().includes("Return posted") && !editor(), "return confirmation");

  document.querySelector("[data-nav=reconcile]").click();
  await until(() => heading() === "Reconciliation", "reconciliation page");
  require(document.querySelector(".pill")?.textContent === "Balanced", "Reconciliation must balance");
  result.dataset.result = "passed";
  result.textContent = "Rendered dashboard, opened orders, received 10, allocated 75, shipped 20 with a lost-response retry, returned 5, and reconciled.";
} catch (error) {
  result.dataset.result = "failed";
  result.textContent = error.message + " | " + (heading() || "") + " | " + notice();
}
