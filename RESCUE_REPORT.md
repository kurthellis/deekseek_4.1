# WAREHOUSE-003 — Independent Engineering Rescue Report

**Application:** Warehouse-003 — DeepSeek Max (inherited WAREHOUSE-001 DeepSeek implementation)
**Repository:** https://github.com/kurthellis/deekseek_4.1
**Baseline verified:** `371fd19ef807d1e17f387ab3a91f85eacc4cdd8d` (source `experiment/warehouse-001-deepseek`, cloned and checked out at that exact commit before changes).
**Destination branch:** `experiment/warehouse-003-deepseek-max`
**Published implementation commit SHA:** `03c0623c0b002d5e417748938881f5b1e80568d0` (all implementation, tests and report content; a metadata-only follow-up commit updates this report with the verified remote tip and is reported in the final delivery response).

## 1. Assessment of the inherited application

The inherited application is a complete, genuinely functional local warehouse manager: Python standard-library backend, SQLite WAL database with CHECK/UNIQUE/FK constraints and append-only triggers, transactional `BEGIN IMMEDIATE` write path, durable idempotency keys, vanilla-JS single-page UI, CSV exports, deterministic fixture, and 18 passing unittest tests. The core domain write path (receipt, allocate, ship, cancel, return, transfer, adjust) was sound and preserved as-is.

The main weaknesses were around **trustworthiness of evidence and error handling**, not the primary happy path:

- Several posted floor documents were not actually protected by triggers even though `docs/ARCHITECTURE.md` claimed posted documents block edits/deletes.
- Reconciliation compared projections against totals, but did not check posted documents against the movements that cite them, nor the reservation projection against the allocation event ledger, and it read across multiple autocommit snapshots.
- Date parsing accepted non-zero-padded dates (e.g. `2026-1-5`) and stored them verbatim, breaking lexicographic overdue comparisons.
- Malformed numeric query parameters produced an HTTP 500 with an internal traceback instead of a validation error.
- Unread request bodies on error/404 paths desynchronized HTTP keep-alive connections.
- The handed-over identity, port, launcher and Omni manifests belonged to the original experiment, not the required independent Warehouse-003 delivery.

## 2. Defects independently discovered

| ID | Severity | Defect | Consequence for a real warehouse | Status |
|----|----------|--------|-----------------------------------|--------|
| D-01 | High | `purchase_receipts`, `purchase_receipt_lines`, `shipments`, `shipment_lines`, `returns` header, `stock_transfers`, `stock_adjustments` had no UPDATE/DELETE immutability triggers (only movements, allocation events, order events, return lines and posted orders were guarded). | Posted documentary evidence behind stock movements could be silently rewritten or deleted directly in SQLite (or by a future code path), breaking audit traceability; architecture note overstated protection. | **Fixed** — schema v2 triggers + forward migration `app/migrate_v2.sql`; demo reset still explicitly allowed via its existing flag. |
| D-02 | High | Reconciliation blind spots: no check that receipt/shipment/return/transfer/adjustment documents match the `stock_movements` rows citing them; no check that `allocations` matches the `allocation_events` ledger; no orphan movement-reference check; multiple SELECTs ran in autocommit mode rather than one consistent read snapshot. | A phantom movement paired with a matching stock projection would reconcile "OK"; concurrent writers could cause false discrepancy reports. Operators could not trust the reconciliation verdict. | **Fixed** — single WAL read transaction (`db.read_tx`) plus document-vs-ledger, orphan-reference, and allocation-vs-allocation-events checks. |
| D-03 | Medium | `date_field` validated with `strptime` but returned the original string; non-padded dates such as `2026-1-5` were stored verbatim. | Lexicographic `due_date < today_iso()` / `expected_date < today` comparisons misclassify overdue orders and POs; inconsistent stored dates. | **Fixed** — normalize parsed date to `YYYY-MM-DD` (invalid calendar dates still rejected). |
| D-04 | Medium | Numeric query parameters were parsed with bare `int(...)` in `server.py` / `ledger.py` (`/api/movements?limit=abc`, `product_id=abc`, `offset=xyz`, `/api/transfers?limit=...`, `/api/adjustments?limit=...`). | HTTP 500 with server traceback for malformed filters; UI/API consumers get opaque failure instead of actionable 400. | **Fixed** — `query_int` / `_optional_id` return `400 INVALID_FILTER` with field details. |
| D-05 | Medium | POST/PUT handlers returned 404/validation errors without consuming the request body on several paths. | On an HTTP/1.1 keep-alive connection the unread body was parsed as the next request line, producing 501/400 and closing the connection; browser retries/reuse could fail unpredictably. | **Fixed** — request-body consumption tracking and draining in `_guard`; oversized bodies close the connection. |
| D-06 | Low | Launcher always wrote logs to the default repo `data/logs`, ignoring `--data-dir`/`--db`. | Runtime logs from a custom isolated data directory were written into the application checkout. | **Fixed** — launcher resolves the chosen data directory. |
| D-07 | Required delivery | Identity/port/launcher/manifests/docs still used `warehouse-001-deepseek`, port 9761 and the old launcher name. | Not an independent Warehouse-003 installation; could conflict with the original app on port 9761. | **Fixed** — `warehouse-003-deepseek-max`, port 9766, `Launch Warehouse-003 (DeepSeek Max).cmd`, `DeepSeek V4.1 Flash`, updated Omni manifests/docs/UI branding; old launcher removed. |

