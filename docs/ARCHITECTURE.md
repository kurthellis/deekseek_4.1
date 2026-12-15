# Warehouse-002 — Sonnet Rescue · Architecture Note

## Stack and shape (why)

- **Python 3.10+ standard library only** (`sqlite3`, `http.server.ThreadingHTTPServer`, `threading`, `json`, `csv`, `unittest`). Zero pip dependencies means no install friction, no lockfile drift and easy inspection. Verified with CPython 3.12.10 on Windows.
- **SQLite** in WAL mode is the system of record (`data/warehouse.db`). One connection per HTTP request, explicit transactions, `PRAGMA foreign_keys=ON`, `synchronous=FULL`.
- **Static single-page UI** (`web/index.html`, `web/styles.css`, `web/app.js`, no build step, no external assets) talks to a JSON API on `127.0.0.1:9765`.
- Modules separate concerns: `app/db.py` connections/migrations; `app/common.py` validation/idempotency/ledger helpers; `app/catalog.py` master data; `app/purchasing.py`; `app/sales.py`; `app/returns.py`; `app/operations.py` transfers; `app/adjustments.py`; `app/ledger.py` read models/CSV; `app/reporting.py` reconciliation/dashboard/reset; `app/fixture.py` deterministic seed; `app/server.py` HTTP boundary; `app/launcher.py` one-click launch.

## Domain model and sources of truth

**Authoritative event ledgers (append-only, immutable triggers):**
- `stock_movements` — every physical change: `OPENING`, `RECEIPT`, `SHIPMENT`, `TRANSFER_OUT`, `TRANSFER_IN`, `RETURN`, `ADJUSTMENT`. Signed `qty_delta`, product, bin, `ref_type`/`ref_id`, note. Physical on-hand truth = `SUM(qty_delta)` per product/bin. UPDATE/DELETE are blocked by SQLite triggers, so posted history cannot be rewritten or silently deleted; corrections must be compensating movements.
- `allocation_events` — reservation changes: `ALLOCATE` (+), `RELEASE` (−, cancellation), `SHIP` (−, consumed by shipment) per order line/bin. Also append-only.
- `order_events` — status/workflow history for sales and purchase orders (CREATED, EDITED, POSTED, RECEIVED, ALLOCATED, SHIPPED, CANCELED, RETURNED). Append-only.
- Document tables (`purchase_receipts/lines`, `shipments/lines`, `returns/lines`, `stock_transfers`, `stock_adjustments`) are the posted documents behind ledger rows; `return_lines` is append-only.

**Current-state projections (mutated in the same transaction as their ledger row):**
- `stock(product_id, location_id, on_hand, reserved)` — `CHECK (on_hand >= 0)`, `CHECK (reserved >= 0 AND reserved <= on_hand)`. `available = on_hand − reserved`. Every writer updates it together with an event; reconciliation independently recomputes both fields from the ledgers and reports differences without repairing them.
- `allocations(order_line_id, location_id, qty)` — active reservation balance per line/bin. Rows at 0 are retained as projection tombstones (never exposed as reserved); `allocation_events` is the audit trail. Constraint `UNIQUE(order_line_id, location_id)`.
- `sales_order_lines` carries posted accounting: `qty_ordered` (frozen on post), `qty_shipped`, `qty_canceled`, with `CHECK (qty_shipped + qty_canceled <= qty_ordered)`. `qty_reserved` is derived by summing `allocations`. `remaining = ordered − shipped − canceled`; `backordered = remaining − reserved`.
- `purchase_order_lines` carries `qty_ordered`, `qty_received` with `CHECK (qty_received BETWEEN 0 AND qty_ordered)`. `outstanding = ordered − received`.

**Referential structure:** orders → parties (`customers`/`suppliers`), lines → `products`, allocations/receipts/shipments/returns/transfers/adjustments → `locations`; documents → their lines with FK cascades only for draft editing; posted documents block delete/line edits via triggers. Master codes (`sku`, `code`) are `UNIQUE COLLATE NOCASE`. All quantity columns are integer with `CHECK` bounds; services reject floats, booleans, zero/negative quantities and invalid dates before SQL.

**Key indexes:** `stock(location_id)`; `sales_order_lines(order_id)`, `(product_id)`; `allocations(location_id)`; `purchase_order_lines(po_id)`, `(product_id)`; `shipment_lines(shipment_id)`, `(order_line_id)`; `return_lines(shipment_line_id)`; `stock_movements(product_id, created_at)`, `(location_id, created_at)`, `(movement_type)`, `(ref_type, ref_id)`; `order_events(doc_type, doc_id)`; status indexes on both order tables.

