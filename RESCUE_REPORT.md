# WAREHOUSE-002 — Sonnet Rescue Report

Base: `experiment/warehouse-001-deepseek` @ `371fd19ef807d1e17f387ab3a91f85eacc4cdd8d`.
Branch: `experiment/warehouse-002-sonnet-rescue`. `README.md` (specification) and `REPORT.md` (original author's report) are unchanged; REPORT.md describes the pre-rescue build.

## Launch and test
- Double-click `Launch Warehouse-002 (Sonnet Rescue).cmd` (port **9765**, Python 3.10+, no other dependencies). A second launch opens the running instance.
- Manual: `python -m app --port 9765`
- Tests: `python -m unittest discover -s tests`
- Omni candidate id: `warehouse-002-sonnet-rescue` (`omni.candidate.json`, `omni.app.json`). Nothing was registered and no shared registry was touched.

## Assessment of the inherited build
Sound core: stdlib Python + SQLite, `BEGIN IMMEDIATE` writes, stock CHECK constraints, idempotent stock movements, a working UI. Its 18 tests passed and the main scenario was correct. They did not cover hostile requests, out-of-range input, or whether reconciliation could actually detect reservation errors. The architecture was kept.

## Defects found and corrected
"Reproduced" means a new test failed on the inherited code before the fix.

| # | Severity | Defect | Fix | Reproduced |
|---|---|---|---|---|
| 1 | High | Any web page open in the same browser could send writes, including the destructive demo reset (no Origin, Host or Content-Type check) | Loopback Host only, same-origin writes, JSON content type required | yes |
| 2 | High | Reconciliation compared reservations with another mutable table, so a consistent error in both passed; documents were never matched to stock movements | Compare with the append-only allocation log; match every document to its movements | yes (reservation case) |
| 3 | High | Very large quantities were accepted or caused HTTP 500; large stored values can overflow SQLite sums | Integers bounded at 1,000,000,000 | yes |
| 4 | Medium | A rejected request left its body unread on a kept-alive connection, breaking the next request | Read the body before routing | yes |
| 5 | Medium | Non-numeric query parameters returned HTTP 500 | Return 400 | yes |
| 6 | Medium | Dates such as `2026-1-5` were accepted, which breaks overdue comparison | Require `YYYY-MM-DD` | yes |
| 7 | Medium | Retrying order creation duplicated the order, although the UI says retry is safe | Optional idempotency key, sent by the UI | yes |
| 8 | Medium | Posted receipts, shipments, returns, transfers and adjustments could be rewritten or deleted in the database | Schema v2 triggers (additive migration) | yes |
| 9 | Low | CSV exports allowed spreadsheet formula injection | Prefix formula-like text with an apostrophe | yes |
| 10 | Low | Draft and closed orders were shown as backordered | Only OPEN orders can be backordered | yes (draft list) |
| 11 | Medium | A second click on the launcher reported a port conflict | Open the running instance of the same checkout | found by reading; fix checked by live launch |
| 12 | Low | Editing a draft containing an inactive product silently selected a different product | Keep the original selection | found by reading; fix not tested |

Also changed: candidate identity and port, and the launcher now tries `py -3` before `python` (precaution, not a reproduced defect).

## Verification
- Inherited suite before changes: 18/18 passed.
- New tests: 10 in `tests/test_rescue.py`; on inherited code 9 failed and 1 errored.
- After changes: 28/28 passed. Three identity assertions in `tests/test_http.py` (app id, model label, page brand) were updated for the new candidate name; no behavioural expectation changed. `tests/__init__.py` was added so both test files import cleanly.
- Upgrade: a database created and used by the inherited code migrated v1 → v2, reconciled, and could still be demo-reset.
- UI: the real `app.js` was driven by an injected script in headless Edge on a temporary copy: create order, allocate, ship, return, purchase order, adjust, transfer, reconcile. All succeeded.
- Launcher: the `.cmd` started the server on 9765; a second launch exited 0 with "Already running" (browser opening was suppressed for the test).

## Outstanding and not checked
- No visual or screenshot review, manual clicking, accessibility check, load or performance test, or Excel import check. Omni launch not tried.
- A response lost after commit is retry-safe only while the same dialog stays open; reopening it creates a new key.
- Deactivating a product (API only) blocks transfer and adjustment of its remaining stock.
- Low stock is judged on on-hand, not available. Ledger view shows the latest 300 rows without paging. CSV has no BOM.
- A v2 database cannot be opened by the original build.
- No authentication; single local user. Someone with file access can still remove triggers.

## Resource accounting
- Model: Claude Sonnet 5.5 (`claude-sonnet-5-5`); reasoning effort setting shown by the harness: 2.
- Start 2026-12-14 20:20:03 (UTC-5); report written 20:24:04. The final push time is the branch tip's commit time.
- Approximate split from timestamps: inspection and reproduction about 1–2 min, repair about 1 min, verification and report the rest.
- Token consumption and billed cost: null (not observable).
- Human interventions: none after the assignment. Subagents and external models: none. No other branches were fetched.
- Changes against base: 21 files, +448 / -88 in total (before this line was edited). Source (`app/`, `web/`): 12 files, +236 / -55.
