# Warehouse-001 (Claude Opus): architecture note

## Shape

```
web/ (vanilla JS SPA) ──HTTP/JSON──> warehouse/server.py (thin adapter, stdlib http.server, threaded)
                                         │ reads                    │ writes
                                         ▼                          ▼
                                warehouse/queries.py        warehouse/services.py  ← the only write path
                                (lists, summary,            (validation, invariants, transactions,
                                 reconciliation, CSV)        idempotency, status derivation)
                                         └────────── warehouse/db.py (schema v1, migrations, triggers) ── SQLite file
```

Python 3.11+ standard library only (`sqlite3`, `http.server`): no dependency install, nothing to lock, so
`python -m warehouse` runs anywhere Python is present. The UI is a hash-routed single page with no build step.

## Schema and relationships

| Table | Role | Key constraints |
|---|---|---|
| `product`, `location`, `supplier`, `customer` | master data | unique SKU / bin code / names (case-insensitive), non-empty text, integer reorder point ≥ 0 |
| `purchase_order` → `po_line` | inbound demand | status enum; `qty_ordered > 0`, `qty_received + qty_closed ≤ qty_ordered`; one line per SKU per PO |
| `sales_order` → `so_line` | outbound demand | status enum; `qty_reserved + qty_shipped + qty_canceled ≤ qty_ordered`; `qty_returned ≤ qty_shipped` |
| `stock` (product, location) | **projection**: physical on-hand and reserved per bin | integers, `0 ≤ reserved ≤ on_hand` (CHECK) |
| `reservation` (so_line, location) | **projection**: which order line owns how many reserved units in which bin | `qty > 0` |
| `op` | one row per posted business operation (transaction header) | `idem_key UNIQUE`, request hash, stored result; append-only (trigger) |
| `movement` | **ledger** of every physical change (OPENING, RECEIPT, SHIPMENT, TRANSFER_OUT/IN, RETURN, ADJUSTMENT), traced to op, SKU, bin and source line | `qty ≠ 0`; append-only |
| `reservation_event` | **ledger** of reservation changes (RESERVE, RELEASE, CONSUME) | append-only |
| `receipt`/`receipt_line`, `shipment`/`shipment_line`, `return_line` | posted documents | positive quantities; shipment lines immutable except the `qty_returned` counter, which is CHECKed `≤ qty` |
| `status_history` | every order status change, with the op that caused it | append-only |

Indexes cover the hot paths: movements by (product, location), location, op, order line and time;
stock by location; order lines by product; orders by status; status history by entity.

Defence in depth: CHECK constraints make negative stock, over-reservation, over-receipt and over-return
impossible to store even if a service bug tried. Triggers make posted history (`op`, `movement`,
`reservation_event`, documents, `status_history`) append-only and forbid deleting lines of non-draft orders.

## Source of truth and consistency

The ledgers and posted documents are authoritative. `stock`, `reservation` and the quantity columns on order
lines are projections, updated **in the same transaction** as the ledger rows that justify them. They exist so
that availability checks are O(1) row reads under the write lock. The **Reconcile** view (`queries.reconciliation`)
recomputes each projection from the ledgers and documents and lists every difference. It never repairs.
It checks:

- on-hand against Σ movements;
- reserved against Σ reservations, and reservations against Σ reservation events;
- order-line reserved/shipped/returned against the documents and movements;
- PO received against receipts and receipt movements;
- that transfers conserve quantity;
- that stored order status equals the status derived from line quantities.

A real discrepancy is corrected with an explicit adjustment (with reason), which leaves its own audit trail.

Order status is **derived** from line quantities (`derive_so_status`, `derive_po_status`) after each operation and
recorded in `status_history` when it changes:
DRAFT → OPEN → BACKORDERED / ALLOCATED / PARTIALLY_SHIPPED → SHIPPED (all shipped), CLOSED (some shipped,
remainder canceled), or CANCELED (nothing shipped). The PO statuses are DRAFT → OPEN → PARTIAL → RECEIVED / CLOSED
(short-closed) / CANCELED.

## Business rules (documented policies)