## Consistency rules enforced in the write path

- **Receiving** (PO must be OPEN/PARTIALLY_RECEIVED): request lines checked against current `qty_ordered − qty_received` per PO line *including duplicates within the same request*. Any excess rejects the whole receipt (`EXCESSIVE_RECEIPT`) — default policy is reject, no tolerance. All lines commit atomically; stock + movement + receipt + line quantities + PO status + event are one transaction. Inbound stock goes to the chosen active bin.
- **Allocation** (SO must be OPEN): greedy by line order, and by bin code within a product, using `available = on_hand − reserved` read inside the write transaction. Supports partial allocation/backorder; explicit per-line quantities supported; requesting more than unallocated demand is rejected. No double allocation because the write lock serializes allocators and `stock.reserved <= stock.on_hand` is a CHECK backstop.
- **Shipping** (SO must be OPEN): ships only reserved quantities; explicit quantities > reserved reject the whole shipment (`INSUFFICIENT_RESERVED`); omitted lines ship all reserved. Units are consumed from allocation rows (lowest bin code first), decrementing `stock.on_hand` and `stock.reserved` together, incrementing `qty_shipped`, writing `shipment_lines`, a negative SHIPMENT movement and a SHIP allocation event atomically. Multiple partial shipments allowed; status derives to FULFILLED when every line is fully shipped.
- **Cancellation** (SO OPEN): for each line releases every active allocation (`RELEASE` event, stock.reserved decreases) and sets `qty_canceled = ordered − shipped`; status becomes CANCELED. Completed shipments are untouched; canceled orders cannot allocate/ship (returns remain allowed). Draft orders cannot be canceled — edit or post them.
- **Returns:** recorded against specific original `shipment_lines`; net returnable = shipped line qty − already returned qty. Excess or duplicate returns reject (`EXCESSIVE_RETURN`). Accepted units are restocked as available stock in the selected bin (`RETURN` movement) and **do not reopen demand**. Only disposition is `RESTOCK` (damaged/scrap is out of scope).
- **Transfers:** only `on_hand − reserved` is movable, source ≠ destination, two ledger rows (`TRANSFER_OUT`, `TRANSFER_IN`) in one transaction; reservations stay owned by their original bin. Impossible transfers reject with available/on-hand/reserved evidence.
- **Adjustments:** non-zero signed integer, mandatory non-empty reason; cannot make on-hand negative or below `reserved`; posts `ADJUSTMENT` movement with document row.
- **Status derivation:** sales `DRAFT → OPEN → FULFILLED`; cancel sets `CANCELED` (dominates). PO `DRAFT → OPEN → PARTIALLY_RECEIVED → RECEIVED`, or `CANCELED` while not received. Managed in services and recorded in `order_events`.

## Concurrency, atomicity and idempotency

- Every mutating service uses `BEGIN IMMEDIATE` (`app/db.py: write_tx`), taking SQLite's single write lock before any reads inside the operation. Concurrent writers therefore queue on a 15 s `busy_timeout` and each sees the previous writer's committed state; readers run concurrently under WAL snapshots. Any raised error rolls the whole transaction back — there are no partial multi-line effects or phantom movements.
- **Durable operation keys:** every stock/commitment-changing endpoint (`receive`, `allocate`, `ship`, `cancel`, `returns`, `transfers`, `adjustments`) requires `idempotency_key`. Inside the same transaction the server checks `(scope, key)`. Same key + same canonical request hash → stored response is replayed with `"replayed": true` without touching stock. Same key + different body → `409 IDEMPOTENCY_CONFLICT`. Keys are stored in `idempotency_keys` atomically with the operation, so a crash/retry cannot repeat a posted movement. The UI generates one UUID per modal/action, keeps it across failed attempts (including network errors) and reuses it when the user retries; list/detail allocations keep the key until success.
- SQLite `CHECK` constraints, FKs and triggers are the backstop if a future code path forgets a rule. Low-level `IntegrityError`s are mapped to a safe `409` rather than leaking SQL.
- Designed failure examples covered by tests: over-receipt on second line of a multi-line receipt rolls back the first; concurrent allocation of the last 20 units gives exactly one winner (20) and one backorder (0 allocated), never oversell; two simultaneous shipments with the same idempotency key create one shipment and one stock decrement.

