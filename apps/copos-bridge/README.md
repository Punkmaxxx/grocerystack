# CoPOS Bridge

**Architecture note:** CoPOS has no working inventory; it tracks sales and spoilage movement, while Barcode Inventory provides real-world counts and Spoilage Tracker owns shelf/back lot detail. Count files/snapshots are reference checks or receive an `INYYYYMM.TXT` export from Barcode Inventory; item-import **Qty (QOH)** is reference-only and unchecked by default. Analytics (`analytics-v1`) is strictly read-only — it summarizes an inventory snapshot, staged daily movement rows and spoilage lots with no writes to inventory, spoilage, CoPOS, price batches, workflow or ledger data.


A reciprocity toolkit between the product data you collect in
[barcode-inventory](https://github.com/YOUR-ORG/barcode-inventory) /
[spoilage-tracker](https://github.com/YOUR-ORG/spoilage-tracker) and the
CoPOS point-of-sale system used at the store. Spoilage Tracker delivery lots
also feed each item's `Default # Expiration Days` on export (per-UPC
`expiration_date - recorded_at`, mapping default as fallback); informational
CoPOS spoilage markers are excluded.

**New compatibility surface (2026-12-31):** the clean-room simulator now
produces **3.21 Daily Sales (Movement) By Item** exports (`DAILYMOVEMENT.TXT`)
in this bridge's 43-column movement-report layout, on desktop and web, so the
daily movement deduction path can be exercised from the simulator; the
simulator's **10.10 App ↔ CoPOS Catalog Audit** report highlights app-only
items, CoPOS-only movers and cost/SRP/description mismatches using the same
exact + PLU-alias matching as this bridge.

Two directions, one app:

- **Export → CoPOS**: turn your local per-aisle SQLite product databases into
  CoPOS import files — `ITMCAT.TXT` (item categories), `ITEMS###.TXT`
  (74-column item template), `IPTMP###.TXT` (price change file).
- **Import ← CoPOS**: read the "dirty" CoPOS data you can get out of the POS
  (generic item exports, category/pricing/sale-file/movement/count files and
  the `txMMDDYY.txt` transaction log), normalise it (UPC variants, PLUs,
  pack suffixes, spreadsheet money/dates/Y-N flags), match it against your
  local products, preview a change plan, and apply it to your SQLite databases
  with automatic backups.
- **Amend CoPOS DB**: permanently update the CoPOS database itself (local
  `copos-sim.db` or cloud `copos-tracker-db`) from CoPOS export files — items
  / XLSX snapshots, `IPTMP###.TXT` pricing, movement reports and sale files —
  so it remains the running source of truth for new pricing and product
  movement. Preview shows old → new values, blanks never wipe existing values,
  applying requires acknowledgement + confirmation, and an automatic backup
  snapshot is always saved before the first write (local BackupLedger / cloud
  `copos_amend_backups` tables with restore).

Built with the same stdlib-only, local-first desktop style as its sibling
apps — modern-minimal Graphite + Teal Qt theme: PySide6 (Qt 6) GUI by default
(`bridge_app.py` launcher,
`copos_bridge_qt/` package; legacy Tk UI via `--legacy-tk` / `GROCERY_UI=tk`)
and terminal CLI (`copos_bridge_cli.py`). Both share one translation core
(`translator.py`).

> CoPOS is proprietary POS software (copos.com). This project is an
> independent, clean-room implementation of the *published* CoPOS file layouts.
> It contains no CoPOS code/binaries and is not affiliated with CoPOS. See
> `HANDOFF.md` for the format references used.

**Contract & fixtures:** [`docs/ADAPTER_CONTRACT.md`](docs/ADAPTER_CONTRACT.md) · [`docs/templates/`](docs/templates/) · [`fixtures/`](fixtures/README.md) · `backups.py` (ledger/restore/prune; CLI + GUI Restore).

## Analytics Dashboard (2027-01-01 — latest)

Desktop mirror of the read-only **`analytics-v1`** dashboard model (the shared web CoPOS Bridge → Analytics tab uses the same fields, formulas, `jsnum` rounding, deterministic ordering, insight codes/text and health contract):

- **Inputs:** Barcode Inventory products/on-hand snapshot (shelf + back, category/vendor/aisle scope, canonical primary product per UPC), Spoilage Tracker active shelf/back lots, staged CoPOS daily movement rows covering current + previous periods, active CoPOS items/PLU aliases, and optional health signals (price sync drift + replenishment suggestions). CoPOS has no working inventory; Barcode Inventory owns real-world counts and Spoilage Tracker owns shelf/back lot detail.
- **Model (`analytics-v1`):** strict UTC period math (`days` 1–365 default 30; current `today-(D-1)..today`; previous period immediately before); current/previous KPIs `units_sold`, `revenue`, `cogs`, `gross_profit`, `margin_pct`, `items_sold`, `days_with_sales`, `avg_daily_units`, `avg_daily_revenue`, `qty_spoiled`, `shrink_rate_pct`; absolute `delta` + `delta_pct` (units/revenue/gross/shrink); inventory snapshot (`items_in_scope`, on-hand/shelf/back units, stock cost/SRP value, out-of-stock/negative counts, categories/vendors/aisles, expiring 7d/14d units, expired units, at-risk value); daily trend (D ascending date entries); `by_category`/`by_aisle`/`by_vendor` rollups including inventory-only products; `top_sellers`; `spoilage` top items + expiring/expired lots (cap 100); deterministic `insights` (no sales, negative stock, expired/expiring stock, out-of-stock, shrink rate, sales drop/growth, price drift, replenishment) and `summary.health` (price sync + replenishment only).
- **Read-only guarantee:** Analytics never writes inventory, spoilage, CoPOS, price batches, workflow or ledger data; **no new schema/migration**. Exports are JSON (`analytics.json`), daily trend CSV (`date,units_sold,revenue,cogs,gross_profit,qty_spoiled,items_sold`) and top sellers CSV, both CRLF with CSV formula-injection guards.
- **CLI:** `python3 copos_bridge_cli.py analytics [--days 30 --category X --vendor Y --db-scope DB --copos-db X --spoilage-db Y --store Z --today YYYY-MM-DD --limit 200 --rows 30 --out FILE --csv FILE --csv-top FILE]` (+ inherited `--json`, `--barcode-dir`, `--mapping`); prints the readable `ANALYTICS DASHBOARD` summary or exports JSON/CSV.
- **Desktop Qt + Tk Analytics tabs:** after Replenish and before Registry; CoPOS/Spoilage/Store DB paths, Days/Category/Vendor/Aisles inputs, Refresh analytics, compare table (current vs previous + Δ/Δ %), category/aisle/vendor breakdowns, top sellers table, spoilage/expiring tables, insights and read-only hint; JSON, daily CSV and top sellers CSV export (local preview/export only; shared multi-user UI lives in the web Analytics tab).
- **Tests:** copos-bridge **95/95** + integration **1/1** (new `test_analytics_model_cli_exports_and_filters`, `test_analytics_tk_tab`), bridge Qt **52/52** (new `AnalyticsTabTests`), web **203/203**; shell **`spoilage-tracker-shell-v96`**. Field-readiness pass (2027-01-02): synthetic 2-day movement simulation (sales/spoilage, new aisle inventory, new lots/dates, zero-padded PLU, unmatched quick-add, backups) passed 76 checks; field-fixture parity across analytics/replenishment/scenario/sell-by was 0 diffs; daily-movement reapply uses stable Default marker source (no extra backup); analytics matches PLU candidate keys; desktop sell-by normalizes raw spoilage rows; CLI `--store` works globally before `analytics`; live read-only browser smoke of all pages/bridge tabs showed no JS errors; standalone Android builds/tests passed. No production rows modified.

## Full repo code audit (2027-01-01 — latest)

- **Regression matrix all green (re-run after audit fixes unless noted):** web **200/200** (`node --test tests/*.test.mjs`), all first-party JS `node --check` clean, Worker index import OK; copos-bridge **93/93** + integration **1/1**, bridge Qt **51/51**; `barcode-inventory` Tk **185/185**, Qt **199/199**, suiteqt **55/55**; `spoilage-tracker` Tk **74/74**, Qt **59/59**, suiteqt **54/54**; `copos-sim` Tk **47/47**, Qt **40/40**, suiteqt **54/54**; `pyside6-conversion` staging `run_tests.sh` exit 0 (389 tests per README); Python `compileall` OK for all upstream app repos; `grocerystack` audit OK + sync UP TO DATE; `groceryslim` web **120/120**, audit OK + sync UP TO DATE.
- **Audit fixes:** Python desktop models now use JavaScript-compatible half-up rounding via `jsnum.py` (`scenario_lab.py`, `replenishment.py`, `sell_by.py`, `price_sync.py`, `count_reconcile.py`, `daily_close.py`) — closes web/desktop parity drift on `.5` cases; scenario/replenishment spoilage-lot input now accepts both raw `quantity - thrown_away` rows and normalized `remaining` rows; replenishment recent daily movement keys are canonicalized; parity regression assertions added for odd rates and lot remaining; public docs/example configs scrubbed of leaked Worker deployment IDs and personal email.
- **Live safety verification (read-only):** `/api/health` 200, shell **`spoilage-tracker-shell-v93`**, live bridge Replenish/Scenario Lab markers + app.js syntax OK; new endpoints unauth 401 (`/api/replenishment`, `/api/scenario-lab`, `/api/scenario-lab/runs`, `/api/ops-ledger`, `/api/data-quality/inbox`, `/api/mapping-registry`); production D1 `spoilage-tracker-db` has all expected tables/columns for migrations 0025–0028 (registry, inbox dismissals/task source columns, `ops_ledger`, `scenario_lab_runs`), `copos-tracker-db` has `copos_amend_backups`/`copos_amend_backup_rows`; no production rows modified by the audit. Second independent audit pass: hardened ops-ledger sync/record and DQ dismiss/restore permissions (manager/admin/token only), added aisle-restricted filtering on shared catalog + replenishment/scenario/ops/DQ reads and request-scope 403s, fixed mapping-registry delete validation and made replace-import non-destructive, added CSV formula-injection guards, scenario facet null guard + ownership-aware delete button, LIKE-wildcard escaping, DQ sync race handling; aligned desktop/web PLU-suffix matching, inactive-item exclusion, null-quantity lot handling, zero-price fallback, margin rounding formula, strict UTC dates and count-export half-up rounding; regression assertions added. Remaining low-risk notes: migration 0026 is not rerunnable (SQLite ALTER ADD COLUMN), ledger FNV/hash watermark edge cases, and staging remains the older base reference.
- **Honest notes:** `pyside6-conversion` staging stays the base reference snapshot (its CoPOS bridge UI does not include the later upstream tabs; upstream `copos-bridge` is source of truth); `spoilage-tracker-data` is intentionally private and tracks the runtime snapshot for scheduled email/lookup workflows.

## Replenishment & Par Suggestions (2026-12-31)

Read-only order/par planning that feeds from both systems:

- **Inputs:** Barcode Inventory on-hand (shelf+back), Spoilage Tracker active lots/expiries, CoPOS sales velocity (staged recent daily movement 30d, then CoPOS item 30d/3mo/6mo sales) and prices via the bridge/simulator, shared PLU aliases, optional category/vendor/aisle scope.
- **Par model (`par-v1`):** reorder point = ceil(daily rate × (lead+safety days)); par target = ceil(daily rate × max(par days, lead+safety+1)); FEFO expiring-lot risk reduces usable stock; projected stock at delivery = max(0, usable − rate×lead); suggested order is the positive gap to par. Without sales velocity, explicit **inventory-only fallback** uses configurable par/floor units with low confidence. Negative stock is flagged **count-first** (do not order until counted). Every row shows status, priority, par target, ROP, projected delivery stock, order quantity, est cost, source/confidence, action and reasons; vendor rollup shows what to order by vendor.
- **Read-only guarantee:** never changes stock, orders, prices, CoPOS data or batches; no new schema/migration.
- **Web Replenish tab** (after Scenario Lab): levers + fallback settings, category/vendor/aisle/status filters, order-by-vendor table, item table, JSON/CSV export; API `GET /api/replenishment` (auth required).
- **Desktop Qt/Tk Replenish tab + CLI `replenish`:** local preview, filters, vendor/item tables, JSON/CSV export; same par-v1 math as web.
- **Honest limits:** linear velocity × days heuristic, not a forecast or auto-ordering; review before ordering; CoPOS has no working inventory.

## Scenario Lab (2026-12-31)

A safe what-if workspace for planning without touching live operations:

- **Model (linear-v1):** horizon 1–365 days; demand, SRP, cost and shrink/waste percentage levers; optional category/aisle scope. Units = daily CoPOS sales rate × horizon × (1+demand%); Revenue = units × SRP × (1+price%); COGS = units × cost × (1+cost%); spoilage at risk from expiring lots uses FEFO capacity × (1+shrink%); stockout/reorder compare projected need to Barcode Inventory on-hand stock. Disclaimers/assumptions are shown with every projection.
- **Read-only guarantee:** preview/save/export never changes inventory quantities, Spoilage lots, CoPOS items/prices, movement reports or price batches.
- **Web Scenario Lab tab** (after Ops Ledger): levers + category/aisle scope, ▶ Preview, ★ Save scenario (shared via migration `0028_scenario_lab_runs`, logged to activity/ops ledger), baseline vs scenario comparison table, highlights (profit up/down, spoilage risk, stockout, reorder), item projections, saved scenarios list with Load/Delete, JSON/CSV export. APIs `GET /api/scenario-lab`, `POST /api/scenario-lab/preview`, `POST /api/scenario-lab/save`, `GET|DELETE /api/scenario-lab/runs`.
- **Desktop Qt/Tk Scenario Lab tab + CLI `scenario`:** local preview, filters, summary/compare/highlights/item table, JSON/CSV export; no cloud save from desktop (shared saves live in web). CLI supports `--horizon-days/--days --demand-pct --price-pct --cost-pct --shrink-pct --category --db-scope --today --out --csv --json`.
- **Honest limits:** linear what-if model with explicit assumptions, not a statistical forecast; spoilage risk is an FEFO lot-capacity approximation; no automatic ordering or price changes are made.

## Unified Operations Ledger (2026-12-31)

A single chronological, idempotent audit trail spans the suite:

- **Cloud ledger (web):** D1 `ops_ledger` (migration `0027`) receives every new `activity_log` event in real time plus backfilled structured events: price batches/lines, CoPOS daily movement reports/applied lines, CoPOS amendment backups, mapping-registry provenance, workflow tasks/notes and category-change requests. Filter by date, category, source, aisle, outcome, actor, code/detail; summary totals + pagination; CSV/JSON export; web bridge **Ops Ledger** tab auto-syncs on first open and exposes `GET /api/ops-ledger`, `POST /api/ops-ledger/sync`, `POST /api/ops-ledger/record`.
- **Desktop preview:** Qt/Tk **Ops Ledger** tab and CLI `copos_bridge_cli.py ops-ledger` map the bridge staging `audit_log` (import/export apply, daily movement, counts, price sync, amend) into the same ledger event shape with category/search filters and JSON/CSV export. Desktop/API clients can record explicit cross-system events through `/api/ops-ledger/record` (idempotent event keys; duplicates skipped).
- **Event shape:** event_key, occurred_at/store_day, source_system/app, category (inventory, spoilage, bridge, copos, movement, counts, pricing, workflow, inbox, registry, email, admin, sync, other), action, outcome, actor/role, db_slug, entity_type/key, reference, detail, qty_delta/amount_delta, before/after JSON, correlation/source refs, metadata.
- **Invariant:** CoPOS has no working inventory — the ledger records sales/movement/catalog operations while Barcode Inventory owns real-world counts.

## Data-Quality Work Inbox (2026-12-31)

A single **Work Inbox** surface gathers cross-system data-quality issues without duplicating workflow logic:

- **Sources:** 10.10 App ↔ CoPOS catalog audit (missing items, CoPOS-only movers, SRP/cost/description drift), Barcode Inventory data quality (negative stock, incomplete metadata, duplicate UPCs), Spoilage Tracker parity/orphan/expired lots, Sell-By Risk high items, expired CoPOS sale windows, and mapping-registry gaps (unmapped aisle locations/categories).
- **Idempotent keys:** each finding has a stable key (`dq:v1:<kind>:<db_slug>:<code>`) so pushing to the shared workflow inbox updates the same task instead of creating duplicates; tasks already marked **done** are respected and never reopened automatically.
- **Web:** new **Work Inbox** tab in `/co-pos/bridge/` shows summaries, severity/kind filters, hide-tasked toggle, refresh, select/all push to shared workflow tasks (optional assignee username), dismiss/restore findings; API `/api/data-quality/inbox` (GET), `/api/data-quality/inbox/sync` (POST), `/api/data-quality/inbox/dismiss` (POST/DELETE). Pushed tasks carry `source_system='data-quality'`, source refs, finding kind and last-seen timestamps and appear in the existing Work Inbox/Tasks UI with notes/@mentions.
- **Desktop:** Qt/Tk **Work Inbox** tab previews local findings with severity/kind filters (Qt) and **Export JSON/CSV**; CLI `python3 copos_bridge_cli.py data-quality` prints the same text/JSON/CSV for offline review or handoff.
- **Migration:** workflow task linkage uses `source_system`, `source_ref`, `source_key`, `finding_kind`, `last_seen_at` and `data_quality_dismissals` (D1 migration `0026_data_quality_inbox.sql` applied in production; local `copos-mapping.json` registry feeds registry-gap findings).

## Shared Mapping Registry (2026-12-31)

The suite now keeps one shared mapping registry instead of fragile browser-local mappings:

- **Category mapping** (local category → CoPOS code/description/department/flags/margin) edited in Export and persisted centrally on web (`/api/mapping-registry`) or in `copos-mapping.json` on desktop.
- **Aisle/location map** (`db_slug → CoPOS department/location/note/active`) — written into CoPOS item `Location` on export.
- **PLU alias registry** (`canonical_key ↔ alias_code`, kinds `plu/alt_code/upc/gtin/vendor`, active flag) — augments automatic GTIN/PLU matching in Sell-By Risk, Price Sync, Count Reconciliation and bulk import/count compare.
- **Field provenance** (`entity_type/entity_key/field_name/value/source_system/source_ref/confidence/updated_at/updated_by`) — automatic records from count/price applies and manual records from Registry tab/CLI.
- Web download/import JSON and desktop export/import JSON (and CLI `registry export/import`) use the same schema. Browser `localStorage` is only an offline fallback; a one-click migration imports legacy browser category overrides.
- Desktop Qt/Tk have a **Registry** tab; CLI has `python3 copos_bridge_cli.py registry show` (plus `export`, `import`, `category`, `location`, `alias`, `provenance`, `settings`).

## Count Reconciliation & Price Sync (2026-12-31)

- **Count Reconciliation:** pull the CoPOS simulator's `counts` table or an `INYYYYMM.TXT` count file, compare against Barcode Inventory (checked DB scope) and Spoilage Tracker lots, and review variances with shelf/back/Spoilage parity status. Every variance row requires a reason (spoilage/waste, unrecorded sales, receiving, theft/shrink, count error, other) before **Apply**. Apply updates inventory quantity preserving the backstock split, aligns tracked Spoilage lots date-preserving so both systems stay in parity, saves a BackupLedger snapshot of all touched databases, and logs the reasons. **Export INYYYYMM.TXT** builds the reverse count file from current local inventory. CLI: `count-reconcile`, `export-counts`.
- **Price Sync / Drift Audit:** compare inventory SRP/Cost with CoPOS items and sale windows (active/expired/upcoming) using the same UPC/PLU alias matching as the rest of the bridge. Review mismatches, missing prices, margins, local-only/CoPOS-only counts and suggested actions. **Pull CoPOS → inventory** updates local SRP and/or Cost for difference rows (backed up + logged); **Export IPTMP001.TXT** writes the 8.1 pricing file for local → CoPOS differences; the existing Import/Amend paths can apply that file to CoPOS. CLI: `price-sync [--apply] [--out DIR] [--fields srp,cost]`.
- Desktop Qt and legacy Tk both have **Counts** and **Price Sync** tabs; the web bridge has matching Counts and Price Sync tabs (CoPOS → inventory price differences create a draft in the existing staged price-batch workflow).

## Daily Close & Sell-By Risk (2026-12-31)

- **Daily Close** pulls the selected day's net sales straight from the clean-room CoPOS simulator database (or an Option 3.21 file) into the existing idempotent daily-movement path: Qty Sold is subtracted shelf-first then backstock from matched inventory rows (negatives stay visible), Qty Spoiled is recorded as Spoilage Tracker thrown-away markers, tracked lots are reconciled, unmatched numeric items go to Default for manual sorting, and a BackupLedger snapshot is saved before writes. A **Qty Spoiled reconciliation** compares CoPOS Qty Spoiled with manual Spoilage Tracker throw-aways for the period and highlights differences. Desktop Qt/Tk tabs (`Daily Close`, `Sell-By Risk`) and CLI `daily-close` / `sell-by` match the web bridge panels.
- **Sell-By Risk** combines CoPOS sales velocity (recent daily movement + 6-month sales), Barcode Inventory on-hand/shelf/back by aisle, and Spoilage Tracker lot remaining/expiry dates. It flags expired stock (`critical`), stock unlikely to sell before expiry (`high`), expiring soon / no-sales overstock / slow overstock (`medium`) and out-of-stock reorder items; output includes at-risk units, days left, days of supply, daily rate basis, stock value and suggested action. Read-only — no stock is changed.
- CLI examples: `python3 copos_bridge_cli.py daily-close --from 2026-12-19 --to 2026-12-19` (add `--apply` to write, `--source file FILE...` for a 3.21 report), `python3 copos_bridge_cli.py sell-by --days 14`.

## PySide6 desktop UI (default)

`bridge_app.py` launches the PySide6 (Qt 6 Widgets) port in `copos_bridge_qt/`
by default. Data/logic modules (`translator.py`, `normalize.py`,
`copos_formats.py`, `store.py`, `backups.py`, `copos_xlsx.py`, optional
`copos_amend.py`) are reused unchanged; `copos_bridge_qt/` only replaces the UI
layer and shares the vendored `suiteqt/` framework with the other Grocery
Suite desktop apps.

- **Full desktop parity**: Export → CoPOS (scope, mapping editor/overrides,
  preview, ITMCAT/ITEMS###/IPTMP###/manifest/ZIP, add-to-import), Import ←
  CoPOS (files/kind detection/XLSX, field presets, preview/apply with backups,
  counts compare/apply, new-item safety default off + confirmation), Amend
  CoPOS DB tab (preview/ack/apply/backups restore/delete/prune; self-disables
  if `copos_amend` is absent), double-click mapping dialog, activity log.
- **One-release Tk escape hatch**: `python3 bridge_app.py --legacy-tk …` or
  `GROCERY_UI=tk python3 bridge_app.py …` runs the legacy Tk UI; existing
  flags/defaults stay (`--barcode-dir`, `--mapping`, `--store`; defaults
  sibling `barcode-inventory/databases` / `copos-sim.db` fallback,
  `copos-mapping.json`, `copos-bridge.db`, sibling `copos-sim/copos-sim.db`
  for Amend). The Qt CLI also accepts `--mapping-path`, `--store-path`,
  `--copos-db` and an optional `--data-dir` that redirects defaults under it.
  If PySide6 cannot be imported the launcher warns and falls back to Tk.
- **Layout**: `copos_bridge_qt/` (`app.py`, `export_tab.py`, `import_tab.py`,
  `amend_tab.py`, `qt_dialogs.py`, `qt_logic.py`, `qt_models.py`,
  `qt_widgets.py`, `tests/`), shared `suiteqt/` + `suiteqt/tests/` (framework,
  workflow UI, cross-app integration; CoPOS scenarios skip when sibling repos
  are absent). `qt_logic.py` demo-copy helpers remain available for tests and
  optional `data/` demos; `main()` no longer auto-generates demo files.
- **Workflow polish (Qt-native)**: QSettings window state + last tab;
  drag-and-drop CoPOS export files onto the Import tab (or anywhere on the
  window, switching to Import) with auto-preview; unsaved-change guard on
  Mapping edits; Help→Keyboard shortcuts (`Ctrl+Tab`/`Ctrl+Shift+Tab`/`F5`
  tab refresh) and Help→Health & diagnostics local report. Help → Settings…
  (or `Ctrl+,`) opens the shared `suiteqt.preferences.SettingsDialog` (theme
  light/dark/system, table font size, confirm-before-delete gate via
  `ask_yes_no`, defaults stored in QSettings `settings/*`).
- **Table UX + parity fixes**: per-cell Status pills across Export/Import/
  Amend tabs, Ctrl+C + context menu copy (Copy UPC / row TSV / selection
  TSV), non-blocking toasts, uniform Interactive headings, and Import tab
  **Reload** now reloads the path typed into the Import tab (syncing both
  tabs instead of resetting to the stale Export path). All bridge tables sort
  on header click (ascending/descending indicator, numeric-aware values,
  selected row retained); the Amend status line is updated atomically with
  the final applied message instead of flashing "Preview reset".
- **System-following typography**: shared `suiteqt/theme.py` reads GNOME
  font/scaling settings (`gsettings`) and scales typography to match system
  text; overrides `SUITEQT_UI_FONT`, `SUITEQT_MONO_FONT`, `SUITEQT_FONT_PT`,
  `SUITEQT_FONT_SCALE`.
- **Tests**: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s
  copos_bridge_qt/tests` (**42/42**) and `… -s suiteqt/tests` (**54/54**).
  Needs PySide6. `test_copos_bridge.py` (**66/66**) + integration (**1**) stays
  green with `xvfb-run -a python3 -m unittest test_copos_bridge
  test_integration_copos_sim -q`.
- **Packaging**: Linux `.deb` adds the PySide6 runtime (`python3-pyside6.*`
  packages or vendored `PySide6-Essentials` + xcb/EGL system libraries);
  Windows builds use PyInstaller onedir + per-user Inno Setup on a Windows CI
  runner (no cross-compile).

## Unknown-product dialog + granular per-user permissions (2026-12-30 — latest)

- **Unknown-product scan dialog (web + local):** scanning any UPC absent from the reference databases now opens a dialog with **"This product isn't in the database, please add this item with the Barcode Inventory App. Make sure you're in the right aisle/database when adding new items."** and two buttons: **Open Barcode Inventory** and **Cancel**. Web goes to `/inventory/?add=<UPC>` (inventory deep-link opens Add product prefilled); local Qt/Tk use new `inventory_link.py` to launch sibling `barcode-inventory/scanner_app.py --add-upc <UPC>`. The open button is disabled with a note when the account lacks `canCreateProducts`; Cancel closes and returns to scan. Applies to every scan mode; 404 only.
- **Granular permissions system:** migration `0024_user_permissions.sql` (`users.permissions` JSON overrides) applied to production D1 after backing up users rows to scratch `users-pre-0024.json`. 27-permission catalog with Admin/Manager/Staff/Read-only presets; workflow Users dialog (web form + Qt/Tk UserEditor) has grouped per-user toggles, role-change resets, and a guard keeping at least one active user with `Manage users & permissions`. Server enforces `canCreateProducts`, `canRemoveStock`, `canResetStock`, metadata overrides, price batches/category changes; spoilage desktop guards throw-away with `canRemoveStock`, inventory check/audit with `canResetStock`, write checks via shared presets.
- **Tests/deploy:** spoilage Tk **74/74**, spoilage Qt **59/59**, web **167/167** (new `permissions.test.mjs` + dialog/deep-link UI parity tests; slim **119/119**), barcode Tk **180/180**, barcode Qt **198/198**, suiteqt **55/55**, copos-bridge **72/72** + Qt **42/42**, copos-sim **44/44** + Qt **39/39**. Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v81`**, `/api/health` 200, live `/sw.js` v80, live `/spoilage/` includes `unknownProductModal`/`unknownOpenInventoryBtn`/**Open Barcode Inventory**. No production data rows written by these changes (migration only).
## Shared workflow user permissions sync (2026-12-30)

- Synced canonical `suiteqt/workflow_ui.py` from `pyside6-conversion` so the desktop workflow Users dialog shows the grouped per-user permission toggles/reset behavior. Bridge logic unchanged; tests **72/72** (9 skipped), Qt **42/42**.
## Alphabetical database scope/source order (2026-12-29)

- `translator.load_local_catalog` now orders `database_files`/`databases` alphabetically by display label (case-insensitive) instead of reading legacy `order.json`, so CoPOS Bridge database scope checkboxes, target pickers and local catalog listings are A–Z. The web bridge catalog query in `copos_bridge.js` uses `ORDER BY d.label COLLATE NOCASE` for the same A–Z dropdown list.
- Tests: **72/72** (9 skipped; new `test_catalog_databases_sorted_alphabetically_regardless_of_saved_order`).
## Alphabetical database dropdowns (2026-12-29)

- **Spoilage & shared catalogs:** desktop Tk (`spoilage_app.py::_refresh_source_choices`) and Qt (`spoilage_qt/app.py` source filter + move-to-aisle chooser) sort `catalog.labels` case-insensitively for dropdowns while `ReferenceCatalog` keeps its load order for lookup/CLI parity. Web `/spoilage/` `/api/spoilage/meta`/`/api/meta` labels now `ORDER BY source COLLATE NOCASE`; shared `/inventory/`/CoPOS DB lists sort `label COLLATE NOCASE` (inventory, data-quality, bridge catalog, app-source/sim, users/workflow/sync).
- **Tests/deploy:** spoilage Tk **72/72**, spoilage Qt **59/59** (workflow test now feeds reversed `order.json` and expects alphabetical `Dairy, Produce`), web **163/163** (slim **115/115**), copos-bridge **72/72**, copos-sim **44/44**. Worker **`redacted-id`**, shell unchanged **`spoilage-tracker-shell-v79`** (no public asset change), `/api/health` 200. No D1 migration.
## Default auto-add check covers every aisle + PLU aliases (2026-12-29)

- **No Default duplicates for existing aisle products:** `movement_defaults.catalog_existing_keys` now adds scale-style PLU cross-check aliases (`plu_crosscheck_plu_keys`) for existing zero-padded unmatched (`not_found` / empty-title) aisle products, and `build_new_items` checks candidate movement codes against both their canonical key and PLU aliases (symmetric in web `buildDefaultNewItems`). A movement UPC already present in any aisle database — including via PLU reference or when that database is outside the selected update scope — is never imported as a new Default product; only genuinely unmatched numeric codes are staged in `default` for manual sorting.
- **Tests/deploy:** copos-bridge **71/71** (9 skipped; new `test_daily_movement_default_new_skips_plu_match_in_out_of_scope_database`), web **163/163** (new `daily movement does not add a PLU match already in an out-of-scope aisle to Default`; slim **115/115**). Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v79`**, `/api/health` 200. No D1 migration; no production rows written.

## Negative stock across every database — movement matching prefers the real aisle (2026-12-29)

- **Root cause fixed:** daily movement matching (`_pick_local`) could select a stale **Default** duplicate instead of the sorted aisle row when a UPC existed in both databases (Default sorts earlier and often had a title while the new aisle row was still `not_found`, or all scores tied). Those aisle databases never went negative because their movement rows were being applied to the Default copy. Matching now prefers a non-Default database after stock (`qty > 0`) and before title/qty ties, so movement updates the proper aisle product; positive stock in Default still wins if Default is the stocked row. Sales/spoilage then subtract shelf stock first and backstock after, and inventory can go negative (`quantity_on_hand` and `shelf_stock` negative with `back_stock = 0`, preserving `shelf + back = quantity_on_hand`) in every database.
- **Default staging still works:** unmatched numeric UPCs still auto-add to the `default` database for manual sorting; the full-catalog key check keeps existing UPCs (including out-of-scope databases) from being duplicated into Default.
- **Tests/deploy:** copos-bridge **70/70** (9 skipped; new `test_daily_movement_prefers_proper_database_over_default_duplicate`: same UPC in `default.db` and `grocery.db` → grocery `−4/−4/back 0`, Default unchanged `0`); spoilage web **161/161** (new `daily movement prefers proper aisle database over a Default duplicate and goes negative there`; slim **114/114**, CoPOS tests excluded). Web Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v78`**, `/api/health` 200. No D1 migration; no production rows written by this fix.

## Daily movement takes sold units from shelf stock first (2026-12-29)

- **Shelf-first split with live spoilage placement:** daily movement already deducts Qty Sold and Qty Spoiled shelf-first then backstock (`_split_for_target`/`splitForTarget`; negative totals expose negative shelf stock). It now also reads the Spoilage Tracker's tracked stock-lot shelf/backstock totals per UPC (excluding informational `entry_mode='spoilage'` markers): when they add up to the inventory row's `quantity_on_hand` — e.g. after web-only **Back-stocker** moves, which update spoilage shelf/back counts without changing totals — preview and apply start from that current shelf/back split instead of a stale inventory split, then take sold/spoiled units out of shelf stock first and backstock afterwards. Inventory rows and Spoilage lots finish with the same shelf/back split. Falls back to the inventory row split when totals disagree or no tracked lots exist.
- **Tests/deploy:** copos-bridge **69/69** (9 skipped; new `test_daily_movement_shelf_first_then_backstock_with_spoilage_split`: inventory 0 shelf / 18 backstock + spoilage 6 shelf / 12 backstock, sold 9 → 0 shelf / 9 backstock in inventory and spoilage; fixture tracked lots aligned to inventory split); spoilage web **160/160** (slim **114/114**, CoPOS tests excluded; new API preview/apply test `daily movement uses current spoilage shelf split and subtracts sold shelf first then backstock`). Web Worker **`redacted-id`**, shell unchanged **`spoilage-tracker-shell-v77`**; `/api/health` 200. No D1 migration; no production rows written.

## Automatic Default database capture for new movement UPCs (2026-12-28)

When a CoPOS movement report is imported, every numeric UPC/PLU code that is absent from **all** local inventory databases is now added automatically to the catch-all **Default** database (`databases/default.db`; cloud `inventory_products` `db_slug='default'`) so un-scanned register items can be sorted into their proper aisle and category later. Preview reports the count **before** apply; creation is on by default with an opt-out checkbox; no existing database is modified by this safety net.

- **Shared helper:** new `movement_defaults.py` builds candidates from movement rows (description→title, brand, vendor/vendor_code→vendor, pack_size→size, current_unit_srp→srp, current_unit_cost→cost; `lookup_status='not_found'`, zero stock, category/GPC blank, manually_populated 0, no lookup queue), dedupes by canonical code, skips any code present in the full local catalog (including out-of-scope aisle DBs), resolves `<barcode folder>/default.db`, creates it with the current barcode-inventory schema if missing, and maps fields safely onto older manufacturer/lowest_price schemas.
- **Daily movement (Option 3.21) — desktop Qt/Tk + CLI + web:** preview returns `totals.default_new`, `default_new_items` and `entries[].default_new`; status/log/CLI/web summary call out “N new UPC(s) will be added to Default database” and the UI adds **Add new UPCs to Default** (default checked). Apply inserts the new rows into Default, includes `default.db` in the `import-daily-movement` BackupLedger snapshot (with `existed:false` if created; restore removes it), records this period’s Qty Sold/Qty Spoiled on the new Default rows in `daily_movement_applied` / `copos_daily_movement_applied` so re-importing the same report stays delta-idempotent, and returns `default_added`/`default_skipped`/`default_db`/`default_items`. Web `POST /api/copos/bridge/import/daily-movement(/preview)` accepts `add_new_default:false` (default true), ensures the Default database row exists in D1 when needed, and returns `default_added`/`default_items`/`default_new`; CLI adds `--no-default-new`.
- **Legacy 18-column movement import — desktop Qt/Tk:** generic Import tab plan carries `movement_default_count` / `movement_default_items`; status/log shows **N movement new → Default** and apply returns `default_added`/`default_items` (backed up via the existing `import-items` snapshot including `default.db`). **Movement UPCs → Default** checkbox defaults on; existing generic `Create new items` safety/target controls are unchanged.
- **Fields/limits:** only numeric codes (digits after stripping CoPOS’ leading apostrophe) are added; non-numeric legacy codes are ignored; existing codes are never duplicated across DBs; the automatic capture does not subtract this report’s sales from the newly-created zero-stock Default rows (manual sorting/stock entry comes next; same-period totals are remembered for idempotency).
- **Tests/deploy:** copos-bridge **66/66** + integration **1/1** = 67 (Qt **42/42**; new daily counts/opt-out, legacy Tk/Qt generic preview/apply, default.db schema/mapping assertions); web **147/147** (daily preview/apply default + opt-out assertions); spoilage Tk **72/72**, Qt **59/59**, suiteqt **54/54**, staging **386/386**, slim web **110/110**. Live Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v68`** (slim shell **`groceryslim-shell-v17`**); no D1 migration. Live read-only verification: `/api/health` 200, unauth daily preview 401, `/sw.js` v68, `/co-pos/bridge/` has `dailyAddDefault`, `/co-pos/bridge/app.js` has `defaultTxt`/`default_new`, `/co-pos/lib/daily.js` has `buildDefaultNewItems`; authenticated preview using the synthetic fixture against `default` scope returned `totals.default_new=4` and per-entry `default_new` flags (no production rows written).

## Current status (2026-12-22)

- Desktop + web bridge parity complete for field-selective imports, database scope/targeted multi-write, safe new-item defaults, XLSX/counts/ZIP, backups/ledger/Restore, the clean adapter contract/fixtures, and the new **Amend CoPOS DB** tab (permanent previewed CoPOS database updates with automatic local/cloud backups and cloud restore).
- Current web deployment: Worker `redacted-id`, shell cache `spoilage-tracker-shell-v55`; tests: `test_copos_bridge.py` **58/58** (+ integration 1 = 59 total, clean under `-W error::ResourceWarning`), web `spoilage-tracker/web` **122/122**, `copos-sim` **43/43**.
- **New-item safety (current):** web and desktop **Create new items** defaults off; ticking it makes Apply import confirm **"Are you sure you want to write X new items?"** (X = new CoPOS codes × target databases; Cancel applies nothing).
- **Web multi-write:** **Write selected databases** writes matched updates to every checked DB containing the UPC and creates new items in each checked DB (unless Create new items is off); single-target mode writes only the chosen DB. **Deselect all databases** clears the scope.
- **Desktop import source:** `default_barcode_dir()` prefers `barcode-inventory/databases` when aisle DBs exist; the Import tab has a **Database / source** bar with Folder… / DB file… / Barcode DBs / Reload; Xvfb smoke showed 18 scopes and all target choices.

- **New-item safety defaults (current):** web and desktop **Create new items** defaults off; ticking it prompts "Are you sure you want to write X new items?" before Apply import (multi-write multiplies by selected DB count).
- **Import target / source fixes (current):** web **2. Databases to match/update (import scope)** checkboxes drive both counts/export and the item import target: the **Target database for new items** dropdown lists only checked databases, plus **Write selected databases (N)** when >1 are checked, plus **New database label…**; **Deselect all databases** clears the checked scope. Single-target choice matches/writes only that database; **Write selected databases** updates matched rows in every checked DB containing the UPC and creates new items in each checked DB (unless Create new items is off); counts stay scoped to checked DBs. Desktop Import ← CoPOS has its own **Database / source** bar (entry + Folder… + DB file… + Barcode DBs + Reload) and `default_barcode_dir()` prefers `barcode-inventory/databases` when aisle DBs exist (`copos-sim.db` only fallback), so all 18 aisle databases appear as scopes/target choices. Desktop item imports update selected scope DBs and send new items to the chosen target database.

## Web version

A cloud sibling lives in `spoilage-tracker/web` at
**https://store.example.invalid/co-pos/bridge/** (portal `/co-pos/`):

- **Export → CoPOS** — read the cloud Barcode Inventory catalog (same D1
  databases as `/inventory/`), pick database subsets, edit the category mapping
  table, generate `ITMCAT.TXT`, `ITEMS###.TXT`, `IPTMP###.TXT` and
  `manifest.json`, download individually or as a ZIP; duplicate GTINs merge
  across selected databases.
- **Import ← CoPOS** — browser-parsed CoPOS 4.1 `.xlsx`, `ITEMS###.TXT`,
  `IPTMP###.TXT` (price rows), counts (`INYYYYMM.TXT`), reference
  ITMCAT/location files, and sale/movement/TLOG summary parsers. Both Export
  and Import share a **Databases to update / scope** picker; targets list the
  checked DBs individually plus **Write selected databases** for multi-write
  (or a new DB label), with **Deselect all databases** clearing the scope.
  Field/heading checkboxes (Title, Brand, Vendor, Category, Size, Price, Cost,
  Qty; presets `All fields` / `Vendors only` / `Costs only` / `Prices only`),
  overwrite / qty overwrite / new-item switches (Create new items is off by default;
  checked by default and unchecked Apply asks to confirm the new-item count),
  target DB or new DB label, local preview
  of matched/new/conflicts/duplicate CoPOS rows, then batched safe apply via
  the Worker API using the shared catalog and field-update metadata. Counts
  compare/apply preserve the shelf/back stock split and report unknown codes.
  ITMCAT categories are staged as a category-code → description reference for
  item previews/apply; TLOG/sale/movement files show parsed summaries without
  inventory writes.
- **Amend CoPOS DB** — new third web tab that writes directly to the cloud CoPOS database (`copos-tracker-db` / `COPOS_DB`, `copos_items`) from CoPOS export files: CoPOS 4.1 `.xlsx` / `ITEMS###.TXT` item snapshots, `IPTMP###.TXT` pricing, movement reports and `SA######.TXT` sale files. It auto-detects the kind in the browser, lets you select field groups (product details / pricing & sale prices / movement figures / stock quantities default off), never treats blank cells as wipe values, previews old → new changes per source row, requires an explicit acknowledgement and confirmation, and saves an automatic cloud backup (`copos_amend_backups` + `copos_amend_backup_rows` in `copos-tracker-db`, migration `0018`) before the first write. Backups list + admin-only Restore (with pre-restore safety backup) live under the tab; matching/amdending uses canonical GTIN/PLU candidates and `copos_items.rev` optimistic checks. New item creation is off by default and path-based on `Allow creating new items` with confirmation. The desktop app has the equivalent **Amend CoPOS DB** tab targeting a local CoPOS SQLite DB with automatic BackupLedger snapshots/restore.
- **Limits** — TLOG/sale/movement files in the Import tab are still parsed for reporting summaries only (use Amend CoPOS DB for applying movement/sale files to the CoPOS database; TLOG remains summary-only in the web bridge); category writes back to inventory, live CoPOS terminal sync and creating a new target DB as non-admin are not supported in the web bridge; the local SQLite/CoPOS-file path remains this desktop repo. API routes: `GET /api/copos/bridge/catalog`, `POST /api/copos/bridge/import`, `POST /api/copos/bridge/import/counts`, `POST /api/copos/bridge/import/daily-movement` (chunked apply; `POST .../daily-movement/preview` for previews), `GET /api/copos/bridge/daily-movement` (stored daily movement numbers/report metadata; `date`/`from`/`to`/`upc`/`limit` filters), `POST /api/copos/bridge/amend/preview|backup|apply|finalize|restore`, `GET /api/copos/bridge/amend/backups`. The web bridge Import tab also offers **Preview daily movement** / **Apply daily movement** for Option 3.21 reports; daily movement is stored in the main D1 (`web/migrations/0021_copos_daily_movement.sql`) and applying subtracts sold+spoiled from cloud inventory and writes `entry_mode='spoilage'` throw-away markers + lot parity in D1 `expirations` (re-imports are delta-idempotent). See `spoilage-tracker/web/README.md` → "CoPOS area".

## Web parity wave (2026-12-28 — latest)

- **Labels/controls aligned with desktop:** web **Preview import**, **Apply daily movement**, **Generate CoPOS files…**, **Save ZIP…**, **Create new items** (unchecked by default; ticking it prompts the new-item count confirmation before Apply), **Overwrite existing fields**, **Databases to match/update (import scope)**, **Target database for new items**, **Auto-map new**, and **Edit selected mapping…** (inline mapping cells remain editable). Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v71`**; web tests **155/155**; live labels verified.

## Features

- **Amend CoPOS DB (desktop + web)** — permanently update the local/cloud CoPOS database from CoPOS export files (`ITEMS`/XLSX, `IPTMP` pricing, movement report, sale file) with a preview (old → new), field-group selection, blank-value protection, explicit acknowledgement/confirm, automatic pre-write backups, local BackupLedger/Backups restore, and cloud backup list + admin Restore.
- **Export → CoPOS files** — `ITMCAT.TXT`, 74-column `ITEMS###.TXT`, `IPTMP###.TXT` and manifest with warnings/duplicates.
- **Import ← CoPOS files** — item exports, categories, pricing, sale files, movement reports, inventory counts and TLOG, normalised and matched to local products.
- **Safe preview/apply workflow** — matched/new/conflict plan, fill-empty defaults, explicit overwrite flags, pre-write SQLite snapshots + `manifest.json` + import ledger, and audit trail.
- **Clean adapter contract + synthetic fixtures** — `docs/ADAPTER_CONTRACT.md` documents every field mapping/template/merge rule; `docs/templates/` holds header-only file templates; `fixtures/pack-basic` and `fixtures/pack-edge` provide deterministic synthetic fixture packs with manifests/hashes/expected classifications.
- **Reversible imports (backup ledger + Restore)** — every local apply snapshots touched SQLite DBs/files before writing (existence flags + sha256), appends to `backups/copos-bridge-ledger.jsonl`, keeps the newest 20 snapshots per target, and exposes `backups list|restore|delete|prune` CLI plus the GUI **Backups…** dialog (Restore takes a pre-restore safety snapshot and removes files created by the import).
- **Database scope selectors (Export + Import)** — check which databases to export or match/update; CLI `--db-scope DB[,DB]` accepts labels/slugs; single-database updates never touch unselected databases.
- **CoPOS 4.1 XLSX import** — desktop bridge parses `.xlsx`/`.xlsm` exports (`copos_xlsx.py`), applying only the selected fields; `.xls` is refused with a convert-to-xlsx hint.
- **Counts compare/apply GUI** — desktop Import tab has Compare counts / Apply counts with the same duplicate-best-stock rule as the web bridge, range-limited to the selected databases and backed up.
- **Export ZIP + mapping reset** — Save ZIP… packages generated CoPOS files; Reset auto codes restores deterministic category mappings.
- **Field/heading-only imports** — select local fields or exact CoPOS headings (e.g. `--fields "Unit SRP"`, `--fields "Vendor Code"`, `--fields "Unit Cost"`, or the GUI presets) without touching other columns; combine with `--overwrite` to amend existing vendor/cost/price values and `--no-new` to update existing entries only.
- **Current barcode-inventory schema support** — reads vendor/srp/cost/shelf+back schema with legacy manufacturer/lowest/highest fallback; exports Unit SRP from SRP and Unit Cost from local Cost when present; count/quantity imports keep `shelf_stock + back_stock = quantity_on_hand` (preserving back stock).
- **Duplicate handling and category mapping** — merges duplicate GTINs across aisle DBs and keeps editable CoPOS category codes/departments/margins.
- **GUI and CLI** — shared `translator.py` core with a PySide6 desktop app (legacy Tk escape hatch via `--legacy-tk` / `GROCERY_UI=tk`) and scriptable command line.
- **Companion simulator tested loop** — cross-repo round-trip tests with clean-room `copos-sim`.
- **PLU cross-check for zero-padded UPCs** — when a local UPC has 5+ leading zeros (for example `000000050128`, `000000800235`, or `000000506670`), targeted CoPOS lookup, bulk import planning, counts compare/apply, daily movement matching, amend matching and simulator lookup also check PLU codes: the **last 3–6 digits** (`50128`, `050128`, `0128`, `128`) and the **PLU reference prefix** formed by dropping one trailing check/sequence digit from significant 4-, 6- or 8-digit codes (`000000800235 → 80023`, `000000506670 → 50667`, `000000003032 → 303`), plus `.PLU` forms. Standard GTIN/PLU matches win first; targeted lookup returns `match_method: "plu_suffix"` and the desktop/web Populate dialog shows **Matched via PLU cross-check (CoPOS PLU N)**; bulk import, counts compare and daily movement apply this fallback only to incomplete/not-found local rows and skip ambiguous collisions. Examples verified: `000000050128 → 50128 POTATO SALAD`, `000000050111 → 50111 TURKEY & BRIE SANDWICH`, `000000800235 → 80023 GEORGES MILL MILLSTONE WASH RIND`, `000000506670 → 50667 APRICOT RESERVES`.
- **Read-only per-UPC lookup (`translator.lookup_copos_items`)** — optional offline fallback for barcode-inventory **Populate from CoPOS…**: opens `../copos-sim/copos-sim.db` (`items`/`categories`) with SQLite `mode=ro`, matches item code and `alt_code` via UPC candidates (raw/12/13/14/8-digit/leading-zero/PLU + zero-padded PLU suffix cross-check), returns normalized CoPOS fields + category description and matched count; never writes to CoPOS or inventory. Web uses the equivalent cloud `GET/POST /api/copos/bridge/lookup` against `copos-tracker-db`.

## Detailed features

- **CoPOS item template conversion (74 columns)** — maps local products onto
  `UPC/PLU, Description, Department #, Item Category Code, Brand Code, Vendor
  Code, Unit Cost, Margin, Unit SRP, Pack Size, Item Units, Food/Random-Weight/
  Taxable/etc flags, receipt description, keywords, QOH, date added, …`.
- **Automatic category mapping** — every local category gets a unique
  `≤ 8`-character CoPOS code, a `≤ 30`-character description, a department,
  random-weight flag (Produce/Bulk/Deli/… by default) and default margin.
  Editable in the GUI mapping table (double-click) or in
  `copos-mapping.json`; edits persist and flow into every export/import.
- **Sane price math + schema compatibility** — reads the current
  barcode-inventory `vendor`/`srp`/`cost`/`shelf_stock`/`back_stock` schema and
  falls back to legacy `manufacturer`/`lowest_price`/`highest_price` rows.
  Imported quantities and applied counts on current-schema DBs preserve back
  stock and recompute shelf stock so the split matches `quantity_on_hand`;
  newly added rows start with `shelf_stock = qty`, `back_stock = 0`.
  `Unit SRP` comes from positive local `srp` (or old price pair); `Unit Cost`
  uses local `cost` when present, otherwise derives from the mapping margin
  (`SRP × (1 − margin)`). Margin/RSP stay blank when a product has no price.
- **Dirty-data normalisation**:
  - GTIN canonical keys (`012000161001`, `0012000161001`, `00012000161001`
    all match as one product), check-digit validation warnings.
  - Vendor pack suffixes (`0005844977198-2` → base UPC + pack hint).
  - PLUs (`.1001`, `1001`, `plu 1001`), alt codes, free-form local codes.
  - `$1,234.50`, `(2.50)`, `33%`, blanks; `Y/N/yes/1`; US + ISO dates.
- **Duplicate handling** — the same GTIN in multiple aisle databases is
  merged for export (preferring the row with stock > 0) and every duplicate is
  recorded in the preview/manifest. Duplicate CoPOS item codes (12/13-digit
  variants) collapse to one plan entry with the extras listed.
- **Import preview & safe apply** — every import is previewed as
  `matched / new / conflict` rows (title, brand, category, size, price);
  applying requires a backup (taken automatically into
  `<base>/backups/copos-bridge-<timestamp>-.../` with `manifest.json`, recorded in `backups/copos-bridge-ledger.jsonl`; list/restore with CLI `backups` or GUI **Backups…**; newest 20 snapshots kept per target). Default merge only **fills
  empty local fields** and never touches quantities; explicit options
  (`--overwrite`, `--overwrite-qty`) replace differing fields / apply CoPOS
  QOH. New CoPOS items are created in a target labeled database (default
  `copos-import.db`; never silently overwrites an existing target row).
- **Field / heading-only imports** — restrict an import to any subset of
  fields by local field name or by the actual CoPOS column heading
  (`--fields "Unit SRP"`, `--fields "Vendor Code"`, `--fields "Unit Cost"`,
  `--headings "Description,Unit SRP"`, `--only price`), or untick the field
  checkboxes in the Import tab (`All fields` / `Vendors only` / `Costs only` /
  `Prices only` presets). Only selected fields are compared, filled, conflicted or
  overwritten; every other local column is left untouched. Matching still uses
  UPC/alt codes, so e.g. `--fields "Unit SRP"` populates prices only. New rows
  contain just the selected fields; quantities on existing rows require
  selecting `Qty`/`Inventory QOH` **and** `--overwrite-qty` (or `Overwrite
  quantities` in the GUI).
- **All the other CoPOS files**:
  - `ITMCAT.TXT` categories → staged store.
  - `IPTMP###.TXT` price-change file → patches staged item cost/SRP/qty-case.
  - `SA######.TXT` sale file → staged sale price/cost/start/end.
  - 18-column **movement report** → staged plus `$Sales last 6 months` /
    last-sold patched onto items.
  - 44-column **Option 3.21 Daily Sales (Movement) By Item** report (with
    `Qty Sold`/`Qty Sold (While On Sale)`/`Qty Spoiled`/`Qty/Case` and report
    metadata/totals) → staged in `daily_movement_reports`/`daily_movement`;
    the Import tab adds **Preview daily movement** / **Apply daily movement**.
    Both preview and apply show a **Movement preview — top 10 products** table
    above the import plan (ranked by Qty Sold, with on-sale/spoiled units, sales
    dollars, match status, local DB and stock-after; unmatched report codes are
    included; the legacy 18-column movement report uses the same top-10 table
    ranked by 6-month units sold). Matching uses the same canonical UPC/PLU
    rules and selected database scope as counts. Applying writes a BackupLedger
    snapshot of the touched aisle DBs + local `spoilage.db`, then (1) subtracts
    `Qty Sold` and `Qty Spoiled` from shelf first then backstock
    (`quantity_on_hand = shelf + back`), **never clamping at zero**: when sold +
    spoiled exceeds on hand the row is written with a negative quantity (and
    negative shelf, back 0) so bad movement numbers are visible in Barcode
    Inventory (preview counts expose `negative_rows` / `negative_units`, apply
    returns `negative` / `negative_items`),
    (2) reconciles tracked Spoilage Tracker lots FIFO to the new shelf/back
    totals, (3) upserts one `entry_mode='spoilage'` throw-away marker per
    report UPC/period (`quantity == thrown_away`) so daily spoilage appears in
    the spoilage app (even for unmatched deli/service items), and (4) stores
    the report + row numbers for suite reporting.  Re-importing the same
    period is idempotent: only changed cumulative quantities are applied as a
    delta (a refreshed same-day report never double-subtracts; downward
    corrections add the difference back).  Legacy Tk UI has matching
    Preview/Apply rows; CLI is `import-daily-movement FILE... [--apply]`
    and `daily-movement [--date YYYY-MM-DD] [--json]`.
  - `INYYYYMM.TXT` **inventory counts** (and CoSAT worksheet layout) →
    compare against local QOH (variances/unknowns) and optionally apply.
  - `txMMDDYY.txt` **transaction log (TLOG)** — full 104-field sale header,
    36-field sale line, 40-field return header, 22-field return line spec →
    stored in the staging DB for sales totals, top items, unmatched codes, and
    net-of-returns velocity.
- **Staging store + audit trail** — `copos-bridge.db` (git-ignored) keeps
  imported CoPOS items/categories/sales/lines/movement/counts, canonical
  links to your local rows, and an `audit_log`. Re-imports are idempotent.
- **GUI + CLI** — PySide6 desktop app (legacy Tk escape hatch via `--legacy-tk` / `GROCERY_UI=tk`) with export preview, editable category
  mapping, generated-file summary and an import preview table; matching CLI
  commands for scripts/cron.

## Requirements

- Python 3.10+ (3.14 tested) — **stdlib only** (`tkinter`, `sqlite3`, `json`,
  `csv`-free tab codecs). No pip installs.
- **Default database:** the built CoPOS simulator database
  `../copos-sim/copos-sim.db` when present (CoPOS `items`/`categories` schema).
  At the top of the bridge you can temporarily point at another `.db` file or
  at the sibling `barcode-inventory/databases/` folder (`DB file…`, `Folder…`,
  `Sim DB`, or `--barcode-dir` / `--database`); a fresh launch always starts
  back on the built `copos-sim.db`.
- Optional: the clean-room [copos-sim](../copos-sim) repo to test the whole
  loop end to end without touching real CoPOS.

## Quick start

```bash
# place repos side by side
#   sandbox/barcode-inventory/   sandbox/spoilage-tracker/
#   sandbox/copos-bridge/        sandbox/copos-sim/
cd copos-bridge

# GUI (desktop)
python3 bridge_app.py

# status of local catalog + staging store
python3 copos_bridge_cli.py status

# build CoPOS files from ../barcode-inventory/databases
python3 copos_bridge_cli.py export --out ./copos-out

# preview a CoPOS item import (no writes)
python3 copos_bridge_cli.py import-items ITEMS001.TXT ITMCAT.TXT

# preview + apply (backup taken first)
python3 copos_bridge_cli.py import-items ITEMS001.TXT --apply --target-label copos-import

# heading-only import: only prices, nothing else (preview first; add --apply to write)
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields "Unit SRP"
# prices only, overwriting existing prices, existing items only
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields price --overwrite --no-new --apply
# vendor or cost only, amending existing entries (no new items)
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields "Vendor Code" --overwrite --no-new --apply
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields "Unit Cost" --overwrite --no-new --apply
python3 copos_bridge_cli.py fields                  # list supported fields + CoPOS headings

# TLOG summary; counts comparison; apply counts
python3 copos_bridge_cli.py import-tlog tx121926.txt
python3 copos_bridge_cli.py import-counts IN202612.TXT
python3 copos_bridge_cli.py counts --apply
python3 copos_bridge_cli.py backups               # list import snapshots/ledger
python3 copos_bridge_cli.py backups restore <id>  # reversible restore (safety snapshot first)
python3 copos_bridge_cli.py backups prune         # keep newest 20 per target
```

### Desktop GUI

`python3 bridge_app.py` opens two tabs:

- **Export → CoPOS**: the top **Database** field defaults to `../copos-sim/copos-sim.db`; type/browse another `.db` file or `barcode-inventory` folder to switch temporarily for imports/export, or click **Sim DB** to return to the built simulator database. **DB file…** / **Folder…** pick either source, **Reload** re-reads it, and the mapping file sets categories. See the
  category mapping and converted item preview, double-click a mapping row to
  edit code/description/department/random-weight/margin, then **Generate
  CoPOS files…** writes `ITMCAT.TXT`, `ITEMS###.TXT`, `IPTMP###.TXT` and a
  `manifest.json` with warnings/notes and duplicate GTINs. When the database is a CoPOS simulator `.db`, imports update its `items` rows directly (title→description, brand→brand_code, vendor→vendor_code, category→category_code, size→pack_size, price→unit_srp, cost→unit_cost, qty→qty_on_hand), new items insert into `items`, counts update `qty_on_hand`, and backups are written next to the database under `copos-sim/backups/copos-bridge-<timestamp>-.../` with manifest/ledger entries. A different database chosen at the top is used for the current preview/import only and is not persisted; restart or **Sim DB** returns to the built simulator database.
- **Import ← CoPOS**: add one or more files (auto-detected by name/content),
  choose a target database label for new items, tick which fields to import
  (`Title / Brand / Vendor / Category / Size / Price / Cost / Qty`, with
  **All fields / Vendors only / Costs only / Prices only** presets — the hint
  line shows which CoPOS heading feeds each field), **Preview import** → table
  of matched/new/conflict rows with our vs CoPOS titles, vendors, prices, costs,
  categories and planned action, then **Apply import**
  (backup + merge). Changing the field tickboxes and applying again re-previews
  automatically. The activity log at the bottom summarises every step.

### CLI reference

| Command | Purpose |
| --- | --- |
| `status` | Show local DBs/product/category counts + staging store counts |
| `export [--out DIR] [--prefix 001] [--barcode-dir DIR] [--mapping FILE]` | Write `ITMCAT.TXT`, `ITEMS###.TXT`, `IPTMP###.TXT`, `manifest.json` |
| `classify FILE...` | Detect each file's CoPOS kind (items/categories/pricing/sale_file/movement/tlog/counts/location/catalog) |
| `import-items FILE... [--apply] [--target-label LABEL] [--fields FIELDS] [--overwrite] [--overwrite-qty] [--no-new]` | Import item/category/pricing/sale/movement/count/TLOG files into the staging store, build a merge plan, optionally apply. `--fields`/`--headings`/`--only` accept field keys or CoPOS column headings (comma-separated or repeated) to restrict the import to those fields |
| `fields` | List importable fields, their local columns, and the CoPOS headings that feed them |
| `import-tlog FILE...` | Import `txMMDDYY.txt` transaction logs; totals, top items, unmatched codes |
| `import-counts FILE... [--month YYYY-MM] [--apply]` | Import `INYYYYMM.TXT`, compare with local QOH, optionally set matched local quantities |
| `counts [--month YYYY-MM] [--apply]` | Re-compare imported counts with local catalog |
| `import-daily-movement FILE... [--apply] [--spoilage-db PATH] [--date YYYY-MM-DD] [--db-scope DB] [--no-default-new]` | Parse + stage a CoPOS **Option 3.21 Daily Sales (Movement) By Item** report; without `--apply` only previews matched inventory + spoilage throw-away markers, the count of new unmatched UPCs that will be added to the Default database, and the top-10 products by Qty Sold. With `--apply`, backs up then subtracts `Qty Sold` + `Qty Spoiled` from matched inventory rows (negative quantity allowed so over-sold/bad movement is exposed), adds new numeric UPC/PLUs to `databases/default.db` automatically (disable with `--no-default-new`), records Qty Spoiled as thrown-away markers in the local Spoilage Tracker (reconciling tracked lots). Re-import is delta-idempotent; `SPOILAGE_STORE` or sibling `../spoilage-tracker/spoilage.db` is the default spoilage DB |
| `daily-movement [--date YYYY-MM-DD] [--upc CODE] [--json]` | Show staged daily movement report totals/metadata/rows (daily numbers for suite reporting) |
| `import-file FILE... [--kind KIND]` | Import any non-item CoPOS file into staging |
| `report` | Sales/returns/net/tax/gross-profit summary + top items from TLOG imports |
| `mapping [--dry-run]` | Add auto-mapped categories for all local categories and save the mapping |

Global flags: `--store PATH` (staging SQLite, default `./copos-bridge.db`),
`--barcode-dir` (also `--database`; accepts a CoPOS sim `.db`, a single
barcode-inventory `.db`, or a databases folder; default: built
`../copos-sim/copos-sim.db`), `--mapping`, `--json`, `--verbose`.
Run any subcommand with `--help` for details.

### GUI vs CLI: what writes what

| Action | Writes to |
| --- | --- |
| `export` / GUI Generate | `out_dir/ITMCAT.TXT`, `ITEMS###.TXT`, `IPTMP###.TXT`, `manifest.json`; saves `copos-mapping.json` |
| any `import-*` without `--apply` | staging store only (`copos-bridge.db`) |
| `import-items --apply` / GUI Apply | matched local `databases/*.db` (fill-empty by default), new rows in `databases/<target>.db`, automatic backups, `links`/`audit_log` in staging store |
| `counts --apply` | matched local rows' `quantity_on_hand` = counted value, automatic backups |
| `import-daily-movement FILE --apply` | matched local rows −= `Qty Sold` + `Qty Spoiled` (shelf first, backstock preserved; shelf+back=total; negative stock is written rather than clamped so bad movement numbers are exposed), tracked spoilage lots FIFO-reconciled, `entry_mode='spoilage'` throw-away markers for every report UPC with Qty Spoiled; automatic backups of touched aisle DBs + spoilage DB |

## File layouts supported

| File | Layout | Direction | Notes |
| --- | --- | --- | --- |
| `ITEMS###.TXT` | CoPOS Item Template, 74 columns | both | tolerant of template preamble rows, header row, or headerless positional rows; writer emits 3 preamble rows + header + rows |
| `ITMCAT.TXT` | Category Code, Description, Food Item, Random Weight, Default Margin | both | max 8 / 30 / 5 chars enforced on export |
| `IPTMP###.TXT` | UPC/PLU, Description, Unit Cost, Unit SRP, Qty/Case, Case Cost, Case Retail | both | price-change patch for staged items |
| `SA######.TXT` | UPC/PLU, Vendor SKU, Description, Qty/Case, Start, End, Sale Cost, CS/EA, Sale Price | import | patches staged sale fields |
| Movement report | 18 columns from CoPOS 6.8 / Item Movement template | import | stages sales velocity, patches `$Sales last 6 months` |
| `INYYYYMM.TXT` | header-detected count export; CoSAT worksheet fallback (`Item Code, Quantity, Break Pack, Description, Brand, Location`) | import | CoPOS doesn't publish a fixed column list; reader maps common header aliases |
| `txMMDDYY.txt` | S H (104 fields), S L (36), R H (40), R L (22) — May 2021 TLOG spec | import | parsed into sales + sale_lines; idempotent per document |
| Location file | Location Code, Description, Linear Feet | import | stored in `meta` as `location:<code>` |
| `ITEMS` template / `ITMCAT` / `IPTMP` / `INYYYYMM` / `TLOG` | — | export | written by `export` (items/categories/pricing only); other files are generated by the simulator or real CoPOS |

`samples/` contains synthetic example files in every supported layout; they
are generated by this repo's own codecs (no CoPOS-proprietary content).

## Mapping & conversion rules

### Local → CoPOS items

| CoPOS column | Source |
| --- | --- |
| `UPC/PLU` | local `upc` (pack suffix / whitespace stripped) |
| `Description` | `title` → `description` → `brand` → `upc` |
| `Department #` | mapping `categories[category].department` → `default_department` |
| `Item Category Code` | mapping category code (unique ≤ 8 chars, auto-generated if missing) |
| `Brand Code` | `brand_codes[brand]` → derived A–Z0–9 code ≤ 6 chars (`Late July` → `LATEJU`) |
| `Vendor Code` | `default_vendor` (default `UNFI`, override in mapping) |
| `Unit SRP` | local `price`: positive `srp` (new schema), else first positive of `lowest_price` then `highest_price` |
| `Unit Cost` / `Margin` | local `cost` when present (new schema), else `SRP × (1 − margin/100)` and mapping margin (default 33); blank if no price/cost |
| `Pack Size` | local `size` (trimmed to 20 chars) |
| `Item Units` | `LBS` when category is random-weight, else `EA` |
| flags | mapping defaults (`food Y`, `ebt Y`, `discountable Y`, `taxable N`, `shelf tags Y`); `random_weight` per category |
| `Desc for Receipt` | uppercase, ≤ 30 chars |
| `Keyword` ×7 | tokens from brand/category/description (distinct, ≤ 7) |
| `Inventory QOH` | local `quantity_on_hand` (clamped at 0) |
| `Date Added` | local `created_at` as `MM/DD/YYYY` |
| `Active` | `Y` |
| sale/member/case/cost/expiry columns | blank (set `default_expiry_days` in mapping if wanted) |

Categories used by exported products become rows in `ITMCAT.TXT`
(code, description ≤ 30, food, random weight, margin). Only products with a
price produce `IPTMP###.TXT` rows. Every skipped duplicate, invalid check
digit, missing price, long description, or truncated category becomes a
`warnings`/`notes` entry in the manifest and GUI/CLI output.

### Field / heading-only imports

You can restrict an item import to any subset of fields. Choose fields either
by local key or by the CoPOS column heading (case-insensitive; aliases work
too). Only those fields are compared (conflicts), filled, overwritten, or
written into new rows — everything else in your databases stays untouched.

| Field key | Local column(s) written | CoPOS headings accepted |
| --- | --- | --- |
| `title` | `title` | `Description`, `Item Description` |
| `brand` | `brand` | `Brand Code`, `Brand`, `Brand Name` |
| `category` | `category` | `Item Category Code`, `Category`, `CoPOS Category`, `Vendor's Category` |
| `size` | `size` | `Pack Size`, `Size`, `Pack` |
| `price` | `srp` (or legacy `lowest_price`/`highest_price`) | `Unit SRP`, `SRP`, `MSRP`, `Retail Price`, `Unit Price`, `Price` |
| `qty_on_hand` | `quantity_on_hand` | `Inventory QOH`, `QOH`, `Quantity on Hand`, `Quantity` |

```bash
# look up supported fields/headings
python3 copos_bridge_cli.py fields

# preview a prices-only import using the CoPOS item heading "Unit SRP"
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields "Unit SRP"

# apply prices only, overwriting differing existing prices, existing items only
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields price --overwrite --no-new --apply

# combine headings/fields, comma-separated or repeated
python3 copos_bridge_cli.py import-items ITEMS001.TXT --headings "Description,Unit SRP"
python3 copos_bridge_cli.py import-items ITEMS001.TXT --fields price --fields size
```

Rules:

- **Matching is unaffected** — UPC/alt-code/PLU matching still finds the local
  row; field selection only limits what is read from/written to it.
- **Conflicts are evaluated only for selected fields.** With `--fields price`,
  differing titles/categories are ignored (no conflict rows for them) and are
  never changed. `--overwrite` applies selected-field conflicts only, and
  `--overwrite-qty` is ignored unless `qty_on_hand`/`Inventory QOH` is selected.
- **Quantities on existing rows** are written only when the field selection
  includes `qty_on_hand` (or all fields are selected) **and**
  `--overwrite-qty` / *Overwrite quantities* is enabled.
- **New items** (`new` entries; disable with `--no-new` or *Create new items*)
  are created with just `upc` plus the selected fields; unselected columns stay
  at their defaults and `lookup_status` is `not_found` unless `title` was
  selected with a value.
- **Empty/unknown selection is rejected** (`No import fields selected` /
  `Unknown import field(s)`); `--fields all` (or omitting it) means every field.
- In the GUI, the Import tab's eight field checkboxes drive the same mechanism;
  **Vendors only** selects just `vendor`, **Costs only** just `cost`, **Prices
  only** just `price`, **All fields** resets to default, and applying after
  changing ticks re-previews automatically. Tick **Overwrite existing fields**
  to amend differing vendor/cost/price values; turn off **Create new items** to
  amend existing entries only. The preview footer
  shows `Fields: Price (SRP)` etc., and `plan["selected_fields"]` / the apply
  summary's `fields` field expose the selection in JSON output.

### CoPOS → local merge plan

Matching order for each CoPOS item: exact canonical GTIN → CoPOS `Alternate
Item Code` (canonicalised) → exact code string (PLUs/free-form). Pack suffixes
are stripped before canonicalisation. If several local rows match (same GTIN
in multiple aisle DBs), the row with stock > 0 wins and the other matches are
listed on the entry.

For matched rows the plan computes:

- **fill** — local field is empty/None and CoPOS supplies a value: `title`,
  `brand`, `category` (via reverse mapping or CoPOS category description),
  `size`, `price` (`srp` on the current barcode-inventory schema, or both
  `lowest_price` and `highest_price` on legacy databases). Brand codes only
  fill an empty local brand; they never overwrite a local brand name.
- **conflicts** — local and CoPOS both present but different: `title`,
  `category`, `size`, `price`. Conflicts are **not** applied unless
  `--overwrite` is passed.
- **new** — no local match: row created in `<target-label>.db` with
  `upc, title, brand (brand code), category, size, lowest/highest price,
  quantity_on_hand (if positive), lookup_status, lookup_sources='copos'`.
- **quantities** — never changed on matched rows unless `--overwrite-qty`.
- **duplicate CoPOS codes** — same canonical GTIN appearing under multiple
  item codes: one entry (prefer active/described/priced/latest internal id),
  extras listed as `duplicates_copos`.

### Canonical code rules (`normalize.py`)

- 8–14 digit codes → zero-padded 14-digit GTIN (`012000161001` ≡
  `0012000161001` ≡ `00012000161001`); check-digit verified (invalid codes are
  warned about, still exported/imported).
- 1–7 digit numeric / `.PLU` / `plu 1001` → `PLU:<digits without leading zeros>`.
- Other values → `RAW:<UPPERCASED trimmed>`.
- `0005844977198-2` → base `0005844977198` + pack hint `2`.

## Staging store (`copos-bridge.db`)

Tables: `copos_items`, `copos_categories`, `sales`, `sale_lines`,
`sale_sheet`, `movement`, `daily_movement_reports`, `daily_movement`,
`daily_movement_applied`, `counts`, `links`, `audit_log`, `meta`
(see `store.py`). Runtime files are git-ignored: `copos-bridge.db*`,
`copos-mapping.json`, `copos-out/`, `__pycache__/`.

## Safety & operational notes

- **Backups first**: every apply (import plan or counts) writes a consistent
  SQLite backup of every touched database into
  `<barcode-dir>/backups/copos-bridge-<YYYYMMDD-HHMMSS>/` before opening a
  write transaction.
- Run the bridge while the desktop `barcode-inventory` / `spoilage-tracker`
  apps are **closed** (they keep SQLite WAL files open). Backups use the
  SQLite online backup API, so they are consistent even with WAL present.
- Local edits stamp `updated_at` and `updated_by='copos-bridge'`. The bridge
  does not inject cloud-sync outbox ops; your next desktop Sync Data / cloud
  refresh handles distribution.
- New-item inserts target a labeled database under `databases/` using the same
  `products` + `pending_lookups` schema as barcode-inventory, so the scanner
  app and web app see them normally.
- Secrets/credentials: none required. The translation uses only local files.

## Project structure

| File | Purpose |
| --- | --- |
| `copos_formats.py` | Tab-delimited codecs for all CoPOS layouts + TLOG field names/parser/writer + file-kind detection |
| `normalize.py` | GTIN/PLU/pack canonicalisation, check digits, money/date/Y-N coercion, text/category/brand helpers |
| `store.py` | Staging SQLite store (`BridgeStore`): items, categories, sales/lines, movement, daily movement reports/rows/applied deltas, counts, sale sheet, links, audit |
| `daily_movement.py` | Option 3.21 daily movement preview/apply: top-10 product preview (Qty Sold ranking), local inventory sales + spoilage deductions with negative stock exposed (no clamp), FIFO lot reconciliation, `entry_mode='spoilage'` thrown-away markers, automatic new-UPC Default capture, per-period delta idempotency, BackupLedger snapshot |
| `movement_defaults.py` | Shared automatic Default database capture for unmatched movement UPC/PLUs (preview candidate list, dedupe against all local DBs, default.db schema/create, safe field mapping, apply with added/skipped UPCS) |
| `translator.py` | Core logic: local catalog loader, mapping config, export row/ file builder, import parsing, merge plan, apply with backups, counts compare/apply, TLOG/movement/pricing/sale-file imports, read-only per-UPC lookup (`lookup_copos_items`) |
| `backups.py` | Pre-write SQLite snapshots + `manifest.json` + JSONL import ledger, restore with safety snapshot, 20/target retention, prune/delete |
| `docs/` | `ADAPTER_CONTRACT.md`, header-only `templates/` (all supported CoPOS layouts + TLOG field layout) |
| `fixtures/` | Synthetic fixture packs `pack-basic`, `pack-edge`, and `pack-daily-movement` (Option 3.21 daily movement/spoilage report) with `manifest.json` hashes/expected kinds |
| `bridge_app.py` | GUI launcher: PySide6 (`copos_bridge_qt/`) by default; legacy Tk UI via `--legacy-tk` / `GROCERY_UI=tk` |
| `copos_bridge_qt/` | PySide6 UI package (Export → CoPOS / Import ← CoPOS / Amend CoPOS DB tabs, dialogs, logic bridge, tests) |
| `suiteqt/` | Shared PySide6 framework (theme, models, widgets, dialogs, workers, workflow UI, upstream resolver, tests) |
| `copos_bridge_cli.py` | Argparse CLI over the same translator |
| `copos-mapping.example.json` | Template for the git-ignored `copos-mapping.json` |
| `samples/` | Synthetic example CoPOS files in every supported layout |
| `test_copos_bridge.py` | 66 offline tests: normalisation, codecs, store, export, mapping, import plan/apply/overwrite, field/heading-only selection, counts, daily movement parse/preview/top-10/negative-stock/default-capture/apply/idempotency/parity/CLI/GUI, legacy movement default capture, TLOG, current-schema compatibility, backup ledger/restore/retention, synthetic fixture packs, CLI, GUI smoke + Backups dialog |
| `test_integration_copos_sim.py` | Round-trip integration against sibling `../copos-sim` (skipped if absent) |
| `copos-bridge.db`, `copos-mapping.json`, `copos-out/` | Runtime files (git-ignored) |

## Tests

```bash
python3 -m unittest test_copos_bridge -v          # 65 tests (GUI skipped without display)
xvfb-run -a python3 -m unittest test_copos_bridge -v   # includes GUI smoke
python3 -m unittest test_integration_copos_sim -v      # 1 test; needs ../copos-sim sibling
```

Both suites are run with `-W error::ResourceWarning` in development.

## Companion simulator

`../copos-sim` is a clean-room blue-screen CoPOS clone/test double implementing
the documented import/export files, TLOG, item/category/location CRUD, pricing
math, periodic counts, reports, backup and a dense CoPOS menu tree, seeded with
deliberately dirty demo data. It has **two switchable data sources**: its own
CoPOS SQLite database (read/write — import large store exports here) and a
read-only CoPOS-style view over your `barcode-inventory` databases (so you can
see your app catalog in CoPOS screens). Large item imports are linear
(5,000 rows ~0.6 s). Use it to test conversions without risking real store data.
See the integration test for the full loop.

## Known limits / notes

- CoPOS's own importer behaviours are approximated from published docs and
  templates; always **test files on a CoPOS test/staging dataset first** (and
  contact CoPOS support before bulk template imports — the docs recommend
  that too).
- The inventory count export (`INYYYYMM.TXT`) has no published fixed column
  list; the reader detects common headers and falls back to the CoSAT
  worksheet order. If your CoPOS version emits different columns, send a sample
  and add aliases in `copos_formats.py`.
- The item file reader assumes the 74-column CoPOS Item Template order when
  no header row is present.
- TLOG support is read-only (import); the bridge does not write TLOG files
  (the simulator does, for testing).
- Spoilage expiry lots are not converted to CoPOS yet (CoPOS items only have
  `Default # Expiration Days`; mapping supports setting it). Roadmap:
  spoilage-aware exports, member file, vendor/catalog enrichment.
- Licensed under the GNU Affero General Public License (AGPL) v3.0 or later — see the [LICENSE](LICENSE) file.

See `HANDOFF.md` for architecture, research sources, pitfalls, and next steps.
