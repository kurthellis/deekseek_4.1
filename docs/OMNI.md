# Omni delivery — Warehouse-003 (DeepSeek Max)

## What is in the repository

- `omni.candidate.json` — candidate registration record (`omni.local-app/1`), at the repo root as `CANDIDATE-REGISTRATION.md` requires. App id `warehouse-003-deepseek-max`, project `deekseek-4.1`, title `Warehouse-003 — DeepSeek Max`, fixed port range `[9766, 9766]`, identity probe `GET /api/health` expecting `{"app":"warehouse-003-deepseek-max","root":"{checkout_posix}"}`, `open: "/"`, runtime `python >= 3.10`, no prepare/install steps (stdlib only), report `RESCUE_REPORT.md`.
- `omni.app.json` — full `omni.app/1` manifest for the same app (component `warehouse`, server kind, port 9766, terminate stop with grace 5 s, owner data declaration `warehouse-data` → `{checkout}/data`, `app_migrates_on_start`, schema v2).
- Identity response (`GET /api/health`) contains `app`, `id`, `title` ("Warehouse-003 — DeepSeek Max"), `model` ("DeepSeek V4.1 Flash"), `version`, `port`, `root` (forward slashes), `pid`, `database`, `schema_version`, `fixture_version`.
- Repository branch for this delivery: `experiment/warehouse-003-deepseek-max`.

## Why registration was not applied automatically

The locally installed Omni Foundation (its Desktop installation folder, plus profile directories under `%APPDATA%` such as `%APPDATA%\Omni-workstation-iv` and `%APPDATA%\Omni-candidate-registry`) discovers candidates through registered Git projects: on **Refresh** it scans worktrees and published remote refs of each project in `profile\apps\<id>.json`. The installed profiles contain `cavern`, `customs-quest`, `econoland`, `emergo`, `nba-lab`, `onsei`, `pixelland`, `textland` — there is **no registration for `https://github.com/kurthellis/deekseek_4.1`**, and adding a path such as `Documents\Warehouse-003` as a discovery root is not a supported/available operation. Registering would require editing the shared Omni profile (`profile\apps`) or proposing a shared registry change, which this assignment forbids during concurrent work. No Omni source, profile, security setting, existing registration or shortcut was modified; no second Omni installation was created.

## Exact minimal owner steps to register (ready-to-register manifest)

1. Copy `omni.candidate.json` and `omni.app.json` are already committed at the root of `experiment/warehouse-003-deepseek-max`; push is done. Nothing needs to be generated.
2. In the **owner's active Omni profile**, add one new file (no existing file needs editing), e.g. `%APPDATA%\Omni-workstation-iv\profile\apps\deekseek-4.1.json`:

```json
{
  "schema": "omni.app-registration/1",
  "id": "deekseek-4.1",
  "repo": "https://github.com/kurthellis/deekseek_4.1",
  "channels": { "ignore": ["docs/*"] },
  "idle_shutdown": { "enabled": false }
}
```

   `id` matches the `project` field in `omni.candidate.json`; Omni finds `omni.app.json` at the repository root once it has a checkout (no `overlay` needed). If the owner prefers the candidate-only workflow and has not adopted `omni.app.json`, the `overlay` from `omni.candidate.json`/`docs/` can be used instead; trust confirmation of the manifest fingerprint is the owner's decision, as for every Omni app.
3. In Omni, press **Refresh** (Library). The registered repo is fetched; branch `experiment/warehouse-003-deepseek-max` carries `omni.candidate.json`, so the candidate appears under Applications/Studios. If it shows **Published remotely / Checkout unavailable**, adopt or open that exact branch through Omni's normal worktree flow (it creates the checkout; `Documents\Warehouse-003\deepseek-max` need not be a discovery root).
4. Press **Open**. Omni runs `python -m app --host 127.0.0.1 --port {port} --data-dir {data:warehouse-data} --no-browser` (from the checkout, port reserved from 9766–9766, `PYTHONUNBUFFERED=1`), probes `GET /api/health`, verifies `app == "warehouse-003-deepseek-max"` and `root == "{checkout_posix}"`, then opens `/`. `python` must be on PATH (verified: CPython 3.12.10 on this machine); if Omni's runtime check cannot see `python`, the owner can point `runtime.tool` at the same interpreter or launch with the one-click `.cmd` launcher instead.
5. The app stores its SQLite database, backups and logs under `<checkout>/data` (`warehouse.db`, `backups/`, `logs/`), matching the `warehouse-data` declaration in `omni.app.json` and the independent launcher. Existing v1 databases are migrated forward to schema v2 on start (immutability triggers added; no data rewrite).

## Independent operation (verified)

The application does **not** depend on Omni registration. From the checkout root run either:

- one-click: `Launch Warehouse-003 (DeepSeek Max).cmd` (starts the server on `127.0.0.1:9766`, logs to `data\logs\server.log`, opens the browser when `/api/health` confirms identity `warehouse-003-deepseek-max`), or
- `python -m app --port 9766` (optionally `--data-dir DIR` or `--db PATH`).

A port conflict is reported with the conflicting address and the process is left untouched (exit code 2). Omni registration itself requires the owner registration step above and is **not claimed as verified in Omni**.