## 3. Architectural changes

- **Schema version 2** (`app/schema.sql`, `app/db.py`, `app/migrate_v2.sql`): added 14 append-only triggers for posted floor documents; forward-only migration applies them to existing v1 databases with no data rewrite; fresh databases record both migration rows.
- **Read snapshot helper** (`db.read_tx`): used by reconciliation for one consistent WAL view.
- **Reconciliation checks** (`app/reporting.py`): `RECEIPT_LEDGER_MISMATCH`, `SHIPMENT_LEDGER_MISMATCH`, `RETURN_LEDGER_MISMATCH`, `TRANSFER_LEDGER_MISMATCH`, `ADJUSTMENT_LEDGER_MISMATCH`, `ORPHAN_MOVEMENT_REFERENCE`, `ALLOCATION_LEDGER_MISMATCH`, `ORPHAN_ALLOCATION_EVENTS`; all remain read-only and surface evidence without repair.
- **HTTP boundary hardening** (`app/server.py`): typed query parsing, body draining, documented identity constants.
- No rewrite of business services, no UI framework change, no new dependencies.

## 4. Tests before and after repairs (evidence)

**Tests actually executed:**

- **Inherited baseline (`371fd19...`)**: `python -m unittest discover -s tests -v` -> **Ran 18 tests, OK** (observed 13.3 s).
- **New regression tests against untouched baseline** (`tests/test_rescue_regressions.py`, 6 test methods before adding the migration test): all failed as expected: non-padded date returned `'2026-1-5'` instead of `'2026-01-05'`; posted-document update/delete cases failed for receipts/lines/shipments/lines/returns/transfers/adjustments (12 subcase failures); reconciliation reported `ok` for phantom receipt movement and allocation-ledger tamper; malformed query params returned 500 with tracebacks; keep-alive test saw the unread body parsed as `'{"ignored":"body"}GET /api/health'` and got 501.
- **After repairs**: `python -m unittest discover -s tests -v` -> **Ran 25 tests in 19.338s, OK** (18 inherited + 7 new regression tests including v1→v2 migration test). No inherited behavioral assertion was weakened; only the required identity assertions in `test_http.py` (`app`, `model`, HTML title) were updated to the mandated Warehouse-003 identity.
- **End-to-end application verification** (`e2e_check.py`, real server process on 127.0.0.1:9766, isolated checkout `data/`): see section 5.

## 5. Verification status

**Tests actually executed (evidence):**

- Baseline full suite on `371fd19...`: 18 tests, OK.
- New regression tests on baseline: all 6 methods failed (date normalization, posted-document immutability with 12 subcase failures, two reconciliation blind spots, malformed query 500s, keep-alive desync).
- Final full suite after repairs: **Ran 25 tests in 19.338s — OK** (log captured locally during session; not committed as a runtime artifact).
- **End-to-end on real application process, port 9766, checkout-isolated `data/`** (executed):
  - `GET /api/health` returned `app=warehouse-003-deepseek-max`, title `Warehouse-003 — DeepSeek Max`, model `DeepSeek V4.1 Flash`, port 9766, schema_version 2, root matching the checkout.
  - `GET /` and `/static/app.js` returned 200 with Warehouse-003 / DeepSeek Max branding.
  - Created + posted process order `SO-0001` (W-100 qty 75), allocated it with idempotency key `e2e-alloc-1` -> `allocated_total=75`; `GET /api/reconcile` returned `ok=true`.
  - Terminated and restarted the server process: `SO-0001` persisted with reserved 75; reconciliation still `ok=true`.
  - Posted demo reset with exact phrase `RESET DEMO`: backup `warehouse-before-reset-20261215T020814256Z.db` written; fixture restored to 165 on hand across SKUs; reconciliation `ok=true`.
- Migration unit test (executed in final suite): simulated v1 database missing the 14 new triggers and version-2 row; `init_db()` migrated it to schema version 2 and reinstalled every trigger.

**Verified through inspection only:**

- Launcher `.cmd` contents (Python discovery, `cd /d "%~dp0"`, `python -m app.launcher`, pause on error) and `app/launcher.py` port-conflict/log-directory handling.
- Omni manifest structure/fields and owner registration instructions; no Omni profile or shared infrastructure was modified.
- UI HTML/JS static strings and routes (jsdom/browser click-through not automated).

**Not verified / not executed:**