## Persistence, migrations, reset

- `init_db()` applies `app/schema.sql` version 1 inside a transaction and records it in `schema_migrations`. Startup is idempotent; a newer database version is refused rather than opened blindly.
- State survives restart because everything is in SQLite (no in-memory business state); the HTTP server creates a fresh connection per request.
- **Demo reset is separate from live work:** `POST /api/reset-demo` requires the exact body phrase `RESET DEMO` (and CLI `python -m app.seed --reset --confirm "RESET DEMO"`). It first writes a timestamped SQLite online backup to `data/backups/`, then clears all tables and re-seeds the fixture in a single transaction. Audit-table immutability triggers allow deletes only while the transaction-local `settings.allow_demo_reset` flag is set, so normal application paths cannot erase history.
- Fixture (`app/fixture.py`): bins A-01/B-01/C-01; W-100 60@A-01 + 40@B-01; G-200 20@A-01; extra SKUs H-400 (24@A-01, 12@B-01), P-300 (4@A-01, reorder 8 → low), L-500 (5@B-01, reorder 15 → low); 2 suppliers; 2 customers; opening balances as `OPENING` movements; one open PO for 40 P-300 (independent demo record). No reservations initially. The benchmark scenario is reproducible via UI or tests.

## API and module boundaries

- JSON API under `/api/*` (all errors `{"error":{"code","message","details?"}}`): health `GET /api/health` (`app: warehouse-002-sonnet-rescue`, model, root, port, schema/fixture versions); `GET /api/master`, `/api/summary`, `/api/reconcile`; CRUD for products/locations/suppliers/customers; purchase orders (`POST /api/purchase-orders`, `PUT /{id}`, `POST /{id}/post|receive|cancel`); sales orders (`POST`, `PUT /{id}`, `POST /{id}/post|allocate|ship|cancel`); `POST /api/returns`; `POST /api/transfers`; `POST /api/adjustments`; reads `/api/shipments`, `/api/returns`, `/api/movements` (filters); CSV `/api/export/stock.csv`, `/api/export/movements.csv`; `POST /api/reset-demo`.
- Service modules own validation, invariants, transactions and audit rows; `server.py` only routes, parses JSON and maps exceptions to HTTP statuses (`400/404/409/500`). UI calls the same authoritative endpoints; disabling a button is never the enforcement.

## Policies, trade-offs and known limitations

- Low stock = total on-hand ≤ reorder point (reorder point > 0); stockout = total on-hand 0. Overdue SO = OPEN with due date before today and remaining demand > 0; overdue PO = OPEN/PARTIALLY_RECEIVED with expected date before today and outstanding > 0. Dates are date-only local dates; timestamps are UTC ISO strings.
- Reservation order is deterministic: order line order, then bin code ascending. No bin ranking/picking strategy beyond that, no lot/serial tracking, no multiple UoM conversion, no pricing/invoicing/tax.
- Returns support only acceptable/restock disposition at a header-level bin; no scrap/quarantine disposition or per-line bin. No order-line-level cancellation (order-level unshipped balance only). No PO receiving without a PO.
- No authentication — designed for single-user local loopback use (`127.0.0.1:9761`), bound to loopback only.
- CSV export downloads UTF-8 without BOM; Excel may need an import step for non-ASCII names. Names are fictional seed data.
- SQLite single-writer limits write throughput under high concurrency; adequate for a small warehouse workstation. No multi-process clustering.
- Omni candidate registration: `omni.candidate.json` and `omni.app.json` are provided at the repo root. The installed Omni profile has no registration for the `deekseek_4.1` project and discovery does not include `Documents`; nothing in Omni was modified. See `docs/OMNI.md` for the ready-to-register manifest and minimal owner steps.

## WAREHOUSE-002 rescue changes

- **Schema v2** (`app/schema_v2.sql`): update/delete triggers on receipts, shipments, returns, transfers and adjustments. Additive; applied to existing v1 databases at start. A v1 build refuses to open a v2 database.
- **Reconciliation** compares `stock.reserved` and `allocations` with the append-only `allocation_events`, and every posted document with its stock movements.
- **Local request guards:** loopback `Host` only, same-origin writes only, `Content-Type: application/json` required on POST/PUT.
- **Input bounds:** integers are limited to 1,000,000,000; dates must be exactly `YYYY-MM-DD`.
- **Order creation** accepts an optional `idempotency_key` (the UI always sends one).

