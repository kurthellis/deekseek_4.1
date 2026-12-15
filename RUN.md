# Run Warehouse-001 — GPT Sol

Install standard Windows Python 3.11 or newer with SQLite 3.38 or newer. Python 3.12.10 was used for verification. The application uses the standard library exclusively, so no dependency install or lockfile is required. Use the checkout on a local drive.

- Double-click **Launch Warehouse.cmd** for a blank working warehouse.
- Double-click **Launch Warehouse Demo.cmd** for the fictional benchmark fixture. Stop the running copy with Ctrl+C in its console before switching modes. Both use port 9762.
- The command-line equivalents are `py -3 -m warehouse --open` and `py -3 -m warehouse --demo --open`. Omit `--open` to start the service alone, and visit `http://127.0.0.1:9762/`.
- To reset the training fixture, stop the service and run `py -3 -m warehouse --demo --reset-demo RESET-DEMO`. The typed confirmation discards changes in the training database. The working database is separate.
- Test with `py -3 -m unittest discover -s tests -v`. Tests create temporary databases and use ephemeral loopback ports.
- To run the optional browser smoke test on Windows with Edge installed, use `py -3 -m tests.browser_smoke`. It runs the interface with fictional data and a temporary browser profile.

Both databases live in `.warehouse-data` inside the checkout. For a backup, stop the application cleanly, then copy the full data directory, including SQLite sidecars if present. Keep it out of Git.

## First session

1. In **Master data**, create products, bins, suppliers, and customers. The demo has these already.
2. In **Orders → New order**, choose a type and partner, add lines, save the draft, then **Open order**.
3. On an open purchase order, **Post receipt** to specified bins. Use **Add bin** to split one line in a receipt. Blank quantities are omitted.
4. On an open sales order, **Allocate stock**, review the bin pick list, then **Post shipment** for the units actually picked. Revisit allocation as stock arrives. To stop fulfillment, **Cancel remainder**. A return selects a posted shipment movement and a destination bin.
5. Use **Inventory** for bin transfers, reasoned adjustments, and a per-bin CSV export. **Movement ledger** links transactions to source orders, and **Reconciliation** compares balances to posted records.

## Omni

`omni.candidate.json` is the branch-owned candidate manifest. It runs the working warehouse on 9762 and verifies the app ID, checkout root, and working mode through `GET /api/identity`.

For an Omni instance that already recognizes the repository as project `warehouse-001` and knows this checkout, choose **Refresh**, then open **Warehouse-001 — GPT Sol** under the project's Applications. If the project is absent, the owner can add the following minimal registration using that instance's existing configuration locations. No new installation is needed.

1. Add `profile\apps\warehouse-001.json` under the instance's profile root with `{"schema":"omni.app-registration/1","id":"warehouse-001","repo":"https://github.com/kurthellis/deekseek_4.1"}`, or use the matching project registration if present.
2. In the instance's `machine\machine.json`, set `repositories.warehouse-001` to the absolute path of the GPT Sol checkout under the Windows Documents folder. If Omni already discovers the checkout, skip this step.
3. Choose **Refresh**, review the candidate's launch details, and open it. Omni needs its Python tool to resolve a compatible interpreter.

If the benchmark repository is registered under a different project ID, match the manifest's `project` to that registration as part of owner adoption.

For regular Windows installations, the profile root is `%APPDATA%\Omni` for stable or `%APPDATA%\Omni-<instance>` for a named installation. Use the corresponding folder under `%LOCALAPPDATA%` for the machine file. The Workstation inspected for this run uses `Omni-candidate-runtime`. A portable studio places both under its configured studio root.
