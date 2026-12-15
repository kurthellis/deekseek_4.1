# Architecture

## Shape

```
web/                     browser UI (no rules of its own)
   │  JSON over loopback HTTP
warehouse/server.py      routing, request protections, workspaces
   ├── commands/         the ONLY write path (one transaction per command)
   ├── queries.py        read models and CSV, on query-only connections
   └── reconcile.py      read-only ledger comparison
warehouse/migrations/    versioned SQL (PRAGMA user_version)
```

Python standard library and SQLite only. For a single small warehouse on one PC this gives real
relational integrity with nothing to install, and every guarantee can be inspected in a few files.

## Schema

| Group | Tables | Notes |
|---|---|---|
| Master data | `products`, `locations`, `suppliers`, `customers` | case-insensitive unique SKU, bin code, name; never deleted |
| Orders | `purchase_orders` + `_lines`, `sales_orders` + `_lines` | lines carry `ordered/received/cancelled` or `ordered/reserved/shipped/cancelled` with a `CHECK` that the parts never exceed `ordered` |
| Fulfilment | `shipments`, `shipment_lines`, `returns` | `shipment_lines.returned <= quantity` |
| **Ledgers** | `stock_movements`, `reservation_events`, `order_events` | append-only; triggers abort `UPDATE` and `DELETE` |
| Projections | `stock` (product × bin), `reservations` (line × bin) | maintained by insert triggers on the ledgers |
| Retry safety | `operations` | one row per committed command, unique `idem_key`; every ledger row references it |

Key constraints: `stock CHECK (on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand)`;
`reservations.quantity >= 0`; composite foreign key so a reservation's product matches its order line;
integer type checks on quantities. Indexes cover every foreign-key path used by screens and
reconciliation (stock key, order lines by order and product, movements by stock key, operation, order line
and bin, reservations, shipments, returns, order events).

## Source of truth and consistency

Physical stock is the sum of `stock_movements`; commitments are the sum of `reservation_events`. Balances
are stored for fast reads but only triggers change them, inside the same statement as the ledger insert.
So an application bug that tries to overdraw or over-commit fails a database `CHECK` and rolls the whole
command back. Order status is **not stored**: it is derived from line quantities (`status.py`).
Order-line counters (`shipped`, `received`, `cancelled`, `returned`) are written by commands;
reconciliation checks the first, second and fourth against movements and records.

## Transactions, concurrency and retries

* Each command runs in one `BEGIN IMMEDIATE` transaction. SQLite grants one writer at a time *before*
  the command reads anything, so check-then-act sequences cannot interleave, across threads or processes.
  Waiting writers block for up to 15 s, then fail without saving anything.
* Every write needs an `Idempotency-Key`. The key, a hash of the request and the stored result commit in
  the same transaction as the effect. A retry returns the stored result; reuse of a key for a different
  request is refused (409). A rejected command leaves no trace and does not consume its key.
* The UI makes one key per opened form (and keeps a one-click action's key while its outcome is unknown),
  so resubmitting after a lost response cannot post twice. **Limit:** closing the form and entering the
  same thing again is a new operation; only business limits (outstanding, reserved, returnable) apply.
* Draft editing uses a `version` column to reject stale overwrites.
* Durability: WAL with `synchronous=FULL`.

## Failure handling

Any exception rolls back. Business rejections return 4xx with an actionable message. Unexpected faults
return 500, are logged to `logs/warehouse.log`, and the UI treats the outcome as unknown. A process killed
mid-command leaves nothing behind (tested with `os._exit` inside a receipt).

## Domain policies

| Topic | Policy |
|---|---|
| Allocation | explicit, never automatic on receipt; lowest bin code first; partial allocation allowed, shortfall backordered |
| "Backordered" | an allocation came up short and demand is still unallocated; a deliberate release clears the flag |
| Over-receipt | rejected |
| Shipping | reserved units only, several shipments per order |
| Cancel | unshipped demand only, with reason; releases only as much reservation as needed, highest bin first |
| Transfer / adjust | available stock only; adjustments need a reason and cannot go below reservations; a physical count is rejected if stock changed since the form was opened |
| Returns | against a shipment line, up to shipped minus already returned; *restock* adds available stock to a chosen bin, *scrap* records without adding stock; **never reopens demand** |
| Editing | only drafts without cancellations; SKU, unit and bin code freeze once used |
| Opening stock | an `opening` movement, once per product and bin before other history |

## API

`GET /api/{dashboard,stock[/id],sales[/id],purchases[/id],movements,masterdata,reconcile}?ws=demo|live`,
`GET /api/export/{stock,movements,open-demand}.csv`, `GET /api/identity`,
`POST /api/commands/<name>?ws=…` (headers `Idempotency-Key`, `X-Warehouse: 1`, JSON body),
`POST /api/demo/reset` `{"confirm": "RESET DEMO"}`.

## Security posture

Binds 127.0.0.1 only, checks the `Host` header (DNS rebinding), requires a custom header and JSON content
type for writes (cross-site requests), sends a content security policy, escapes all rendered values,
neutralises spreadsheet formulas in CSV. **There is no authentication or user identity**: anyone who can
use this PC can use the application, and history does not record who did what.

## Migrations

Numbered files in `warehouse/migrations/`, applied once each in their own transaction. A database from a
newer version is refused. There is one migration so far, so upgrading has not been exercised.

## Trade-offs and known limitations

* Single machine, single warehouse, no users, roles, prices, lots, serials, expiry or barcode input.
* Allocation and picking are bin-code ordered, not route- or age-optimised.
* Order documents cannot be deleted; an unwanted draft is cancelled.
* `cancelled` quantities are evidenced by `order_events` text but not independently reconciled.
* Lists load in full (history shows 500, with server-side search); no pagination for orders.
* A browser tab left open across a demo reset refers to the old record ids; reload after resetting.
* The server is Python's threaded HTTP server: adequate for one local user, not for network exposure.
