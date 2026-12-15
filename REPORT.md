# WAREHOUSE-001: Claude Opus: engineering report

**Branch:** `experiment/warehouse-001-opus`, from baseline `cfecb87eca0ad24a7b3f70f53132665756f2e3ec` (verified as the branch
start). The final commit hash is reported in the publishing agent's final response; this file cannot contain its own hash.
`README.md` is the common specification and is left unchanged.

## What was delivered

A working local warehouse inventory and order management application.

- **Stack:** Python 3.11+ standard library only (`sqlite3`, `http.server`) plus a dependency-free JavaScript single-page UI.
  There is nothing to install.
- **Master data:** products (unique SKU, unit, reorder point), bins, suppliers, customers. Create from *Setup*; edit products from their detail page.
- **Purchase orders:** draft, edit and issue. Receive partially, over multiple receipts, putting away into any bin.
  Outstanding quantities are kept per line. Over-receipt is rejected. A PO can be closed short; a draft can be canceled.
- **Sales orders:** multi-line drafts, editable until confirmed. Then:
  - explicit allocation, split across bins, with an optional per-line cap; shortfalls are backordered;
  - release of reservations;
  - partial and multiple shipments from reserved stock only;
  - cancellation of unshipped demand, which releases reservations and never undoes shipments.
  Each line shows ordered, reserved, shipped, canceled, returned and unallocated quantities, plus the bins its reservations sit in.
- **Returns** against specific shipment lines: RESTOCK to a chosen bin, or SCRAP. Excess and duplicate returns are rejected.
  Returns do not reopen demand.
- **Stock operations:** transfers of available stock between bins, and adjustments or cycle counts with a mandatory reason,
  never below reserved stock.
- **Manager dashboard:**
  - headline totals (on hand, reserved, available, unallocated demand, on order);
  - low or short stock, backorders, and late sales and purchase orders;
  - shipping and receiving queues, and recent operations.
  Every item drills down to the order, product, bin or operation behind it.
- **Audit:** a filterable stock-movement history (SKU, bin, kind, order, text) and an operation log. Each operation shows
  its movements, reservation events, status changes and idempotency key. Each order has its status history.
- **Reconciliation:** a read-only view with 11 checks of the projections against the ledgers and documents. It reports
  discrepancies and never repairs them.
- **CSV exports:** stock by bin, movements (respecting the active filters), and a backorder report.
- **Keyboard:** `g` followed by `d`, `s`, `p`, `i`, `l`, `m`, `r` or `u` navigates; `/` focuses search; Esc leaves a field.
- **Workspaces:** separate demo and live databases. Demo reset requires typing `RESET DEMO`; live data is never seeded or reset.

Design and rationale: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). It covers the schema, constraints and indexes,
source of truth, transactions, idempotency, failure handling, migrations, trade-offs and limitations.

## Launch

- **One click:** double-click `Launch Warehouse-001 (Opus).cmd` in the application root. It starts the demo workspace on
  <http://127.0.0.1:9764/> and opens the browser. If the port is taken, it says so and does not start a second copy.
- **Command line:** `python -m warehouse [--workspace demo|live] [--port 9764] [--no-browser]`.
- **Data:** `data/warehouse-demo.db` and `data/warehouse-live.db`, with logs in `data/logs/server.log` (all git-ignored).
- **Requirements:** Python ≥ 3.11 on PATH (tested with 3.12.10). There is no lock file because there are no third-party dependencies.

## Tests (one command)

`run_tests.cmd`, or `python -m unittest discover -s tests -t .`. The real-browser UI smoke is separate:
`python tools/ui_smoke.py` (needs Chrome or Edge).

| Suite | What it exercises (real SQLite files, real HTTP, real browser; no mocks) | Result |
|---|---|---|
| `tests/test_domain.py` (15) | README scenario steps 1–5 with exact expected values; rejections leave state unchanged (excess receipt, draft receipt, issued-PO edit, transfers and adjustments, below-commitment, ship > reserved, cancel after ship); append-only triggers; idempotent receipt and shipment; key reuse with a different body → 409; failed request not remembered; injected crash mid multi-line shipment rolls back, then the retry succeeds once; invalid second line rejects the whole receipt; 6-thread race for 20 units; 8-thread duplicate key; tamper detection by reconciliation; CSV; demo-seed independence | **15/15 pass** |
| `tests/test_http.py` (2) | Full scenario over HTTP; retry replay; over-receipt 409; two concurrent HTTP allocations for G-200 (results 15 and 5, reserved = on-hand = 20); CSV export; reset confirmation; **server restart over the same file with identical totals and history**; confirmed reset restores the fixture | **2/2 pass** |
| `tools/ui_smoke.py` (11 steps, headless Chrome via DevTools protocol) | Create an order through the form, then allocate, ship 20 (double submit → second replayed, one shipment), cancel (status CLOSED), return 5, over-return error shown, product tiles 85/0/85, reconciliation page passes | **PASS** |

All three suites were run on Windows 11 against the final code: 17 tests in ≈ 21 s, and the UI smoke in ≈ 32 s.

