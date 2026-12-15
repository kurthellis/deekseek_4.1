# WAREHOUSE-001 engineering report

**GPT Sol** · Branch `experiment/warehouse-001-sol` · Baseline `cfecb87eca0ad24a7b3f70f53132665756f2e3ec`

The Windows workbench runs on `127.0.0.1:9762` from the Documents checkout. It supports purchase and sales drafts, partial receiving, bin-level reservation and shipment, backorders, cancellation, shipment-linked returns, stock transfers, adjustments, and reconciliation. The overview links to work queues and evidence. The movement ledger records signed stock and reservation changes. Inventory exports as per-SKU, per-bin CSV.

Double-click **Launch Warehouse.cmd** for working data or **Launch Warehouse Demo.cmd** for the benchmark fixture. [Launch, fixture reset, and Omni instructions](RUN.md). [Schema and transaction design](ARCHITECTURE.md).

## Verification

The Python suite passed on Windows from the assigned checkout in 11.293 seconds. It used real SQLite databases and real loopback HTTP. Run `py -3 -m unittest discover -s tests -v`.

| Fixture milestone | Expected W-100 physical / reserved / available | Observed | Other observations |
| --- | --- | --- | --- |
| Opening stock | 100 / 0 / 100 | 100 / 0 / 100 | A-01 held 60, B-01 held 40 |
| Allocate 75, then 40 | 100 / 100 / 0 | 100 / 100 / 0 | Second order backordered 15 |
| Receive 10 and allocate again | 110 / 110 / 0 | 110 / 110 / 0 | PO outstanding 20, second order backordered 5 |
| First order ships 20 | 90 / 90 / 0 | 90 / 90 / 0 | First order remaining and reserved each 55 |
| Cancel first order remainder | 90 / 35 / 55 | 90 / 35 / 55 | 20 shipped preserved, 55 canceled |
| Return 5, then transfer 10 | 95 / 35 / 60 | 95 / 35 / 60 | Closing bins A-01 35 and B-01 60, return linked to shipment, reconciliation balanced |

- Excess receipt and return, invalid transfer and adjustment, and failed multi-line receipt and shipment rolled back without extra history entries. Reusing a committed key with a changed payload returned a conflict.
- Two independent HTTP requests for the last five units produced one allocation and one conflict. Two concurrent initial requests with the same key produced one operation and one replay with the same operation ID.
- Reconciliation detected a deliberately changed stock balance without repairing it. CSV content and the isolation of demo reset from working data were verified.
- Headless Edge passed the browser smoke test from the checkout. It opened a purchase and sales order, received 10, allocated 75, shipped 20, retried after an intentionally lost shipment response, verified one shipment, returned 5, and displayed balanced reconciliation. Run `py -3 -m tests.browser_smoke`. The interactive browser connection was unavailable.
- Actual Windows launcher checks exercised both data modes. A demo process restart preserved an adjustment and its audit movement. A second launch on the occupied port failed visibly while the original demo remained available. The fictional verification adjustment was removed by restoring the opening fixture through the documented reset.

## Omni and limits

`omni.candidate.json` provides the working-mode launch command, unique application ID, and port, checkout, and identity verification. The installed Workstation had no benchmark project registration. Discovery requires an owner-side shared registration and checkout mapping. [Minimal adoption steps](RUN.md#omni).

The application assumes a trusted local Windows account and a single warehouse database. Multi-user authentication, site or lot tracking, damaged-return disposition, and large-scale load and accessibility testing remain outside this delivery.

## Run accounting

| Measure | Observation |
| --- | --- |
| Assigned model | GPT Sol, as designated by the owner |
| Serving model snapshot and reasoning effort | Unknown |
| Wall time from designation through report preparation | 30 min 38 s. Publication verification is reported with the final commit. |
| Billed cost and API-equivalent cost | Unknown |
| Input, cache-write, cache-read, and output tokens | Unknown |
| Windows dependencies | Python 3.12.10, SQLite 3.49.1, standard library only. Edge 159.0.4402.55 for optional browser verification. |
| Resource sample | Demo database 135,168 bytes. One service sample after a four-request verification sequence showed 25.51 MiB working set and 0.594 CPU seconds accumulated. |
| Intervention and rework | Owner assigned the model. The interactive browser connection was replaced with an isolated headless Edge run. No subagents or additional models. |

The exact verified publication SHA is supplied alongside this report in the final delivery.