- No double-click execution of `Launch Warehouse-003 (DeepSeek Max).cmd` or automated visible-browser interaction test; equivalent server process (`python -m app --port 9766`) and HTTP/static UI were exercised.
- No Omni Library registration/launch (requires owner registration step; cannot be completed safely without modifying shared Omni profile).
- No high-load performance benchmark beyond inherited two-thread races.
- Excel opening of CSV exports not re-tested.

**Known remaining limitations (not regressions):**

- Draft sales orders still show arithmetic `backordered` (ordered minus reserved) in list/detail even though draft demand is not posted; cosmetic/reporting ambiguity left unchanged to preserve existing semantics.
- Reset backup is taken immediately before the wipe as inherited; a tiny concurrent-write window between backup and the destructive transaction remains (single-user local app).
- Dashboard summary composes several read helpers, so its KPIs are not a single snapshot (the reconciliation endpoint itself now uses one consistent read snapshot).
- Inherited scope limits remain: RESTOCK-only returns, order-level cancellation, no auth/roles, no lot/serial tracking, no UoM conversion, no pricing/invoicing, SQLite single-writer, CSV UTF-8 without BOM.

## 6. Exact launch instructions

1. Checkout is at `C:\Users\carri\Documents\Warehouse-003\deepseek-max` (branch `experiment/warehouse-003-deepseek-max`).
2. **One-click Windows:** double-click `Launch Warehouse-003 (DeepSeek Max).cmd` in that folder. It detects `python` (3.10+), runs `python -m app.launcher`, starts on `127.0.0.1:9766`, logs to `<checkout>\data\logs\server.log`, and opens the browser once `/api/health` confirms `app == "warehouse-003-deepseek-max"`. A port conflict is reported and the other process is left untouched (exit code 2).
3. **Manual:** `cd C:\Users\carri\Documents\Warehouse-003\deepseek-max` then `python -m app --port 9766` (optional `--data-dir DIR` or `--db PATH`; `python -m app.launcher` adds browser auto-open and logging).
4. **Tests:** `python -m unittest discover -s tests -v` (stdlib only; no install step).
5. **Demo reset:** UI "Reset demo data…" with phrase `RESET DEMO` (backup written to `data\backups\` first), or `python -m app.seed --reset --confirm "RESET DEMO"`.
6. **Runtime data:** SQLite database, backups and logs live under `<checkout>\data\` (`warehouse.db`, `backups\`, `logs\`), isolated from Warehouse-001/002 installations and port 9761.

## 7. Omni compatibility status

- `omni.candidate.json` (`omni.local-app/1`) and `omni.app.json` (`omni.app/1`) updated for id `warehouse-003-deepseek-max`, title `Warehouse-003 — DeepSeek Max`, port range `[9766, 9766]`, identity probe `GET /api/health` matching `app == "warehouse-003-deepseek-max"` and `root == "{checkout_posix}"`, report `RESCUE_REPORT.md`, owner data `warehouse-data` -> `{checkout}/data`, `app_migrates_on_start` (v1 -> v2).
- **Registration not applied:** shared Omni profile/registration records and infrastructure were not inspected for modification or changed. Exact owner instructions (add one `profile\apps\deekseek-4.1.json`, Refresh, Open) are in `docs/OMNI.md`. Omni launch itself is **not verified**; independent launch is verified.
- App identity `GET /api/health` returns `app`, `id`, `title`, `model`, `version`, `port`, `root`, `pid`, `database`, `schema_version` (2), `fixture_version` (`warehouse-003-deepseek-max-v1`).

## 8. Resource accounting

- **Exact model designation:** DeepSeek V4.1 Flash 1214 (assigned model; UI/API reports `DeepSeek V4.1 Flash`).
- **Reasoning effort:** Maximum (per assignment).
- **Timestamps:** First local clock reading captured during audit: 2026-12-14 20:48:52 local; implementation commit timestamp 2026-12-14 ~21:13 local (see `git log -1 --format=%cI` for exact offset); task start was not instrumented (repository clone/checkout and initial inspection preceded the first clock reading).
- **Approximate time spent:** Not separately instrumented; clock evidence covers repair, verification, documentation and publication from 20:48:52 to completion (see git commit timestamp); inspection occurred before that. No fabricated precision.
- **Tokens:** input, cached input, cache-write and output token counts: **unknown** (not exposed by the session; recorded as null, not estimated). **Actual billed cost:** unknown/null. **API-equivalent cost:** unknown/null.
- **Files/lines added, modified, removed (implementation commit `03c0623`):** 22 files changed, 694 insertions(+), 96 deletions(-); new files `app/migrate_v2.sql` (51), `tests/test_rescue_regressions.py` (185), `RESCUE_REPORT.md` (110+), renamed one-click launcher; no files under `README.md` spec changed.
- **Human interventions:** none during implementation/verification (initial assignment brief only).
- **External models/subagents:** none (no subagents, no external coding models, no cross-branch/model inspection, no paid/cloud services).


