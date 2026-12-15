# Architecture

The Python standard-library HTTP server binds to IPv4 loopback. Static HTML, CSS, and ES modules serve the workbench. Query handlers take one SQLite read snapshot per request. Every command goes through the same service transaction, whether submitted by the browser, HTTP client, or tests.

## Data model

- A `product` has a unique case-insensitive SKU and a reorder point. Its unit is fixed after posted activity. A `bin` has a unique location code. A `party` is a supplier or customer. The order's composite foreign key enforces the matching partner type.
- An `orders` header has one or more `line` rows with distinct products. Each line stores requested, fulfilled, and canceled integer units. Views compute remaining demand and current order stage. Draft edits use a revision check. Opening a draft freezes its editable fields and lines in the service.
- `stock` stores physical and reserved balances by product and bin. `reservation` assigns reserved units to a specific sales line and storage bin. Composite foreign keys tie the reservation to the correct SKU and stock row. The stock constraint enforces reserved between zero and physical. Allocation and shipping use warehouse bin order by default. The pick UI records the specific bins picked.
- `operation` stores a durable idempotency key, request hash, reason, timestamp, and response. `movement` records signed physical and reservation deltas, affected bin, source line, and fulfillment count. A return references its original shipment movement. `order_event` records status and command details. Triggers prevent update or delete through ordinary SQL for these three history tables.
- Indexes support lookup by product and bin, order line, originating or return-target movement, and order history. The operational screens read bounded pages. The reconciliation screen and CSV export scan their complete report data.

Opening stock is a ledger event. Physical balances change only on receipt, shipment, transfer, accepted return, or adjustment. Transfer legs post together and conserve physical stock. Receipt overages and returns beyond the remaining quantity on a shipment movement are rejected. Only resellable returns are accepted into stock and they leave order demand unchanged. Cancellation closes the entire unfulfilled remainder. Backorders are released by explicit allocation from the order screen, with priority determined by successful command order.

Stock and reservations are stored projections for operational reads. Reconciliation independently sums immutable movement deltas, compares per-bin balances and per-line allocations, and checks fulfillment and cancellations against the ledger and order events. It reports foreign-key inconsistencies and leaves the database untouched.

## Write and retry semantics

Each request opens its own SQLite connection with foreign keys enabled. A writer acquires `BEGIN IMMEDIATE` before checking the retry key or reading business state. This serializes competing allocations and prevents a second writer from using stock read before the first committed. WAL permits readers to see a consistent snapshot during a write. A bounded wait handles transient contention, and an exhausted wait returns HTTP 503.

The transaction commits all line changes, audit rows, and the command response together. Any exception rolls them back. A previously committed key with the same canonical JSON returns the stored result. Reusing a committed key with different input returns HTTP 409. Failed commands are rolled back and record no key. The browser saves a pending payload and key in local storage before sending, and retains it across reload for a network or server failure. A separately initiated command uses its own key. Two separately keyed returns are allowed within net returnable units.

SQLite `user_version=1` is set in the initialization transaction. An unrecognized version fails startup. Demo opening stock and schema initialization commit together. Reset requires an explicit terminal command and rebuilds the demo schema and fixture in a single transaction. The launcher takes the same port as a running instance, preventing reset while the app is serving.

## HTTP

Read endpoints are `GET /api/dashboard`, `/api/catalog`, `/api/orders`, `/api/orders/{id}`, `/api/inventory`, `/api/inventory/{id}`, `/api/ledger`, `/api/reconcile`, and `/api/inventory.csv`. Mutations use `POST /api/commands` with `Content-Type: application/json` and an `Idempotency-Key` of 8–128 letters, digits, dots, underscores, colons, or dashes. The JSON includes an `action` and fields for that operation.

| Action | Fields besides `action` |
| --- | --- |
| `master` | `kind` of product, bin, purchase, or sale, `name`, optional `id` to edit. Products also use `unit` and `reorder_point`. New products and bins use `sku` or `code`. |
| `draft` | `kind`, `party_id`, optional `due` and `reference`, `lines` of `product_id` and `qty`. Edits also use `order_id` and `revision`. |
| `submit` | `order_id`, `revision` |
| `allocate` | `order_id` |
| `receive` | `order_id`, `lines` of `line_id`, `bin_id`, and `qty` |
| `ship` | `order_id`, `lines` of `line_id`, `qty`, and optionally `bin_id` |
| `cancel` | `order_id`, `reason` |
| `return` | `order_id`, `reason`, `lines` of `shipment_id`, `bin_id`, and `qty` |
| `adjust` | `product_id`, `bin_id`, signed `qty`, `reason` |
| `transfer` | `product_id`, `bin_id`, `to_bin_id`, `qty`, `reason` |

The service is intended for a trusted local Windows account. It provides loopback and browser-origin checks and has no account management, multi-site synchronization, barcode or lot tracking, purchase pricing, damaged-return workflow, or distributed deployment. SQLite serializes all writes and the reporting queries are intended for a small warehouse. Copies of the database are not meant to be edited independently and merged.