### README scenario: expected vs observed (asserted in both the domain and HTTP tests)

| Step | Expected | Observed |
|---|---|---|
| 1. Allocate 75, then 40 | reserved 100, available 0, order 2 backordered 15 | 100 / 0 / 15; order 2 status BACKORDERED |
| 2. Receive 10 of 30 into B-01, allocate ≤ 10 to order 2 | PO outstanding 20, on hand 110, reserved 110, unallocated 5 | 20 / 110 / 110 / 5; PO status PARTIAL |
| 3. Ship 20 from order 1, then cancel its balance | 90/90, order 1 reserved 55 → reserved 35, physical 90, available 55, shipped 20 | as expected; order 1 CLOSED (shipped 20, canceled 55) |
| 4. Return 5, try 16 more, transfer 10 | physical 95, reserved 35, available 60; 16 rejected; totals unchanged | as expected; 409 `over_return`; order 1 stays CLOSED |
| 5. Excess receipt, invalid adjust/transfer, duplicate keys, race, mid-operation failure, restart, reconcile | no corruption or phantom movement | all assertions pass; reconciliation clean before and after restart |

Allocation order in step 1 takes order 1 first (60 from A-01, then 15 from B-01), then order 2 (25 from B-01).
That is largest-available bin first, and it is not special-cased for the fixture.

### Local Windows verification

- The launcher started the server; `/api/identity` answered on port 9764. A second launch exited with code 3 and a
  port-in-use message.
- The server was restarted, and the persisted demo data reloaded and reconciled.
- I reviewed headless Chrome screenshots of the dashboard (before and after a layout fix) and of a sales order. The product and reconciliation pages were exercised by the UI smoke.
- **Not tested:** a manual human click-through in a headed browser; Firefox and Safari; high-DPI and mobile layouts; Python 3.11 specifically.

### Measured performance (`python tools/bench.py`, this laptop)

- Durable write operation (one SQLite transaction, WAL, `synchronous=FULL`): **median 33.7 ms, p95 74.3 ms** over 400 ops.
- Dashboard summary query: 40.6 ms. Full reconciliation: 15.6 ms (418 ops, 207 movements).

## Omni delivery

`omni.candidate.json` is in the application root:

- id `warehouse-001-opus`, title "Warehouse-001 — Claude Opus", runtime python;
- `run: python -m warehouse --no-browser --port {port}`, with `ready.ports` [9764, 9764];
- identity probe `/api/identity`, expecting `app` = `warehouse-001-opus` and `root` = `{checkout_posix}`;
- `publication.ref` is this branch.

**Not registered.** The installed Omni Foundation lists candidate records (repository `omni.candidate.json` and
profile `local-apps` definitions alike) only while refreshing a *registered project*. No Warehouse project is registered,
and adding one is a shared registry change, so per the brief nothing in Omni was modified. To register, the owner:

1. Registers the repository `kurthellis/deekseek_4.1` as an Omni project with project id `warehouse-001`, using Omni's
   normal project registration, with this checkout (or a worktree of this branch) as a local checkout.
2. Presses **Refresh**. The record on `experiment/warehouse-001-opus` is then discovered, and **Open** launches and
   verifies it on port 9764.

The application launches independently of Omni through the launcher or `python -m warehouse`.

## Known limitations and deferred items

- No users, roles or authentication: local-only by design. The audit records what and when, not who.
- Single site; integer units per product's unit of measure; no lots, serials, expiry, costing or unit conversion.
- No pick lists, wave picking or labels: shipments post directly from reserved stock.
- Allocation is manual (explicit per order); receipts do not auto-allocate backorders. This is a documented policy, not an omission.
- Reserved units cannot be transferred; release them first. This is a documented policy.
- Products can be edited and deactivated through the API; bins, suppliers and customers can be created but not edited or deleted in the UI.
- The demo reset rebuilds the schema atomically and then reseeds. If reseeding failed, the demo DB would be left empty (and could be reset again).
- SQLite's single writer limits write throughput to roughly 30 ops/s on this disk, which is ample for a small warehouse.

## Model, effort, time, cost and resources

| Item | Value |
|---|---|
| Model | Claude Opus 5.5 (`claude-opus-5-5`), via Claude Code (VS Code extension) |
| Reasoning effort | unknown to the agent; owner attestation required |
| Start | 2026-12-14 18:53:27 −05:00 (first command timestamp) |
| Elapsed at final verification | ≈ 33 min at report writing; the final total is in the agent's final response |
| Tokens (input / cache write / cache read / output) | unknown (not observable by the agent) |
| Billed dollars and API-equivalent cost | unknown |
| Environment | Windows 11, Python 3.12.10, Git, Chrome (UI smoke only); i5-class laptop |
| Dependencies | none beyond the Python standard library |
| Subagents or other models | none |
| Human intervention | none after the initial brief |
| Rework | Small: three service-layer defects were caught by review or tests during development (stored-result metadata, unallocated total scope, missing result summary). The UI got a grid-overflow and local-time display fix after screenshots. The UI-smoke browser teardown was rewritten after Chrome children outlived the parent. |
