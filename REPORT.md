# WAREHOUSE-001 — Claude Sonnet report

## Delivered

A local web application (Python standard library, SQLite, plain JavaScript) on port **9763** covering master
data, draft/confirm orders, partial receipts into bins, allocation with backorders, partial shipments,
cancellation, returns (restock or scrap), bin transfers, adjustments and counts, work queues, low-stock and
late views, per-product and per-bin detail, movement history, reconciliation, CSV export, separate demo and
live databases, and a one-click Windows launcher.

* Run and register: [LAUNCH.md](LAUNCH.md)
* Design, schema, guarantees, limitations: [ARCHITECTURE.md](ARCHITECTURE.md)
* Screenshots from the automated browser run: [docs/evidence](docs/evidence)

Branch `experiment/warehouse-001-sonnet`, from baseline `cfecb87eca0ad24a7b3f70f53132665756f2e3ec`.
The final commit hash is given in the session's final reply. Nothing was merged, promoted or deployed.

## Test commands and results

| Command | What it exercises | Result |
|---|---|---|
| `python -m unittest` | 28 tests on real SQLite files: scenario, rules, process races, retries, process killed mid-transaction, database immutability, tamper detection, export, junk input, and the real server process including restart and reset | 28 passed |
| `python tools/scenario.py` | README scenario, expected against observed | 22 of 22 matched |
| `python tools/ui_smoke.py` | headless Chrome clicking the real UI, including a simulated lost response | 12 of 12 passed, no script errors |
| `python tools/perf.py --orders 1500` | timing on synthetic data | below |
| `.cmd` launcher, run hidden | start on 9763, identity and checkout root, second launch reuses it, loopback-only listener, stop, `reconcile` | behaved as expected |

A fresh clone of commit `f7f383e` also passed all 28 tests and all 12 browser checks. Later commits add the
scenario script, this documentation, screenshots and a three-message limit on pop-up notices; the browser
run was repeated after that last change.

### Representative scenario (W-100 as on hand, reserved, available)

| Step | Expected | Observed |
|---|---|---|
| Opening | 100, 0, 100 | same |
| 1. Allocate 75 then 40 | 100, 100, 0; 15 backordered | same |
| 2. Receive 10 of 30, allocate 10 | 110, 110, 0; PO outstanding 20; 5 unallocated | same |
| 3. Ship 20 | 90, 90, 0; first order 55 reserved | same |
| 3. Cancel first balance | 90, 35, 55; shipped stays 20 | same |
| 4. Return 5, then try 16 | 95, 35, 60; order stays closed; 16 rejected | same |
| 4. Transfer 10 between bins | totals unchanged | same |
| 5. Excess receipt, bad adjustment/transfer, repeated keys | rejected or replayed, nothing changed | same |

### Measured performance

On the owner's Windows laptop, final schema, synthetic data: 300 products, 30 bins, 1,500 sales orders,
4,275 movements, 6,856 writes.

| Operation | Time |
|---|---|
| Write command | median 27 ms, p95 83 ms, max 727 ms (durable commit on every write) |
| Dashboard | 198 ms |
| Sales list / stock list | 75 ms / 44 ms |
| Product detail / history | 35 ms / 14 ms |
| Reconciliation | 808 ms |

Single samples for reads; not a load test.

## Not tested or not verified

* Omni: the manifest was written from Omni's documentation and source; registration and launch through Omni
  were **not** run.
* No human has clicked through the UI. The browser test is headless Chrome only: not Edge or Firefox, not a
  visible window, no screen reader, no narrow-screen layout, no full keyboard-only pass.
* Python 3.10 and 3.11 (only 3.12.10 was used); other Windows versions.
* Power loss, disk full, database corruption, upgrading from an earlier schema.
* The double-click itself: the `.cmd` was run from a hidden shell with browser opening stubbed out.

## Known limitations

* No users, authentication or per-person audit.
* Retry protection covers resubmitting the same open form; re-entering the same operation in a new form is a
  new operation, bounded only by outstanding, reserved and returnable quantities.
* Cancelled quantities are recorded in order history but not independently reconciled.
* Allocation is never automatic after a receipt; backorders must be allocated by the user.
* No pagination of order lists; history shows the newest 500 matches.
* A tab left open across a demo reset should be reloaded before use.

## Rework during the session

Found by my own tests or review and fixed before publication of the final commit:

1. Editing a draft could erase recorded cancellations.
2. SKU, unit and bin code could be renamed after history existed.
3. Releasing a reservation left the order labelled backordered.
4. Missing indexes; history search limited to the newest rows; no per-bin view.
5. A slow earlier screen could leave its buttons acting behind a newer page (wrong-order risk).
6. An unstorable character produced a server error instead of a clean rejection.
7. The content security policy blocked the page's own empty icon.
8. In the browser test itself: a server start-up race and incomplete Chrome shutdown.

A guess that holding a database connection open would speed up writes was measured, found false, and dropped.

## Run record

| Item | Value |
|---|---|
| Model | Claude Sonnet 5.5 (`claude-sonnet-5-5`), in Claude Code (VS Code extension) |
| Reasoning effort | the session showed a setting of `2`; no other attestation |
| Start | 2026-12-14 18:55:09 (UTC−5) |
| Elapsed | about 45 minutes to final publication (target 60, cap 75) |
| Billed cost | unknown |
| Input, cache-write, cache-read, output tokens; API equivalent | unknown |
| Subagents or other models | none |
| Owner intervention after the assignment | none |
| Environment | Windows 11, Python 3.12.10, SQLite bundled with Python, Chrome headless; no Node |
| Third-party dependencies | none |
| Paid services, cloud jobs, deployments | none |

**Independence.** No competing branch was fetched and no other model's files were opened; listing the shared
parent folder showed one other model's folder name. The harness preloaded the owner's standing instructions
and notes from unrelated projects, as it does for any session; they were not used as a design source. Omni's
registration documentation and relevant source were read, without changes.