- **Over-receipt:** rejected (no tolerance). Closing a PO short records `qty_closed` and keeps receipts intact.
- **Allocation:** explicit per order (manager decides priority). It reserves up to the open demand per line,
  optionally capped per line (`max_qty`), splitting across bins largest-available first. Any shortfall stays
  backordered. Receipts do **not** auto-allocate.
- **Shipping:** only reserved units ship. Each unit consumes the line's own reservation, from a given bin or from
  bins in code order, so one order can never ship another order's stock.
- **Cancel:** cancels open (unshipped) demand, consuming the unreserved part first and then releasing
  reservations. Shipped quantities are never touched.
- **Release:** returns a line's reservations to available stock without canceling demand (for re-prioritising).
- **Returns:** against a specific shipment line, never more than shipped minus already returned.
  RESTOCK adds available stock (default: the bin it shipped from). SCRAP records the return with no stock change.
  **Returns never reopen demand.**
- **Transfers:** only available (unreserved) units move. Reservation ownership stays pinned to its bin, so a
  transfer can never strand a reservation; to move reserved units, release first.
- **Adjustments:** need a reason. Enter either a signed change or a cycle-count result. Stock can't go below 0 or below the
  units reserved in that bin.
- **Drafts:** only DRAFT orders can be edited (lines replaced). Confirmed/issued orders are locked. This is
  enforced in the service layer and by triggers.

## Transactions, concurrency and idempotency

Every write runs in `Warehouse.execute`:

1. It opens a fresh connection and takes `BEGIN IMMEDIATE`, SQLite's single writer lock. All availability checks and the
   writes that depend on them happen under this lock, so two allocations (threads, requests, or even separate
   processes on the same file) are serialized and cannot both see the same free units. Readers use WAL snapshots
   and never block writers.
2. If an `Idempotency-Key` was supplied and already exists, it compares the stored request hash. The same request
   returns the stored result with `replayed: true` and posts nothing. A different request gets 409 `idempotency_mismatch`.
   The check happens under the write lock, and `op.idem_key UNIQUE` is the backstop.
3. It inserts the `op` row, runs the operation, stores the result, and commits.
4. Any exception (validation, constraint, or injected crash) rolls back everything, including the `op` row. A failed
   request leaves no trace, and retrying with the same key is safe.

The UI creates one key per rendered form and reuses it on network retry. A double click therefore posts once:
the UI smoke test shows the second submit replayed.

Durability: WAL journal with `synchronous=FULL`. The measured cost is about 34 ms median per write op on this laptop
(see REPORT.md).

**Guarantee as tested:** no oversell and no duplicate posting under concurrent requests to one database file.
This covers 6 threads racing for 20 units, 8 threads posting the same key, and two HTTP requests racing for the last units.

## Failure handling

- Domain errors map to 400 (validation), 404, or 409 (state, over-receipt, over-return, insufficient stock,
  idempotency mismatch). Their messages are written for the operator.
- Unexpected errors return 500 ("nothing was posted"). The traceback goes to `data/logs/server.log`.
- Cross-origin writes are refused: an `Origin` header that is not localhost gets 403. The server binds to 127.0.0.1.

## Migrations and data

`PRAGMA user_version` versions the schema. `db.migrate` applies pending numbered scripts atomically and refuses
to open a database newer than the code. Data lives in `data/warehouse-<workspace>.db` (git-ignored):

- **demo** is seeded with the deterministic fixture on first start. It can be reset only by typing `RESET DEMO`; the reset
  drops and recreates the schema in one transaction, then reseeds.
- **live** is never seeded or reset by the app.

## Trade-offs and limitations

- SQLite's single writer gives simple, provable serialization. Throughput is bounded by fsync latency. That suits one
  site and a few users; it is not a multi-site system.
- Projections are maintained in-transaction rather than recomputed on read. Reads stay fast, and reconciliation
  proves they agree.
- There are no users, roles or authentication: the app is local-only by design (README: no accounts). The audit trail records *what* and
  *when*, not *who*.
- Units are integers in each product's unit of measure. There are no lots, serials, expiry dates, unit conversions or costing.
- There is no pick/pack wave or label printing. A shipment is posted directly from reserved stock.
- Reset is demo-only, and its reseed runs after the schema rebuild. If reseeding failed, the demo database would be empty
  (and could be reset again), but it is never half-seeded inside one operation.
