# Warehouse-001 — Sonnet: run it

Requires Windows with Python 3.10 or newer. Nothing to install, no account, no network service.

## Start

Double-click **`Start Warehouse-001 Sonnet.cmd`**. It opens <http://127.0.0.1:9763>.
Close that console window (or press Ctrl+C in it) to stop. Starting it twice just opens the running copy.

From a terminal:

```
python app.py serve --open            # port 9763, data in .\data
python app.py serve --port 9799       # another port if 9763 is taken by something else
python app.py reconcile               # read-only check of the demo database
python app.py reconcile --workspace live
python -m unittest                    # all tests
python tools/ui_smoke.py              # real-UI scenario in headless Chrome or Edge
python tools/perf.py                  # timing on synthetic data (takes several minutes)
```

## Demo and live data

The **Workspace** selector (top right) switches between two separate database files.

| Workspace | File | Contents | Can it be reset? |
|---|---|---|---|
| Demo (default, amber badge) | `data/demo.db` | the README fixture plus a few other SKUs | yes: Setup → *Reset demo data*, type `RESET DEMO` |
| Live (green badge) | `data/live.db` | empty until you enter your own | no reset exists |

A reset keeps one copy of the previous demo database as `data/demo-before-reset.db`.

To start real use: choose **Live**, add bins, products, suppliers and customers under **Setup**,
then record each starting quantity with **Stock → Opening balance**.

**Backup:** stop the app and copy the `data` folder.

## A first pass through the demo

1. **Sales orders → New**: 75 × W-100, *Confirm*, *Allocate all available*. Repeat with 40: 15 are backordered.
2. **Purchasing → New**: 30 × W-100, *Issue*, *Receive goods* 10 into B-01.
3. Open the second order: *Allocate quantities* (10 suggested).
4. Open the first order: *Ship* 20, then *Cancel demand*, then *Record return* 5.
5. **Stock** → *Move between bins* 10 units. **Reconciliation** should show every check OK.

## Register in Omni (owner action; not done by the build)

This repository is not a registered Omni project, so nothing in Omni was changed. `omni.candidate.json`
is ready. From an Omni installation, with `<checkout>` the folder holding this file:

```
omni apps register https://github.com/kurthellis/deekseek_4.1.git --id warehouse-001 --local "<checkout>"
```

Confirm the proposal in Omni's dialog, then press **Refresh** in the Library; the application appears as
*Warehouse-001 — Sonnet*. The project id `warehouse-001` must match the manifest's `"project"`. If you
register the repository under another id, change that one field to match. The command line was read from
Omni's CLI source and has not been executed, and Omni's handling of this manifest is untested.
