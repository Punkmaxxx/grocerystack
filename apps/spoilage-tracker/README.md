# Spoilage Tracker

**Architecture note:** CoPOS has no working inventory (sales/spoilage movement and item/price data only). Barcode Inventory is the real-world count source; Spoilage Tracker owns shelf/back lots. CoPOS Qty (QOH)/count snapshots are reference-only in imports and count reconciliation; BI counts export to CoPOS as `INYYYYMM.TXT`.


A local-first **expiration-date & incoming-stock log** for products that
already exist in your [barcode-inventory](https://github.com/YOUR-ORG/barcode-inventory)
databases. Built with the same modern-minimal Graphite + Teal desktop UI as
the scanner app (PySide6 / Qt 6 by default, with a one-release legacy Tkinter
escape hatch sharing the light palette): scan a UPC/EAN
with a standard wireless barcode reader (HID / keyboard-wedge), it matches the
product in your reference databases, then works in one of two modes:

1. **Delivery check-in mode** — the popup asks for **Expiration date**, **Shelf
   stock**, and **Backstock** entered together, shows the product's **current
   stock** (total and shelf/backstock split) plus the resulting shelf/backstock/
   total after this delivery, and automatically adds the entered shelf and
   backstock lots (same expiration date) to stock. Blank field counts as 0; at
   least one must be greater than 0. Works on desktop Qt/Tk, CLI, and both web
   apps (offline queues the shelf/backstock lots separately). Editing an
   existing single lot keeps its quantity + location dialog. If the expiration
   date is **8 days or fewer away**, saving shows a red **all-CAPS warning**:
   “YOU MAY HAVE BEEN SHORT-DATED BY THE VENDOR. PLEASE CONTACT YOUR MANAGER
   AND APPROPRIATE VENDOR, TO REPORT THIS INCIDENT AND RECIEVE CREDIT.” — the
   check-in still saves, the lot is flagged in a **separate short-date red-flag
   section**, and an **urgent receiving task** “Contact vendor for credit,
   investigate short-dated products” is created with all active admin users
   included and the product's aisle database attached.
2. **Inventory check mode** — asks first whether this is **shelf stock or
   backstock**, then **how many total units** were counted, then repeatedly
   asks for an expiration date + unit count until all counted units are
   assigned. A final **“Confirm this is all the stock”** dialog reviews the
   lots and resulting Barcode Inventory stock before saving. Confirming
   replaces that location's stored lots and mirrors shelf/backstock/total
   stock onto the matching Barcode Inventory product (absolute parity),
   including 0-unit counts (clears the location and updates stock to the
   remaining split); Back/Cancel saves nothing. A deep link from Barcode
   Inventory's audit override — `/spoilage/?inventory_check=UPC&shelf=S&backstock=B&total=N`
   — opens this workflow directly after login, explains the override, switches
   to Inventory check mode and prefills the chosen location's total; desktop
   `spoilage_app.py --inventory-check UPC --shelf S --backstock B --total N`
   opens the same dialog prefilled.

Spoiled stock can be **marked thrown away**: selecting an entry and pressing
**Thrown away…** opens a popup asking *how many units were thrown away*; on
confirm the row stays visible with **strikethrough**, stock/report quantities
subtract the thrown units, and fully thrown entries drop out of reports.
Fully thrown-away entries (no remaining stock, including CoPOS daily spoilage
markers) are hidden from the normal table behind a default-off **Thrown away
(N)** quick filter (desktop Qt also has **Entries ▾ → Show thrown away (N)**;
legacy Tk has a **Show thrown away** checkbutton), mirroring Barcode
Inventory's hidden/view **Not found (N)** filter; partially thrown lots with
stock left stay visible.

Deleting an entry moves it to the **Trash can** instead of removing it
immediately. Trash entries stay restorable for **14 days** (desktop Qt/Tk:
**Entries ▾ → Trash can (N)…**; web: **Entries ▾ → Trash can…**), then are
permanently deleted automatically. Restoring puts the entry back in the
inventory (and cloud sync brings the deleted cloud row back); the Trash shows
the deletion time and days left.

## Analytics Dashboard (2027-01-01 — latest)

- **Read-only `analytics-v1` dashboard** built from Barcode Inventory product snapshot (on-hand/shelf/back, stock cost/SRP values, out-of-stock/negative counts), Spoilage Tracker active lots (expired/expiring 7d/14d, at-risk value), staged CoPOS daily movement rows (`copos_daily_movements`, matched to products via active CoPOS items + PLU/alias registry) and shared aliases. **No new migration; SELECT-only; never writes inventory, spoilage, CoPOS, price batches, workflow or ledger data.**
- **Server/API:** `src/analytics.js` `GET /api/analytics` (auth required; 401 unauth; uses `loadBridgeCatalog(env, auth)` so aisle-restricted accounts only see accessible aisles and get 403 for inaccessible requested scope). Params: `days` 1–365 default 30, `category`, `vendor`, `db_slugs`/`db_slug`/`aisle`/`aisles`, `limit` 1–500 default 200, strict optional `today` (store-TZ today default). Returns `{ok, model_version:"analytics-v1", period, summary:{current,previous,delta,delta_pct,inventory,health:{price_sync,replenishment}}, daily, by_category, by_aisle, by_vendor, top_sellers, spoilage:{top_items,expiring,expired_units,expiring_units_7d,expiring_units_14d,spoilage_at_risk_value}, insights, rows_total, rows_returned, sources}`. Optional health blocks (isolated try/catch): price-sync drift counts + replenishment suggestion summary; no data-quality block (desktop local findings differ; Work Inbox owns data quality).
- **Pure model `public/co-pos/lib/business_metrics.js`:** `normalizeAnalyticsParams`, `analyticsParamsText`, `buildAnalytics`, `analyticsText`, `analyticsDailyCsv` (header `date,units_sold,revenue,cogs,gross_profit,qty_spoiled,items_sold`), `analyticsTopCsv` (header `upc,description,category,db_slug,vendor,units_sold,revenue,cogs,gross_profit,margin_pct,qty_spoiled,on_hand,srp,cost`); strict UTC period math; JS half-up rounding; inventory summary expiry counts matched-product lots only while top-level spoilage counts include orphan lots; unmatched movement/orphan lots included only when `includeUnmatched` and no category/vendor/aisle filters; deterministic rollup sorting and fixed-order insights (`no_sales`, `negative_stock`, `expired_stock`, `expiring_soon`, `out_of_stock`, `high_shrink`, `sales_drop`/`sales_growth`, health `price_drift`/`replenishment`); CSV formula-injection guards and CRLF.
- **Web UI (`/co-pos/bridge/`):** **Analytics** tab (`#tabAnalytics`, `#analyticsPanel`) after Replenish and before Amend; days/category/vendor/aisle filters, Refresh analytics, summary cards, period compare table, CSP-safe daily revenue/units and spoilage bar charts, category/aisle/vendor rollups, top sellers, spoilage/expiring lots, health table, insights, meta/assumptions/log; Export JSON / Daily CSV / Top CSV. Auto-loads on tab open, refreshes on filter changes; all user-derived text escaped. Desktop Qt/Tk **Analytics** tabs + CLI `analytics` use the same `analytics-v1` math locally with JSON/CSV export (shared team UI lives in web).
- **Verification/deploy:** web **203/203** (`tests/copos-analytics.test.mjs` 3 tests), copos-bridge **95/95** + integration **1/1**, bridge Qt **52/52**; Worker redeployed, shell **`spoilage-tracker-shell-v99`**, live `/api/health` 200, live bridge Analytics markers + app.js syntax OK, unauth `/api/analytics` 401. Cross-language parity fixture matched exactly (including orphan-lot split, PLU/unmatched rows, health price/replenishment blocks); no production rows modified. Field-readiness pass (2027-01-02): synthetic 2-day movement simulation (sales/spoilage, new aisle inventory, new lots/dates, zero-padded PLU, unmatched quick-add, backups) passed 76 checks; field-fixture parity across analytics/replenishment/scenario/sell-by was 0 diffs; daily-movement reapply uses stable Default marker source (no extra backup); analytics matches PLU candidate keys; desktop sell-by normalizes raw spoilage rows; CLI `--store` works globally before `analytics`; live read-only browser smoke of all pages/bridge tabs showed no JS errors; standalone Android builds/tests passed. No production rows modified.

## Full repo code audit (2027-01-01 — latest)

- **Regression matrix all green (re-run after audit fixes unless noted):** web **200/200** (`node --test tests/*.test.mjs`), all first-party JS `node --check` clean, Worker index import OK; copos-bridge **93/93** + integration **1/1**, bridge Qt **51/51**; `barcode-inventory` Tk **185/185**, Qt **199/199**, suiteqt **55/55**; `spoilage-tracker` Tk **74/74**, Qt **59/59**, suiteqt **54/54**; `copos-sim` Tk **47/47**, Qt **40/40**, suiteqt **54/54**; `pyside6-conversion` staging `run_tests.sh` exit 0 (389 tests per README); Python `compileall` OK for all upstream app repos; `grocerystack` audit OK + sync UP TO DATE; `groceryslim` web **120/120**, audit OK + sync UP TO DATE.
- **Audit fixes:** Python desktop models now use JavaScript-compatible half-up rounding via `jsnum.py` (`scenario_lab.py`, `replenishment.py`, `sell_by.py`, `price_sync.py`, `count_reconcile.py`, `daily_close.py`) — closes web/desktop parity drift on `.5` cases; scenario/replenishment spoilage-lot input now accepts both raw `quantity - thrown_away` rows and normalized `remaining` rows; replenishment recent daily movement keys are canonicalized; parity regression assertions added for odd rates and lot remaining; public docs/example configs scrubbed of leaked Worker deployment IDs and personal email.
- **Live safety verification (read-only):** `/api/health` 200, shell **`spoilage-tracker-shell-v93`**, live bridge Replenish/Scenario Lab markers + app.js syntax OK; new endpoints unauth 401 (`/api/replenishment`, `/api/scenario-lab`, `/api/scenario-lab/runs`, `/api/ops-ledger`, `/api/data-quality/inbox`, `/api/mapping-registry`); production D1 `spoilage-tracker-db` has all expected tables/columns for migrations 0025–0028 (registry, inbox dismissals/task source columns, `ops_ledger`, `scenario_lab_runs`), `copos-tracker-db` has `copos_amend_backups`/`copos_amend_backup_rows`; no production rows modified by the audit. Blank-page follow-up (2027-01-02): CoPOS Bridge client metrics module renamed to `public/co-pos/lib/business_metrics.js` because ad-blockers block script URLs containing `analytics.js`, which broke the module graph and left both views hidden; added default-visible login, `/co-pos/boot-guard.js` error fallback and `/api/report-summary` alias (legacy `/api/analytics` kept); verified in a uBlock Origin Firefox profile (all 51 public assets and all six pages load; Analytics tab live); shell **`spoilage-tracker-shell-v99`**. Second independent audit pass: hardened ops-ledger sync/record and DQ dismiss/restore permissions (manager/admin/token only), added aisle-restricted filtering on shared catalog + replenishment/scenario/ops/DQ reads and request-scope 403s, fixed mapping-registry delete validation and made replace-import non-destructive, added CSV formula-injection guards, scenario facet null guard + ownership-aware delete button, LIKE-wildcard escaping, DQ sync race handling; aligned desktop/web PLU-suffix matching, inactive-item exclusion, null-quantity lot handling, zero-price fallback, margin rounding formula, strict UTC dates and count-export half-up rounding; regression assertions added. Remaining low-risk notes: migration 0026 is not rerunnable (SQLite ALTER ADD COLUMN), ledger FNV/hash watermark edge cases, and staging remains the older base reference.
- **Honest notes:** `pyside6-conversion` staging stays the base reference snapshot (its CoPOS bridge UI does not include the later upstream tabs; upstream `copos-bridge` is source of truth); `spoilage-tracker-data` is intentionally private and tracks the runtime snapshot for scheduled email/lookup workflows.

## Replenishment & Par Suggestions (2026-12-31)

Read-only replenishment and par planning across systems (no new migration):
- Combines **Barcode Inventory** stock, **Spoilage Tracker** lots/expiries, **CoPOS sales/movement velocity and prices**, and **shared PLU aliases**; falls back to explicit **inventory-only** par/floor thresholds (par 6u/floor 2u, low confidence) when no sales velocity exists; negative stock is flagged count-first.
- Computes reorder point, par target, usable stock after FEFO spoilage risk, projected stock at delivery, suggested order quantity and estimated cost per item, plus **order-by-vendor rollup** and actionable statuses (order_now, count_first, watch, overstock, no_order).
- **API:** `GET /api/replenishment` (auth required; agency params lead/safety/par days + fallback settings + filters). No schema change; suggestions never mutate stock, orders, prices, CoPOS data or batches.
- **Web Replenish tab** in `/co-pos/bridge/`: levers/fallback settings, category/vendor/aisle/status filters, summary, vendor table, item table, JSON/CSV export.
- **Desktop:** Qt/Tk Replenish tab + CLI `replenish` have the same par-v1 logic locally with JSON/CSV export.

## Scenario Lab (2026-12-31 — latest)

A read-only what-if workspace for shared planning (D1 migration `0028_scenario_lab.sql`, applied in production):
- Levers: horizon days, demand %, SRP %, cost %, shrink/waste %, optional category and aisle scope; model combines **Barcode Inventory stock**, **Spoilage Tracker lots/expiries**, **CoPOS sales velocity/prices** and **shared PLU aliases**.
- **Never mutates live data:** preview/save/export only compute and store projections; saving a scenario stores parameters + result snapshot in shared `scenario_lab_runs`, logs `scenario-lab-save` (ops ledger dual-write), and is soft-deletable by creator/manager/admin.
- **Web Scenario Lab tab** in `/co-pos/bridge/`: Preview, Save, baseline vs scenario comparison (units, revenue, COGS, gross profit, margin, spoilage units/cost, stockout, ending stock, reorder), highlights (profit up/down, spoilage risk, stockout risk, reorder), item projections, saved scenarios Load/Delete, JSON/CSV export.
- **APIs:** `GET /api/scenario-lab`, `POST /api/scenario-lab/preview`, `POST /api/scenario-lab/save`, `GET|DELETE /api/scenario-lab/runs` (workflow access; 401 unauth, 503 pre-migration; preview has explicit assumptions and read-only guarantee; linear what-if model, not a forecast).
- **Desktop:** CoPOS Bridge Qt/Tk Scenario Lab local preview + JSON/CSV export; CLI `scenario`.
- Invariant unchanged: Barcode Inventory owns real-world counts; CoPOS has no working inventory (sales/prices only).

## Unified Operations Ledger (2026-12-31 — latest)

The suite now has one chronological, idempotent cross-system audit trail (D1 migration `0027_ops_ledger.sql`, applied in production):
- Every new `activity_log` operation (inventory scans/edits/audits, spoilage checks/throws, bridge imports/exports/applies, CoPOS simulator actions, workflow tasks/notes, users/admin, email, inbox, mapping registry) dual-writes into `ops_ledger` in real time.
- **Sync** also ingests structured facts: price batches/lines, CoPOS daily movement reports/applied lines, CoPOS amendment backups, mapping-registry field provenance, workflow tasks/notes and category-change requests — idempotently via deterministic event keys.
- **API:** `GET /api/ops-ledger` (filters from/to/category/source/aisle/outcome/actor/search/entity/reference, pagination, summary, `format=csv`), `POST /api/ops-ledger/sync`, `POST /api/ops-ledger/record` (explicit desktop/API events, ≤200/request). Requires workflow access; 401 unauth, 503 before migration.
- **Web Bridge Ops Ledger tab:** auto-sync on open, filters, summary cards, paginated timeline with before/after + metadata details, CSV/JSON export, sync/refresh log.
- **Desktop CoPOS Bridge Qt/Tk Ops Ledger tab + CLI `ops-ledger`:** local preview of the bridge staging `audit_log` (import/export/daily movement/counts/price sync/amend) mapped to the same event shape with category/search filters and JSON/CSV export; full cross-system ledger is in the web tab.
- Invariant unchanged: Barcode Inventory owns real-world counts; CoPOS has no working inventory (ledger records catalog/sales/movement facts only).

## Data-Quality Work Inbox (2026-12-31 — latest)

Data-quality issues now flow into the existing shared workflow inbox instead of living in another silo (D1 migration `0026_data_quality_inbox.sql`, applied in production):
- Findings are computed from the **10.10 App↔CoPOS catalog audit**, **Barcode Inventory** data quality (negative stock, incomplete metadata, duplicates), **Spoilage Tracker** parity/orphan/expired lots, **Sell-By Risk**, expired CoPOS sale windows, and **mapping registry** gaps (missing aisle/location/category map).
- Each finding has a stable key (`dq:v1:kind:aisle:code`), so **Push to workflow inbox** in the CoPOS Bridge **Work Inbox** tab creates/updates shared `workflow_tasks` idempotently with source metadata; completed tasks are never auto-reopened and assignees receive an in-app notification (email handled per workflow preferences).
- Findings can be **dismissed** (with reason/optional expiry) or restored; permissions: view/dismiss requires workflow access, push requires manager/admin task permission, and aisle access is enforced.
- Desktop CoPOS Bridge Qt/Tk has a matching **Work Inbox** local preview + JSON/CSV export; CLI `data-quality`.
- Invariant unchanged: Barcode Inventory owns real-world counts; CoPOS has no working inventory (catalog/sales/movement only).

## Shared Mapping Registry (2026-12-31 — latest)

A single shared registry now spans the suite (D1 migration `0025_mapping_registry.sql`, applied in production):
- **Category mapping** (local category → CoPOS code/description/department/flags/margin) is edited in the bridge Export tab and stored centrally, no longer browser-only; legacy local mapping can be migrated from the Registry tab.
- **Aisle/location map** (Barcode Inventory `db_slug` → CoPOS department/location/note/active) feeds the CoPOS item `Location` field on export.
- **PLU alias registry** (`canonical_key ↔ alias_code`, kinds plu/alt_code/upc/gtin/vendor) augments automatic GTIN/PLU matching in Sell-By Risk, Price Sync, Count Reconciliation and bulk/count matching.
- **Field provenance** records where a field value came from (manual entries, count reconciliation applies, price-batch applies).
- Web `/api/mapping-registry` + download/import JSON; desktop bridge Registry tab (Qt/Tk) + `copos_bridge_cli.py registry` use the same schema. Browser cache remains offline fallback. Counts remain reason-gated; Barcode Inventory owns real-world counts.

## Count Reconciliation + Price Sync in CoPOS Bridge (2026-12-31 — latest)

The CoPOS Bridge (desktop Qt/Tk and web `/co-pos/bridge/`) now also has **Counts** and **Price Sync** tabs:
- **Count Reconciliation** pulls the CoPOS simulator count table (`copos_counts`) or an `INYYYYMM.TXT` file, reconciles against Barcode Inventory (checked DB scope) plus Spoilage Tracker shelf/back lots, requires a reason for every variance row before applying, preserves shelf/back split and aligns tracked Spoilage lots (date-preserving) with a backup, and exports `INYYYYMM.TXT` from local inventory back to CoPOS. Web endpoints `GET /api/copos/bridge/counts/source`, `POST /api/copos/bridge/counts/reconcile`, `GET /api/copos/bridge/counts/export` + existing counts apply (now enforces reasons, reconciles Spoilage lots, logs reasons); desktop/CLI `count-reconcile`, `export-counts`.
- **Price Sync / Drift Audit** compares inventory SRP/Cost with CoPOS item pricing and sale windows (matched/clean/mismatch, SRP/cost/missing prices, expired/active sales, local-only/CoPOS-only); web creates a **draft price batch** from CoPOS → inventory differences via the existing staged price-batch workflow and downloads `IPTMP001.TXT` for local → CoPOS differences; desktop pulls prices into local inventory with a backup or exports `IPTMP001.TXT`. Web `GET /api/copos/bridge/price-sync`, `GET /api/copos/bridge/price-sync/export`; desktop/CLI `price-sync`.
- Web tests **183/183**, copos-bridge **82/82** + integration 1 + Qt **46/46**, shell **`spoilage-tracker-shell-v86`**. No D1 migration.

## Daily Close + Sell-By Risk in CoPOS Bridge (2026-12-31 — latest)

The CoPOS Bridge (desktop Qt/Tk and web `/co-pos/bridge/`) now has **Daily Close** and **Sell-By Risk** tabs that connect the three systems:
- **Daily Close** pulls the selected day's net sales from the clean-room CoPOS simulator database (or a 3.21 file), previews/applies the existing idempotent daily movement path (Qty Sold deducted shelf-first then backstock; Qty Spoiled markers/lot reconciliation; Default staging; backups), and shows a **Qty Spoiled reconciliation** against Spoilage Tracker manual throw-aways for the period. Web endpoints `GET /api/copos/bridge/daily-close/source` + existing daily-movement preview/apply; CLI `copos_bridge_cli.py daily-close`.
- **Sell-By Risk** joins CoPOS sales velocity (recent daily movement + 6-month sales), Barcode Inventory on-hand/shelf/back by aisle, and Spoilage Tracker lot expiry/remaining quantities to rank expired, high sell-by risk, overstock/expiring-soon and reorder items with at-risk units and suggested action. Web `GET /api/copos/bridge/sell-by-risk`; CLI `sell-by`.
- Web tests **179/179**, copos-bridge **79/79** + integration 1 + Qt **44/44**, shell **`spoilage-tracker-shell-v84`**. No D1 migration.

## Unknown-product handoff quick add (2026-12-30 — latest)

- **One-step add from the unknown-product dialog:** **Open Barcode Inventory** (`/inventory/?add=UPC` web, `--add-upc` desktop) now opens a minimal quick-add flow instead of the item edit/add dialog: a database dropdown starts at **Select database…** and **Add product** stays disabled until an aisle/database is chosen; clicking it shows a confirmation (`Add product <UPC> to database "<label>"?`, qty 0, no details, online lookup runs automatically); confirming adds the placeholder, queues the online lookup, switches to that database, and leaves you in Barcode Inventory on that database with the new row visible (revealed even while/if not found) so you can see whether it was automatically found.
- **Web:** new `#quickAddModal` in `/inventory/` (`openQuickAddModal`/`submitQuickAdd`); deep-link handling no longer opens `#manualAddModal`; `handleCreateProduct` inserts a queued `inventory_lookup_queue` row when the created product has no title/`lookup_status !== 'found'`; the new row is kept visible via `state.revealUnknown`; existing normal **+ Add product…** manual flow remains for manual adds outside the unknown-product handoff.
- **Desktop:** Qt `QuickAddProductDialog` (database placeholder, disabled Add, yes/no confirm), `quick_add_product_to_label` switches DB, adds qty-0 placeholder, queues lookup and keeps the row visible via `_quick_add_reveal`; legacy Tk Toplevel does the same. Requires `canCreateProducts` + `canWriteInventory` and a writable aisle DB.
- **Tests:** web **168/168**, Tk inventory **185/185**, Qt inventory **199/199**; shell **`spoilage-tracker-shell-v82`** (slim **`groceryslim-shell-v28`**); Worker **`redacted-id`**, `/api/health` 200, live `/inventory/` quickAddModal/quickAddDb/disabled Add and `openQuickAddModal`/`submitQuickAdd` verified; unauth POST `/api/inventory/products` 401; no D1 migration.

## Unknown-product dialog + granular per-user permissions (2026-12-30)

- **Unknown-product scan dialog (web + local):** scanning any UPC absent from the reference databases now opens a dialog with **"This product isn't in the database, please add this item with the Barcode Inventory App. Make sure you're in the right aisle/database when adding new items."** and two buttons: **Open Barcode Inventory** and **Cancel**. Web goes to `/inventory/?add=<UPC>` (inventory deep-link opens the quick-add database chooser); local Qt/Tk use new `inventory_link.py` to launch sibling `barcode-inventory/scanner_app.py --add-upc <UPC>`. The open button is disabled with a note when the account lacks `canCreateProducts`; Cancel closes and returns to scan. Applies to every scan mode; 404 only (offline local-catalog behavior unchanged).
- **Granular permissions system:** migration `0024_user_permissions.sql` (`users.permissions` JSON overrides) applied to production D1 after backing up the users rows to scratch `users-pre-0024.json`. 27-permission catalog with Admin/Manager/Staff/Read-only presets; workflow Users dialog (web form + Qt/Tk UserEditor) has grouped per-user toggles, role-change resets, and a guard keeping at least one active user with `Manage users & permissions`. Server enforces `canCreateProducts`, `canRemoveStock`, `canResetStock`, metadata/measure overrides, price batches/category changes; spoilage desktop guards throw-away with `canRemoveStock`, inventory check/audit with `canResetStock`, write checks via shared presets. Receipt of overrides works through `/api/login`, `/api/session`, and desktop workflow cached identity.
- **Hotfix v81:** live `/inventory/` JavaScript was failing to parse on `v80` from the new qty-minus tooltip ternary (missing closing `)` in `public/inventory/app.js` line ~1138). Fixed, `node --check` passes for every live public/src JS file, Worker redeployed, shell bumped **v81** (slim **v27**), live `/sw.js` v81, live `/inventory/app.js` `node --check` OK, and live `/inventory/` renders the sign-in view cleanly.
- **Tests/deploy:** spoilage Tk **74/74**, spoilage Qt **59/59**, web **167/167** (new `permissions.test.mjs` + dialog/deep-link UI parity tests; slim **119/119**), barcode Tk **180/180**, barcode Qt **198/198**, suiteqt **54/54**, copos-bridge **72/72** + Qt **42/42**, copos-sim **44/44** + Qt **39/39**. Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v81`**, `/api/health` 200, live `/sw.js` v80, live `/spoilage/` includes `unknownProductModal`/`unknownOpenInventoryBtn`/**Open Barcode Inventory**. No production data rows written by these changes (migration only).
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

## Back-stocker web-only third mode (2026-12-29)

- **Third spoilage mode (web only):** `/spoilage/` toolbar adds **Back-stocker** next to Delivery check-in / Inventory check (`#modeBackstockBtn`). It swaps the normal toolbar, filters, dashboard, table and activity log for a stripped, single-purpose panel (`#backstockPanel`) focused on scan → move backstock → shelf.
- **Flow:** scan/enter a UPC (or camera scan) → panel shows **Shelf now** / **Backstock now** / **Total · fixed** tiles and one large numeric input asking **How many did you stock on the shelf?** (`#bsMoveInput`). Enter the units put out on the shelf (1–Backstock available); the preview shows Shelf and Backstock before → after, the total never changes, and Save (full-width blue **Stock N on shelf**) posts `POST /api/expirations/backstock-move` with `move: N` (`handleBackstockMove`), which moves units FEFO by expiration date from backstock lots to shelf lots (whole lot switches location; partial lot splits preserving note/source/entry_mode/thrown_away), records undoable history (`backstock-move`) and activity. **Barcode Inventory numbers (`shelf_stock`, `back_stock`, `quantity_on_hand`) are never changed or synced in this mode**; the spoilage total stays identical and no offline queue is used (needs a connection like Inventory check). Header chrome collapses in the mode; the 390px phone layout fits scan, tiles, the question input and the full-width blue **Stock N on shelf** button with no horizontal overflow.
- **API/undo:** `POST /api/expirations/backstock-move` (`canWriteSpoilage`; idempotent `op_id`; accepts `shelf`, `backstock`, or `move`; optional `base_shelf`/`base_backstock` 409 checks; returns `moved`, `shelf`, `backstock`, `total`, `moved_lots`, `inventory_changed:false`, updated `entries`); `POST /api/spoilage/undo` restores back-stocker moves (`undo-backstock-move`) without syncing inventory.
- **Tests/deploy:** web **159/159** (2 `stock-parity` API/undo tests + 1 UI parity test), `node --check` clean. Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v77`**; live `/api/health` 200, live `/sw.js` v77, `/spoilage/` has `modeBackstockBtn`/`backstockPanel`/`bsMoveInput` (placeholder `Units`)/`bsSaveBtn` and the label **How many did you stock on the shelf?**; browser-verified with a mocked API at 390px and 1280px (scan → enter 6 → preview Shelf 0 → 6 · Backstock 18 → 12 → **Stock 6 on shelf** → Shelf 6 · Backstock 12 · Total 18 unchanged; zero inventory-endpoint calls; zero overflow; mode switch restores normal UI). No D1 migration; no production rows written.

## Mobile inventory-check action row + spoilage mode toggle buttons (2026-12-28)

- **Inventory check steps (mobile ≤700px):** the total step shows **Back** (left) + **Cancel check** (right) on the top row and the full-width blue **Continue** button below; the lots step shows **Remove last** (left) + **Cancel check** (right) on the top row and the full-width blue **Add lot** button below. The footer Cancel check is hidden on those mobile steps (`#checkModal[data-step]`) so exactly one Cancel check is visible per step; desktop hides the inline mobile cancels (`.check-inline-cancel`) and keeps the single footer Cancel check.
- **Mode control:** the spoilage toolbar mode toggle is again two buttons — **Delivery check-in** / **Inventory check** (`#modeDeliveryBtn` / `#modeInventoryBtn`, active button accented, disabled for read-only roles) instead of the `<select>` dropdown.
- **Verified/deploy:** web tests **156/156**, `node --check` clean. Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v73`**; live `/api/health` 200, live `/sw.js` v73 (cache-busted), `/spoilage/` has `modeDeliveryBtn`/`modeInventoryBtn` and no `modeSelect`, has `checkCancelLotsBtn` + `check-footer-cancel`; mobile 390px geometry verified (total: Back/Cancel y=446, Continue y=496 w=312; lots: Remove last/Cancel y=495, Add lot y=545 w=312; 1 visible Cancel check each; desktop 1280: footer Cancel only). No D1 migration; no production rows written.

## Local↔web UI & feature parity wave (2026-12-28)

- **Barcode Inventory web parity:** `/inventory/` now exposes bulk category editing directly in the toolbar/search area — a **Category:** dropdown plus **Bulk ▾ → Set category ▾** list that applies the chosen category to every selected product through the normal PATCH/CAS path (including offline queueing). Added **+ Add product…** manual-add modal matching desktop `ManualAddDialog`, backed by new `POST /api/inventory/products` (`handleCreateProduct`); **Tools ▾ → Populate from CoPOS…** now sits under Tools exactly like desktop; menus follow desktop order **Databases ▾ / Sync ▾ / Product ▾ / Tools ▾ / Categories ▾ / Audit ▾**; Product has **+1 Qty / −1 Qty** (desktop Qt also gained those two actions); Audit has **Reset audit marks**. Web keeps platform-specific column resize/hide and mobile layouts.
- **Spoilage web parity:** Data menu ordering matches desktop (`Sync now`, `↻ Reload`, separator, `Expiring report…`, exports); hidden **Show thrown away (N)** count uses grouped entries; mobile remains intentionally different.
- **CoPOS Bridge web parity:** labels/controls aligned with desktop — **Preview import**, **Apply daily movement**, **Generate CoPOS files…**, **Save ZIP…**, **Create new items** (unchecked by default, same meaning as desktop), **Overwrite existing fields**, **Databases to match/update (import scope)**, **Target database for new items**, plus **Auto-map new** and **Edit selected mapping…** (inline edits remain available).
- **CoPOS Simulator web parity:** added missing desktop screens/capabilities — reports **3.4 Movement**, **3.7 Returns**, **8.10.7 Missing Cost**, **8.10.2 On Sale**; exports **MOVEMENT.TXT** and **TLOG (txMMDDYY.txt)**; imports for **SA######.TXT sale files** and **location files**; **4.1.1 merge items**, **4.2 merge categories**, **6.9 replace text**, **8.9 price/sale file processing**; **9.8.1 JSON backup download**, **9.8.3 disk usage**, **9.10.6 item count**, **10.9 department list**; desktop-congruent main/submenu labels and informational scope pages (menus 2/5/7, 4.7, 6.10). Platform differences: cloud backup is a JSON snapshot rather than SQLite; movement/TLOG remain export/report outputs (not import files, same as desktop).
- **Verified/deploy:** web tests **155/155** (new `tests/copos-sim-parity.test.mjs`), upstream inventory Qt **194/194**, staging inventory **194/194**, `node --check` clean. Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v71`** (slim **`groceryslim-shell-v20`**); live `/api/health` 200, live `/sw.js` v71, `/inventory/` has `bulkCategorySelect`/`manualAddBtn`/`resetAuditBtn`, `/co-pos/sim/app.js` has merge/replace/TLOG/department/backup markers, `/co-pos/bridge/` has new labels, unauth `POST /api/inventory/products`, `GET /api/copos/sim/backup` and `POST /api/copos/sim/merge/items` return 401. No D1 migration; no production rows written.

## PLU reference prefix cross-check across CoPOS imports (2026-12-28)

- **PLU linking rule:** zero-padded local UPCs (5+ leading zeros) with a scale-style trailing digit now resolve their CoPOS PLU by dropping that final digit from significant 4-, 6- or 8-digit forms: `000000800235 → 80023`, `000000506670 → 50667` (examples verified live against `copos-tracker-db` + cloud inventory); last-3–6-digit/full-stripped candidates remain. Shared helpers live in `copos-bridge/normalize.py` and `spoilage-tracker/web/public/co-pos/lib/format.js`.
- **Every CoPOS import path:** **Populate from CoPOS** (desktop Qt/Tk + web `/inventory/`, dialog note **Matched via PLU cross-check (CoPOS PLU N)**, `match_method: "plu_suffix"`), bulk item imports, counts compare/apply, daily movement preview/apply (matched PLU sales update the padded local UPC and do not create Default rows), Amend CoPOS DB and simulator lookup all use the same rule; incomplete/not-found local rows only for automatic bulk/counts/movement matching, ambiguous collisions skipped.
- **Deployed/verified:** Worker **`redacted-id`**, shell **`spoilage-tracker-shell-v69`** (slim **`groceryslim-shell-v18`**); live `/api/health` 200, `/co-pos/lib/format.js` contains `80023`, `/inventory/copos-populate.js` has PLU cross-check label, authenticated lookup and daily preview verified read-only, no production rows written. Tests: web **151/151**, copos-bridge **68/68** (+ integration 1 = 69), copos-sim **43/43**, bridge Qt **42/42**.

## Trash can and hidden thrown-away filter (2026-12-28)

- **14-day Trash:** deleting an entry stores a snapshot locally in a `trash`
  table (auto-created) and on the web as a soft-deleted D1 row with
  `deleted_at` (migration `web/migrations/0023_trash_retention.sql`). Trash
  dialogs (Qt/Tk `TrashDialog`) and the web `#trashModal` list deleted entries
  newest first with deletion time, days left, product, UPC, expiration and
  units; **Restore** re-inserts/reactivates the entry and removes the matching
  snapshot. Entries older than 14 days are purged automatically on app
  open/list, Trash open, web list/restore and sync. Explicit deletes carry
  `deleted_at`; inventory-check/audit stock lot replacements are not Trash.
- **Cross-device sync:** desktop↔D1 sync sends `deleted_at` only for
  explicit-delete tombstones; a cloud tombstone with `deleted_at` moves a
  desktop's local row into its Trash, and restoring locally sets
  `cloud_restore_pending` / `restore: true` so the next sync revives the cloud
  row. Undo of a delete clears the matching Trash snapshot.
- **Hidden thrown-away filter:** fully thrown-away groups are hidden by default
  on Qt, legacy Tk and web `/spoilage/`; a `Thrown away (N)` chip (plus a
  synchronized **Show thrown away (N)** Qt action) isolates only them and
  persists with the other quick filters. Counts update after source/search
  filtering.
- **Tests:** spoilage Tk **72/72**, spoilage Qt **59/59**, web **147/147**
  (new Trash lifecycle/sync tests in `tests/stock-parity.test.mjs` and UI
  parity markers). Live deploy 2026-12-28: Worker
  **`redacted-id`**, shell
  **`spoilage-tracker-shell-v67`** (slim shell **`groceryslim-shell-v16`**);
  D1 migration `0023_trash_retention.sql` applied after pre-migration export
  `pre-0023-trash-retention.sql`; `GET /api/expirations/trash` returns
  `{"retention_days":14,"purged":0,"entries":[]}` and unauthorized restore
  returns 401. No production rows were created by the feature deploy.

**Daily thrown-away markers (CoPOS Bridge daily movement):** the CoPOS Bridge
imports the POS Option 3.21 daily sales/movement report and records each
item's `Qty Spoiled` as a zero-remaining thrown-away entry (`entry_mode='spoilage'`,
dated to the report's Thru Date, note `CoPOS daily movement spoilage · …`). These
informational entries stay visible in the spoilage list (including unmatched
deli/service items) and are excluded from stock totals/allocation, so inventory
checks, audit stock, undo and inventory overrides never allocate stock to them;
tracked expiry-date lots still reconcile to the new inventory stock totals.

**Movement preview + negative inventory exposure:** the bridge previews the
report before import with a **top-10 products** breakdown (`Movement preview —
top 10 products` on desktop Qt/Tk, `#dailyTopWrap` on web `/co-pos/bridge/`,
CLI top-10 output; daily reports rank by `Qty Sold`, legacy movement reports by
6-month units). Matched stock deductions are no longer clamped at zero, so sold
+ spoiled above on-hand writes a negative quantity into Barcode Inventory
(shelf = negative total, back = 0); the inventory apps surface **Negative (N)**
rows in red and let staff edit/bulk-set signed quantities to correct bad
movement numbers. Spoilage lots still clamp at zero and remain with the
informational thrown-away markers.

**Merged shelf/backstock listing + Details + shared notes.** Shelf and backstock
lots for the same product and expiration date are shown as **one listing row**
(Stock column shows remaining units, Shelf / Back column shows `S n · B n`);
multiple entries only appear when the same product has **different expiration
dates**. Select a row and press **Details…** (or double-click) to see every
shelf/backstock lot for that date, edit/throw away/delete individual lots, and
edit a **shared note** (shown on the row and synced to D1) to tell other
workers or managers what action is needed. Single-click selection updates the
row highlight in place (desktop web double-click also works). Desktop
edits/throws/deletes on a merged multi-lot row open Details so the right lot
can be chosen; the CLI `--list` prints grouped rows with `S n B n` and notes.

**Admin-only Audit stock…** is a quick recount path for admins (no inventory
check wizard): select a row, enter the new shelf and backstock counts, and
save. It replaces that product/date's lots, keeps the shared note, mirrors
Barcode Inventory shelf/backstock/total stock, logs an `audit-stock` history
entry and is undoable. Non-admin accounts see the button disabled and the web
endpoint rejects them with 403.

Each entry goes into a spoilage store and shows up in an **expiration status
list** (Expired / Today / Tomorrow / In N days). Spoilage is an extension of
the scanner inventory: every stock-changing operation (delivery check-in,
inventory check, edit, thrown-away mark, delete, undo and desktop cloud sync)
mirrors the resulting remaining shelf/backstock/total units onto the matching
Barcode Inventory product so **both inventories stay in absolute parity**.
The **expiring report** covers the coming week (7 days: today + next 6) and
flags large quantities expiring in 3-4 days so a sale can be planned; the
daily email is the same week report in plain text + color-coded HTML.

## PySide6 desktop UI (default)

`spoilage_app.py` launches the PySide6 (Qt 6 Widgets) port in `spoilage_qt/`
by default. The data/logic modules (`spoilage_db.py`, `inventory_parity.py`,
`spoilage_mail.py`, `spoilage_sync.py`, `workflow_client.py`) are reused
unchanged; `spoilage_qt/` only replaces the UI layer and shares the vendored
`suiteqt/` framework with the other Grocery Suite desktop apps.

- **Full desktop parity**: merged shelf/backstock listing, delivery check-in,
  inventory-check wizard with final confirmation and deep-link prefill,
  throw-away/edit/delete/details-per-lot + shared notes, admin-only Audit
  stock, undo history, expiring report + CSV/JSON export, absolute stock
  parity mirror, recipients dialog with local config + shared cloud schedule,
  email/sync workers, 15s scheduler (scheduled email + auto/pull sync), final
  shutdown sync, workflow identity/roles/permissions/badge, reference filter,
  search/sort.
- **One-release Tk escape hatch**: `python3 spoilage_app.py --legacy-tk …` or
  `GROCERY_UI=tk python3 spoilage_app.py …` runs the legacy Tk UI; existing
  flags/defaults stay (`--store`, `--reference-dir`, `--inventory-check`,
  `--shelf`, `--backstock`, `--total`; defaults `spoilage.db`,
  `spoilage-mail.json`, `spoilage-sync.json`, `workflow-session.json` next to
  the scripts and the sibling `barcode-inventory/databases` reference folder).
  The Qt CLI adds `--no-parity`, `--shot`, `--mail-config`, `--sync-config`,
  `--workflow-session`. If PySide6 cannot be imported the launcher warns and
  falls back to Tk.
- **Layout**: `spoilage_qt/` (UI package + `tests/`), `suiteqt/` shared
  framework (+ `suiteqt/tests/`: framework, workflow UI, cross-app integration
  that skips CoPOS scenarios when those sibling repos are absent),
  `prepare_demo.py` (optional SQLite-backup demo copies into git-ignored
  `data/`; never run automatically; demo lot seeding only via that helper —
  normal launches use the real/configured store).
- **Table UX**: right-clicking a row opens copy actions plus **Details…**,
  **Edit entry…**, **Thrown away…**, **Delete entry…**, and Export selected
  CSV/JSON (the clicked row is selected first; multi-row ExtendedSelection
  with Ctrl/Shift-click works for **Throw away selected**, **Delete selected**
  and **Export selected**); **Send email** prompts for confirmation with the
  recipient list before sending; the sticky first-column overlay only
  activates after horizontal scrolling (no header/selection seam at offset 0).
- **Compact toolbar + bulk actions (#11/#16a)**: toolbar buttons are grouped
  into **Entries ▾** (Details/Edit entry/Thrown away/Delete/Audit stock/Undo
  changes), **Email ▾** (Send email/Email recipients), **Data ▾** (Sync now/
  Reload/Expiring report/Export CSV-JSON/Export selected), plus **Columns ▾**.
  Multi-select rows support bulk throw-away (marks every remaining unit for
  each selected entry with one confirmation and stock parity sync), bulk
  delete, and export selected CSV/JSON.
- **Expiration dashboard cards (#14)**: painted `SpoilageDashboard` above the
  table shows the next 7 days as a unit-count bar sparkline (red/orange/yellow/
  green by expiry level), a red-flag concentration card (3–4-day flagged items
  + units), and a waste trend card (thrown-away units last 7 days vs prior 7
  days). Local-only QPainter data; click a day bar to filter the list to that
  expiration date (click again to clear), click the red-flag card to filter
  flagged UPCs, or use Clear filters; the active filter is shown next to the
  chips.
- **Settings + dark theme (#20)**: Help → Settings… (or `Ctrl+,`) opens the
  shared `SettingsDialog`: theme light/dark/system, table font size, default
  aisle/source, auto-refresh interval, confirm-before-delete, auto-sync and
  scheduled-email toggles. Saved in QSettings `settings/*`; auto-sync and
  scheduled-email checks short-circuit when toggled off, and the
  confirm-before-delete pref bypasses delete/throw-away prompts.
- **Compact header + collapsible log + dark contrast**: the header mirrors
  Barcode Inventory — title + subtitle share one row, workflow badge/button on
  the right, and the stats pill + red-flag alert share a second strip; outer
  margins/spacing are tighter (dashboard cards wrap their captions so nothing
  truncates). The Activity Log has **Hide log / Show log** (persisted under
  `ui/spoilage/log_collapsed`), freeing table space. Dark palette secondary/
  disabled text is brighter, expiry Status pills and row levels swap in place
  when the theme changes (`register_theme_variants`), and dialogs (note/undo/
  report status labels) use theme colors instead of hardcoded light greys.
- **Table UX**: expiry Status pill column (`Expired Nd` / `Today` /
  `Tomorrow` / `In 2 days` / later levels) with **Columns ▾** show/hide +
  drag reorder + reset (QSettings), sticky Status column, Ctrl+C + context
  menu copy (Copy UPC / row TSV / selection TSV), non-blocking toasts, and
  consistent Interactive resizing for every heading (no Stretch column).
- **Workflow polish (Qt-native)**: QSettings window geometry/state, last
  search/source/sort and quick filters; quick-filter chips (`Expiring ≤3d`,
  `Expired`, `Backstock only`, `Shelf only`) + visible match counts; keyboard
  shortcuts (`Ctrl+F`, `Esc`, `F5`, `F2`, `Delete`, `Ctrl+Z`, `Ctrl+E`) with
  Help→Keyboard shortcuts; unsaved-change guards on expiry/audit/throw-away
  dialogs; Help→Health & diagnostics local report with Copy.
- **Parity fixes**: startup no longer quits after 3 minutes (screenshot-only
  safety timer); audit-override deep links work even with a read-only /
  last-known identity; Enter on the Inventory check location page does
  nothing; export checks for rows before opening a save dialog; Audit stock
  spin boxes accept the full quantity range; report recipients copy mentions
  the cloud Worker schedule; removed the stale prototype title/docstring and
  dead stub.
- **System-following typography**: `suiteqt/theme.py` reads the desktop's
  font family, point size and GNOME `text-scaling-factor` (e.g. 85%) from
  `gsettings` and derives all QSS/inline sizes from that effective base size,
  matching the system UI; light/dark/system palettes share the QSS builder and
  swap `PAL`, expiry level colors and badge colors in place. Overrides for
  tests/screenshots: `SUITEQT_UI_FONT`, `SUITEQT_MONO_FONT`,
  `SUITEQT_FONT_PT`, `SUITEQT_FONT_SCALE` (and `SUITEQT_DISABLE_SYSTEM_FONT=1`).
- **Tests**: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s
  spoilage_qt/tests` (**59/59**) and `QT_QPA_PLATFORM=offscreen python3 -m
  unittest discover -s suiteqt/tests` (**54/54**). Needs PySide6. The
  existing `test_spoilage.py` (**72/72**, `xvfb-run -a python3 -m unittest
  test_spoilage -q`) keeps guarding the data layer and legacy Tk UI.
- **Packaging**: Linux `.deb` adds the PySide6 runtime (`python3-pyside6.*`
  packages or vendored `PySide6-Essentials` + xcb/EGL system libraries);
  Windows builds use PyInstaller onedir + per-user Inno Setup on a Windows CI
  runner (no cross-compile).

## Current status (2026-12-23)

- Cloudflare Worker + D1 `spoilage-tracker-db` (migrations `0001`–`0017` applied, latest `0017_manually_populated.sql`; `0019_spoilage_entry_notes.sql` adds the `note` column and `0020_report_schedule.sql` adds `report_settings`, both applied via `d1 execute`); CoPOS uses a separate D1 `copos-tracker-db` (deployment IDs and store counts are omitted from this repo's docs).
- Tests: web `npm test` **112/112**; desktop `test_spoilage` **57/57**; `barcode-inventory` **171/171**; `copos-bridge` **55/55** (+1 integration = 56 total); `copos-sim` **42/42**.
- Latest web/desktop changes: **Web GUI audit fixes + parity refresh** (full desktop-browser GUI pass over production fixed two `/inventory/` UI bugs: adding a category now refreshes inline row category selects immediately, and bulk **Move to** now updates source/destination database unit totals immediately; a regression test was added, three stale cloud stock-parity rows were corrected to 0 to match local, production test artifacts were removed, and the private snapshot was refreshed; copos-bridge tests now close SQLite connections cleanly; web tests **112/112**; Worker `redacted-id`, shell v53; production 24 databases / 5,095 active products / 5,327 units), **Report email recipients + schedule reliability** (shared D1 `report_recipients` list now sends every saved address on both scheduled runs and manual **Send email**; every address on the list gets daily and manual messages, with fallback to `DAILY_EMAIL_TO` only when the saved list is empty. The recipient dialog now has **Send time** (24h, store time) and **Frequency** — 2x a day, 1x a day, 1x 3 days, 1x week. D1 `report_settings` stores the schedule and `last_sent_at`/`last_sent_date`; the Worker's native Cloudflare cron trigger `*/15 * * * *` calls `scheduled()`, which checks the saved schedule due gate; the GitHub workflow is an hourly backup + manual dispatch with force. Desktop `RecipientsDialog` edits local recipients/time/frequency and syncs the shared cloud list + schedule when cloud sync is connected; desktop manual SMTP sends refresh the cloud effective list and mark the shared schedule; desktop local auto-check skips while cloud sync is connected to avoid duplicates, and offline desktop/CLI honor the selected frequency. Web Worker `redacted-id`, shell v53; shared list currently 4 recipients at 04:00 daily; manual send verified delivered), **merged shelf/backstock listing + Details + shared entry notes + admin-only Audit stock recount** (same product+date shelf/back lots combine into one row showing `S n · B n` and a note; multiple rows only for different date lots; Details… lists both locations with per-lot edit/throw/delete and shared note save; double-click works on desktop web too because row selection now updates in place instead of rebuilding the table; admin Audit stock replaces date lots without the wizard, preserves notes, mirrors Barcode Inventory and is undoable; CLI grouped list), **CoPOS Bridge Amend CoPOS DB tab** (web third tab: permanent cloud `copos_items` updates from ITEMS/XLSX, IPTMP pricing, movement and sale files; preview old→new, field groups, blank protection, ack + confirm, automatic cloud backup in `copos-tracker-db` migration `0018_copos_amend_backups.sql`, backups list + admin restore; desktop peer tab with local BackupLedger auto-backup/restore; shell v49), **Barcode Inventory audit inventory override dialog + Spoilage check deep link** (`/api/spoilage/stock?upc=…` dated stock lookup, `/spoilage/?inventory_check=…` prefilled inventory-check deep link and desktop `--inventory-check/--shelf/--backstock/--total` args), **inventory-check confirm dialog + absolute Barcode Inventory stock parity**, multi-user workflow (Finished tasks, Aisle reset label, Inbox read/clear fixes), price batches with auto-detect aisle add-line, category parity/approval layer + responsive audit modal (web/desktop parity), inventory table SRP/Cost/Vendor compact fixed columns and wider layout, CoPOS Bridge scope-driven target + Write selected databases + Deselect all + single-target source bar + new-item safety defaults/confirmation.

## Features

- **Desktop spoilage log** — scan-to-log expiration dates and incoming stock with delivery and inventory-check modes, including the final **“Confirm this is all the stock”** step before an inventory check saves.
- **Merged shelf/backstock listing + Details + shared notes** — same product and expiration date lots combine into one row (Stock remaining; Shelf / Back `S n · B n`); multiple rows only for distinct date lots. Details… lists every shelf and backstock lot, allows per-lot Edit / Throw away / Delete, and edits a shared up-to-1000-character note shown on the row to flag action needed for workers/managers. Notes are saved to every lot in the date group, sync desktop↔D1, appear in exports/search/CLI list and are preserved by inventory checks and stock audits.
- **Admin-only Audit stock…** — quick shelf/backstock recount without the wizard: admin selects a listing row, enters new shelf and backstock totals, and saves. Replaces that date's lots, preserves the shared note, mirrors Barcode Inventory shelf/backstock/total stock, logs `audit-stock` edit history and supports Undo. Permission `canAuditStock` is admin-only in web/desktop UI and enforced server-side (`POST /api/expirations/audit-stock` returns 403 for non-admins).
- **Cloud CoPOS database amendment** — `/co-pos/bridge/` has a third **Amend CoPOS DB** tab that permanently applies CoPOS export files (items/XLSX, IPTMP pricing, movement report, sale file) to `COPOS_DB` (`copos-tracker-db`) with a preview of old → new values, field-group selection, blank-value protection, acknowledgement + confirmation, automatic pre-write cloud backup/restore, and matching desktop `copos-bridge` parity (automatic BackupLedger snapshot + Backups restore).
- **Barcode Inventory audit override updates Spoilage Tracker stock** — Barcode Inventory's Audit inventory **Override stock count** now saves and automatically reconciles Spoilage Tracker lots to the same shelf/backstock/total (existing expiry dates/notes kept; decreases consume earliest-expiring lots first, increases extend the latest lot or create one from the newest date, and untracked UPCs get placeholder lots dated `9999-12-31` with a verify-expiry note when the override targets them). The local desktop audit override also closes without an extra prompt once the spoilage store updates, schedules a background D1 sync (`skip_inventory_mirror` so inventory is not written twice), and keeps the web `GET /api/spoilage/stock?upc=…` + **Spoilage check** deep-link fallback only when the spoilage store is unavailable/unwritable. Barcode Inventory scans, qty +/−, edits, bulk quantity, Live Mode scans, undo, manual add and CoPOS populate changes mirror tracked spoilage UPCs too; the web Worker's `reconcileSpoilageStockFromInventory` mirrors browser-session inventory changes/audit overrides into D1 `expirations`.
- **Barcode Inventory absolute stock parity (both directions)** — Spoilage Tracker is an extension of the barcode scanner inventory. Confirmed inventory checks replace the location's lots, then set the matching Barcode Inventory product to the exact same shelf stock, backstock and total quantity on hand (`shelf_stock`, `back_stock`, `quantity_on_hand`). Delivery check-ins, edits, thrown-away marks, deletes, undos and desktop cloud syncs mirror the resulting remaining totals too. On desktop this writes the matching local `barcode-inventory/databases/<aisle>.db` product row directly and lets the next spoilage cloud sync update D1; on web the Worker updates `inventory_products` in D1 with optimistic revision CAS and per-field metadata. In reverse, Barcode Inventory overrides/quantity changes now reconcile Spoilage Tracker lots: local desktop `SpoilageStore.apply_inventory_override` (invoked by `spoilage_bridge` from scans, qty +/−, edits, bulk quantity and Audit inventory override) adjusts dated lots while preserving expiry dates/notes (FIFO reductions, latest-lot increases, placeholder `9999-12-31` lots for untracked audit overrides), and web `src/stock_parity.js#reconcileSpoilageStockFromInventory` does the same in D1 for browser sessions. If the inventory row is missing/deleted the check still reports it clearly instead of silently claiming parity.
- **Undo changes…** — per-user query window listing the last 10 spoilage edits with multi-select undo (newest-first for selected entries; delivery adds, edits, thrown-away marks, deletes, inventory checks); older undos refuse when a newer edit changed the same fields, and restored entries sync back to D1.
- **All databases view (inventory)** — desktop and web Database selectors include a read-only combined view of every aisle database with a Database column, combined stats, search, sort and export.
- **Inventory data quality + enrichment preview** — desktop and web `/inventory/` report duplicate UPCs across aisles, missing vendor/cost/category, and GS1 check-digit/length issues; guided actions preview filling only empty fields from a keeper/cross-aisle/external lookup source (choose source, fields and database scope per batch), move duplicate rows to another aisle, and explicitly remove a duplicate with confirmation + Undo history (never auto-delete). Existing values are never overwritten.
- **Category parity & change approval (web header Categories + desktop Workflow… → Categories…)** — audit category labels used by active products vs the registry (missing/unused/similar-name warnings; similar-name review uses normalized-equal or single-letter variants), preview a merge/rename (old category → existing/new target, affected products/databases, registry effects), submit a pending request, admin approve & apply across ALL active aisles + repair `inventory_categories`, or reject with products untouched. Web audit uses a dedicated responsive modal layout (max 1080px, stacked sections, CSS-grid form fields, wrapping aisle chips and fixed-layout table with preserved form state). Web header **Categories** modal and desktop **Workflow… → Categories…** window both provide audit, preview, submit, and admin Approve & apply / Reject (manager submit only). For example, a merge request such as `Bakery & Bread → Bread` can be approved by an admin and applied to the affected cloud products, after which the old registry label is soft-deleted. Desktop-only local category changes can still be reconciled via a new request + desktop Sync Data pull.
- **Price batches (shared web + desktop)** — manager/admin **Price batches** workbench stages SRP/Cost changes per aisle product (UPC) with new/base/previous values, draft editing, admin approval, optional effective date → scheduled auto-apply when due (plus manual apply), rollback skipping products changed since apply, and audit attribution. Entirely catalog-based for now (no CoPOS writes); designed for later bridge translation. Desktop button lives inside **Workflow…**. Price-batch add-line accepts **Auto-detect aisle (by UPC)** (web default; desktop first option), preserves failed form entries, and wrong-aisle errors name the actual aisle.
- **Multi-user workflow (shared web + desktop)** — roles admin / manager / staff / readonly with per-aisle none/read/write/manage permissions, assignable tasks (counts, markdowns, aisle resets, receiving, custom; statuses open/in progress/blocked/finished; priority, assignee, aisle, optional UPC, due date, description), an explicit **Finished tasks** filter/button (web and desktop) plus All tasks so completed work stays easy to find, notes with `@mentions`, and a shared Inbox for task assignments/updates/mentions/edit conflicts plus relevant activity. Inbox shows unread items by default with a **Show read** toggle; **Mark read / Mark all read** persist, and notifications for tasks marked finished/deleted clear automatically (server excludes them from the Inbox/unread count and marks them read). Optional per-user email notifications via the Worker/Brevo path. Desktop apps get a **Workflow…** window with named-user sign-in cached in git-ignored `workflow-session.json` (mode 0600, passwords never saved; last-known identity offline fallback); web adds header **Inbox / Tasks / Users** with unread badge. Admin-only user/aisle/email editor; manager metadata/delete/task permissions within assigned aisles; staff stock/task/comment actions.
- **Admin-only Access log** — header **Access log** button + modal (web) and **Workflow… → Access log** tab (desktop) for admin accounts only: **site access** entries from `site_access_log` (authenticated page loads logged server-side via Worker `run_worker_first=true`, plus successful sign-ins) merged with the global **change log** from `activity_log` (database edits, tasks, notes/@mentions, imports, price batches, category approvals, user admin, etc.; no-op syncs hidden). Filter All / Site access / Changes + search user/action/target/details; server `GET /api/admin/access-log` requires a signed-in admin session (manager/staff/readonly 403; machine sync token refused). Migration `0016_site_access_log.sql`; desktop shared `workflow_ui.py` + `workflow_client.py` parity; admin UI never renders the button/tab for non-admins.
- **Populate from CoPOS… (targeted UPC parity tool)** — available on desktop `barcode-inventory` (toolbar action) with the same backend/field rules as web `/inventory/`: looks up one selected product or a pasted UPC list read-only in `copos-tracker-db` via `WorkflowClient.copos_lookup` → `POST /api/copos/bridge/lookup` (fallback: read-only local `../copos-sim/copos-sim.db` through `../copos-bridge/translator.py` `lookup_copos_items`, or the dialog's "Use local copos-sim.db copy" checkbox). Preview compares current inventory vs CoPOS for **Title, Brand, Vendor, Category, Size, SRP, Cost, Qty** (Qty unchecked by default), with a per-field include checkbox + mode **Keep existing (default for populated fields) / Fill empty only / Overwrite**; target database defaults to the current aisle and each batch item can be reassigned. Apply goes through existing `_save_product` / inventory PATCH path (per-field `base_fields`, optimistic conflict checks, undo history, activity log, shelf/back split preserved for Qty). Staff role can populate Qty only; missing target rows are not created (add via scan/bridge first); simple quantity/price/category candidate mapping reuses `FIELD_SPECS`/`coposLookupCandidate`/`coposApplyPlan` and no CoPOS writes occur.
- **Manually populated flag (edit dialog only)** — products keep their `lookup_status` (found/not_found) but gain a `manually_populated` flag (D1 migration `0017_manually_populated.sql`; desktop SQLite auto-adds the column). A checkbox in the product edit/details dialog only — web `#pfManuallyPopulated`, desktop `DetailPopover` after Discontinued — marks a product as **Manually populated**, which hides the automatic Found / Not found highlight: web rows lose the yellow `level-notfound` background and show a neutral **Manual** status cell with secondary-color text (for both found and not_found products); the desktop main table has no Lookup column but applies the same pale-yellow `not-found` row tag (`#FFF8E1` / `#5C4A00`) to `not_found` products unless this box is ticked (unchecking restores the highlight); the detail badge shows **✎ Manually populated**. The checkbox saves through the normal PATCH/`update_fields` path (per-field `base_fields` conflict checks, undo history, activity log, cloud sync `edit_product`/pull, exports), preserves `lookup_status` and does not add any table-toggle control; unchecking restores the normal Found / Not found display. Staff/readonly cannot toggle metadata; implemented in web `src/inventory.js`/`src/inventory_products.js`/`src/fields.js`/`src/sync.js`/`public/inventory/app.js` + `index.html` and desktop `inventory_db.py`/`scanner_app.py`/`cloud_agent.py`; tests web `tests/manual-populated.test.mjs` + `tests/fields.test.mjs`, desktop `TestNotFoundHighlight`/`TestManualPopulatedGui`/`TestInventoryDB`/`TestCloudAgent`/`TestUndoHistory` (web 89/89, inventory 165/165).
- **Shared desktop workflow session refresh** — `workflow_ui.WorkflowWindow` now calls `WorkflowClient.restore()` on open/refresh for cached-but-not-yet-signed-in sessions, eliminating the false “offline / sign in required” banner; `workflow_ui.py` and `workflow_client.py` remain byte-identical between apps. Inventory desktop `DetailPopover` paste replaces selected text in Entry/Text fields (Ctrl+V / Shift+Insert / <<Paste>>). Tests inventory 165/165.
- **Thrown-away tracking** — partial or full throws reduce stock/reports, show struck-through rows and remaining units.
- **Expiration status list + 7-day report** with color coding, search, sorting, CSV/JSON export and red-flag notices for large quantities expiring in 3-4 days.
- **Email reports** — color-coded week report, admin-managed recipients and daily automatic sending.
- **CoPOS Bridge new-item safety** — web and desktop both use **Create new items** unchecked by default; ticking it makes **Preview/Apply import** confirm “Are you sure you want to write X new items?” (X = new CoPOS codes × target databases; Cancel writes nothing).
- **CoPOS Bridge item import targeting** — web Import ← CoPOS **Target database for new items** dropdown follows the checked **Databases to match/update (import scope)**: each checked DB individually, **Write selected databases (N)** when >1 are checked (matched rows updated in every checked DB containing the UPC; new items created in each checked DB unless Create new items is off), plus New database label…; **Deselect all databases** clears scope; counts/export share the checked scope. Desktop Import tab has a **Database / source** bar (Folder… / DB file… / Barcode DBs / Reload), defaults to the barcode-inventory databases folder (sim DB only fallback), and shows all aisle scopes/targets.
- **Inventory web table columns** — `/inventory/` shows sortable **SRP, Cost, Vendor** columns compactly at the right of Size (vendor after cost) with fixed compact column widths (Size 92px, SRP/Cost 52px, Vendor 76px; Product takes remaining width); desktop layout up to 1600px, fits 1280/1440 without horizontal scroll; mobile cards keep the 3-row essentials (SRP/Cost/Qty; vendor in mobile Table mode).
- **Resizable inventory table columns (web)** — drag the right edge of any `/inventory/` header (`.col-resizer`, visible accent line on hover) to resize that column; column widths persist per browser in `localStorage` (`inventory_column_widths_v1`) and exact pixel table width keeps all columns stable while Product absorbs compact-column deltas. Double-click a handle to reset that column to its default; header sorting still works (resize clicks are guarded and labels live in `.th-label` so handles survive re-renders). Tested in `tests/inventory-columns.test.mjs` (web **112/112**); production Worker `redacted-id`, shell `spoilage-tracker-shell-v53`.
- **Cloud apps at `store.example.invalid`** — `/spoilage/`, `/inventory/` and the `/co-pos/` area (blue-screen CoPOS simulator + inventory ↔ CoPOS bridge) share one login, D1 database and reference catalogue. The clean CoPOS adapter contract (field mappings, header templates, synthetic fixture packs, reversible pre-write backup/ledger/restore contract) is owned by [`copos-bridge/docs/ADAPTER_CONTRACT.md`](../copos-bridge/docs/ADAPTER_CONTRACT.md) (GitHub: https://github.com/YOUR-ORG/copos-bridge/blob/main/docs/ADAPTER_CONTRACT.md).
- **Inventory product fields** — SRP, Cost, Vendor, Shelf stock, Back stock and a **Discontinued / no longer available** flag (kept in the database for reference; web inventory shows it in product details and as a row badge), with an edit-window recount warning when shelf + back does not equal quantity on hand.
- **Multi-select bulk actions & category management** — desktop and web inventory apply `+1`/`−1` quantity, category changes, discontinued toggles, delete, re-lookup and **Move to:** another aisle database (with optional discontinued status) across selected rows; both have a **Manage categories…** dialog to rename a category across every database or delete it when unused (desktop updates all local DBs and syncs a single category op; web uses admin `PATCH`/`DELETE /api/inventory/categories`).
- **Audit lost tags + Audit product catalog split, two-section Anomalies popup**, plus Audit inventory stock counts.
- **Web/desktop parity** — two-way D1 sync, additive multi-user Sync Data plus admin override sync (local deletes/moves/databases to cloud), 30s auto-refresh, offline PWA caches/outboxes, and Live Mode.
- **Mobile web apps** — camera barcode scanner (video forced inline with overlay controls stacked above it for iPhone/iPad Safari and Android WebViews), compact inventory cards, and a read-only scrollable Table mode with heading sorting.
- **Audit-hardened cloud/desktop I/O** — password-bound session cookies, per-field optimistic concurrency (CAS) retries, formula-neutralized CSV exports, bounded quantities/logins, and role-checked queue drain.

## Detailed features

- **Same scanner UX as barcode-inventory** — HID barcode bursts detected by
  keystroke timing anywhere in the window, or type/paste a UPC/EAN into the
  scan box and press Enter.
- **Reference-product matching** — reads the labeled product databases made
  by the scanner app (one SQLite file per aisle/section). Scanning an item
  only logs it if the UPC/EAN matches an existing product; unknown codes are
  ignored (and noted in the Activity Log) — this app never creates new
  products.
- **Delivery check-in popup** — when the scan matches in Delivery mode, a
  modal "Log expiration" window opens with **Expiration date**, **Stock /
  inventory** (units received), **Location** (Backstock default, or Shelf),
  a **Current stock** summary (total, shelf/backstock split, and resulting
  total after entered units). Save adds the units to stock automatically.
- **Inventory check mode** — select **Inventory check** in the Mode dropdown,
  scan/enter a UPC, choose **Shelf stock** or **Backstock**, enter the total
  units counted, then add expiration date + unit count lots. If the units
  entered are below the total, the date/unit dialog refreshes for another lot;
  when the total is assigned the dialog switches to **“Confirm this is all the
  stock”**, showing the product, location, counted units, lots, old stock on
  record and resulting Barcode Inventory shelf/backstock/total stock. Back
  returns to the lots without saving; refocusing/Enter on Confirm calls the
  atomic replace of that location's old lots with the counted lots (0 total
  also asks for confirmation and clears that location). Confirming also
  updates the matching Barcode Inventory product to the exact same
  shelf/backstock/total stock, and logs the parity stock update. Cancel changes
  nothing and no lots or inventory stock are touched before confirmation.
  **Deep link:** `/spoilage/?inventory_check=<UPC>&shelf=S&backstock=B&total=N`
  opens Inventory check on that product after login/data load, displays a
  Barcode Inventory audit override note, switches the Mode dropdown to
  Inventory check, removes the query string, and prefills Shelf S / Backstock
  B totals when the location is chosen (defaults 0 if absent). The desktop CLI
  accepts `--inventory-check UPC --shelf S --backstock B --total N` and does
  the same on startup.
- **Expiration status list** — shelf and backstock lots for the same product
  and expiration date render as **one merged row** with Status, Expires,
  UPC/EAN, Product, Brand, Category, Stock (total remaining), **Shelf / Back**
  (`S n · B n`), **Note**, Source and Logged columns. Different expiration
  dates remain separate rows. Color codes: **today red, tomorrow orange, in 2
  days yellow** (expired dark red), sorted by expiration date by default, and
  **sortable by any heading** (click for ascending ▲, click again for
  descending ▼). Live search across product/brand/UPC/category/source/note;
  **Reference database** dropdown filters by aisle. A header red-flag notice
  appears when a product has ≥12 units expiring in days 3-4.
- **Details… (merged entry details + shared note)** — toolbar **Details…** or
  double-click opens `EntryDetailsDialog`: product/UPC/date summary, total
  remaining, shelf/backstock splits, and a per-lot list identifying each
  Shelf/Backstock lot, quantity, remaining/thrown units, entry mode and logged
  time. Each lot has **Edit lot… / Throw away… / Delete lot** buttons (honoring
  role permissions and `canDeleteSpoilage`), and the dialog edits the shared
  **Note** (max 1000 characters) shown on the listing row; saving writes that
  note to every lot in the product/date group, logs `note-edit` history and
  supports undo. Web parity: `#detailsModal` in `/spoilage/`.
- **Audit stock… (admin-only quick recount)** — admin-only `canAuditStock`
  toolbar button (also disabled without a selected row) opens
  `StockAuditDialog` prefilled with that date's current shelf/backstock
  totals. Confirming whole-number counts without the inventory-check wizard
  atomically replaces that product/date's lots (zero clears them), preserves
  the shared note, logs `audit-stock` history/undo, and mirrors Barcode
  Inventory shelf/backstock/total (`shelf_stock`, `back_stock`,
  `quantity_on_hand`) on desktop and web; audit recap warns if the Barcode
  Inventory row is missing. Non-admins are blocked in UI and web returns 403.
- **Mark thrown away** — select an entry and press **Thrown away…**; a merged
  multi-lot listing opens Details so a specific lot can be chosen.
- **Undo changes… (per-user recent edits)** — the toolbar has an **Undo
  changes…** button (web: `/spoilage/` toolbar) that opens a query window
  listing the last 10 edits by the signed-in user (desktop: OS login unless
  `SPOILAGE_UNDO_USER`/`INVENTORY_UNDO_USER` overrides it). Select one or more
  rows (Ctrl/Shift-click on desktop, toggle multiple cards on web; applied
  newest-first, stopping at the first conflict with a partial-success report)
  to undo added delivery entries, quantity/date/location/throw edits, deleted
  entries, or inventory-check lot replacements. Undo refuses with a clear
  message if a newer edit changed the same fields/lots (`Undo the newer
  edit(s) first`), and is isolated per user and store/database. Desktop keeps
  history in `edit_history` in `spoilage.db`; deletions queue an explicit
  `restore` flag in the desktop↔D1 sync payload so an undone delete resurrects
  the tombstoned D1 entry (rows awaiting restore are protected from the deleted
  list until acknowledged).
- **Mark thrown away** — select an entry and press **Thrown away…**; a merged
  multi-lot listing opens Details so a specific lot can be chosen. A popup
  asks **How many units were thrown away?** (prefilled with the full entry
  quantity when unmarked, or the current thrown amount when already marked;
  enter 0 to clear the mark). Confirm writes `thrown_away` (cannot exceed the
  entry's units), keeps the row visible with **strikethrough** in the table,
  shows remaining stock as `N (-thrown)` in the desktop Stock column and CLI
  list (and `N (X thrown)` in the web table), and logs the change. Partial throws reduce current
  stock, report quantities and red-flag counts by the thrown units; fully
  thrown entries are excluded from reports/email while remaining struck
  through in the active table. Desktop and web both count thrown units out of
  stock summaries, the delivery popup and inventory checks. The CLI supports
  `throw <id> <units>` (0 clears).
- **Mobile web camera scanner (web-only)** — opening `/spoilage/` or
  `/inventory/` on a phone/tablet (Android/iOS detection, including iPadOS
  desktop-mode) shows a prominent **Scan with camera** button; on desktop the
  button is removed from the DOM entirely. See the mobile scanner section
  below.
- **Edit / delete entries** — double-click a row (or **Edit entry…**) to
  change its expiration date, stock or location in the same popup; **Delete**
  asks for confirmation. Lowering stock below an existing thrown amount is
  rejected.
- **Expiring report** — **Expiring report…** opens a copyable plain-text
  report for the **coming week (7 days: today + next 6)**, including a
  **🚩 RED FLAG — plan a sale** notice for products with a large amount of
  units (default threshold 12, configurable with `SPOILAGE_RED_FLAG_UNITS`)
  expiring in 3-4 days. Also available from the CLI as text or JSON
  (`--report`, `--json`).
- **Export** the current list to CSV or JSON (includes enriched product
  fields + computed `days_until` / `status`).
- **Email reports** — **Send email** sends the coming-week expiring report
  immediately to every recipient on the list (plain text + color-coded HTML
  tables: today red, tomorrow orange, in 2 days yellow, plus a red-flag
  banner). **Email recipients…** (titled **Report email recipients &
  schedule**) edits the running recipient list (`to_addrs` in
  `spoilage-mail.json`), send time (24h store time) and frequency (2x a day,
  1x a day, 1x 3 days, 1x week). When cloud sync is connected the dialog also
  loads/saves the shared D1 list + schedule, desktop manual sends refresh the
  cloud effective list and mark the shared schedule, and the desktop
  auto-check stays out of the way while the Worker cron sends daily mail to
  avoid duplicates. Without cloud sync the desktop app auto-sends on the
  saved schedule while open; frequency also applies to CLI `--daemon`.
  Every listed address receives both scheduled and manual emails.
- **Two-way cloud sync + backup** — entries sync both ways with the D1 cloud
  app via `POST /api/sync/spoilage` (stable `client_key`s, per-field conflict
  checks, tombstones), and the spoilage database, reference snapshot and
  latest reports upload to a private GitHub data repo automatically when
  changes are pending and a connection is available (retries while the app
  stays open) and once more just before the app exits. Stock-changing desktop
  syncs also return the affected UPCs so the local scanner databases mirror
  their stock; the server mirrors changed UPCs onto D1 `inventory_products`.
- **Cloud daily email + admin recipient list + schedule** — the D1-backed
  Worker endpoint (`/api/run-daily-email`, Brevo HTTP API) sends on the saved
  schedule and a native Cloudflare cron trigger (`*/15 * * * *`) checks due
  slots every 15 minutes (no laptop needed); the GitHub Actions workflow is a
  backup trigger (hourly + manual dispatch with force) and falls back to the
  older snapshot SMTP sender only if the D1 endpoint is unavailable or
  unconfigured. The report covers the coming 7 days with color-coded HTML
  tables and red flags. Admins open **Report recipients & schedule** in
  `/spoilage/` (or the desktop dialog) to maintain every recipient on the
  shared D1 running list (`report_recipients`; falls back to `DAILY_EMAIL_TO`
  only when empty) and choose send time + frequency (2x a day, 1x a day, 1x 3
  days, 1x week; D1 `report_settings`); every address receives both scheduled
  and manual **Send email** messages. Brevo domain authentication
  (`store.example.invalid`) is completed in production and the Worker
  `BREVO_API_KEY` secret is installed. Can be triggered manually, including
  dry-run previews and `?force=1`.
- **Separate spoilage store, linked inventory stock** — runtime expiration
  lots live in `spoilage.db` next to the scripts (git-ignored). The store is
  separate, but stock-changing Spoilage operations deliberately mirror their
  shelf/backstock/total stock onto the matching scanner database product
  (`shelf_stock`, `back_stock`, `quantity_on_hand`) so both inventories stay
  in absolute parity; no other scanner product fields are touched.
- **Offline unit tests** for reference loading, date/quantity validation,
  entry CRUD, status calculation, report window and export fields.

## Web interface + cloud apps (Cloudflare Workers + D1) — live

**Live:** https://store.example.invalid (also https://www.store.example.invalid)

One Cloudflare Worker + D1 backend now serves both apps:

**Shared UI parity (2026-12-24):** both web apps mirror the desktop suite with compact title+subtitle headers, a stats pill, and a **Theme: System / Light / Dark** selector (shared light/dark palette in `public/ui.js`); grouped dropdown toolbars (inventory `Databases / Sync / Product / Tools / Categories / Audit`, spoilage `Entries / Email / Data`); quick-filter chips with match counts; selected-row CSV/JSON export; a collapsible bottom **Activity Log** (Show log / Hide log, per app); spoilage **expiration dashboard cards** (next-7-day unit bars, red-flag card, waste trend) that filter the list on click; and Ctrl/Shift-click multi-select rows with bulk **Thrown away selected**, **Delete selected**, and **Export selected**. Service worker shell v54; web tests **119/119**.

- **`/spoilage/`** — Spoilage Tracker web UI: mode toggle (Delivery check-in
  / Inventory check), scanner-burst capture, scan -> reference lookup ->
  delivery popup (date + stock + location + current stock total) or inventory
  check workflow (shelf/backstock -> total units -> date/unit lot loop ->
  **Confirm this is all the stock** review that mirrors stock to Barcode
  Inventory), status
  table with color codes and Location column, 7-day report with red-flag
  notices, export, and admin-only **Report recipients…** / **Send email**
  buttons.
- **`/inventory/`** — Barcode Inventory web UI: labeled databases, scanner ->
  immediate placeholder save + per-database persistent lookup queue ->
  online enrichment + category inference -> quantity, **SRP / Cost / Vendor**
  product fields (main table shows SRP, Cost, Qty; legacy color/currency/
  model/highest-price/manufacturer fields removed), **shelf stock + back
  stock** split with an edit-window recount warning when they do not add up
  to **quantity on hand**, product details editor,
  category presets, inline category dropdown in each table row, **Audit lost
  tags toggle** (unknown UPCs skipped; known catalog items marked seen with no
  qty/lookup change; unscanned existing rows highlight **amber** as missing
  tags), **Audit product catalog toggle** (existing UPCs ignored with no
  qty/lookup change; new UPCs added once and highlighted **green**), an
  **Anomalies** popup split into **Missing tags** and **New items** sections
  with reset-marks, **Audit inventory
  toggle** (per-item units-on-hand popup,
  prefilled absolute stock, Enter or 5-second auto-save, scan next UPC to save
  and advance), **Sync Data modal** (add local new items to cloud, bring cloud
  new items into local, merge both ways additive-only, override cloud with
  local deletes/moves/database changes after bulk reorganizing, or wipe local
  backup and refresh from cloud), multi-select checkboxes + Shift/Ctrl-click range +
  select-all and admin **↻ Re-lookup selected** (bulk sequential re-lookup) /
  bulk Delete selected, database management (new/rename/copy/clear/delete),
  export. On phones the product list uses **compact cards** (essentials in
  three tight rows) with a **Cards / Table** toggle; **Table mode** is a
  read-only horizontally + vertically scrollable table with all columns and
  heading-click sorting only (no row editing, inline selects, checkboxes, or
  toolbar edits). Audit buttons sit on their own row below the database selector; Sync
  Data is on the top toolbar row. Switching/creating databases never drops a
  lookup backlog; audit modes stay active across database switches.
  **Multi-user rule:** the whole system (inventory + spoilage + D1) is meant
  for multiple employees at once; web apps auto-refresh cloud state every 30s
  and cloud scans use atomic upserts/additive sync so concurrent writes do not
  collide or overwrite each other. **Named accounts:** login uses
  username (case-insensitive) + password (case-sensitive); four roles —
  Admin (full read/write/manage/user settings), Manager (metadata edits/deletes,
  task creation/assignment and stock actions within assigned aisles, no DB/
  category/sync/user management), Staff (read + inventory scans/count
  amendments + catalog audit + spoilage check-ins/edits and assigned-task
  completion/notes), Read-only (read/export only; sole write exception is Audit
  catalog mode shelf scans). Admins can restrict any user to selected aisles
  with none/read/write/manage access; see the Multi-user workflow bullet and
  `web/README.md`. New accounts use a temporary password and must set
  their own password at first login; Change password is in the header.
  Product/expiration edits use per-field conflict checks: only changed fields
  are sent with their original values (`base_fields`); edits to different
  fields merge cleanly, while same-field edits show a “This item is being
  edited/added elsewhere” prompt listing each conflicting field (your value,
  their value, editor, time) with **Keep existing data** (default; keeps the
  other device's conflicting field values and still saves your other changes)
  or **Force this add/edit**; activity log records employee + device labels
  and who changed what.
- **`/`** — landing page linking both apps. Both share the same login session,
  database, and reference catalogue (the `reference_products` view reads the
  active inventory databases, so inventory additions are immediately available
  to Spoilage Tracker).

See `web/README.md` for the D1 schema, API endpoints, deploy/seed commands and
the sync design.

**Mobile camera barcode scanning + mobile web redesign (web only):**

- Both web apps detect a mobile browser/system (Android, iPhone/iPad/iPod,
  iPadOS MacIntel + touch, mobile UA/`userAgentData.mobile`) and add
  `is-mobile` to `<html>/<body>`. Only then does the **Scan with camera**
  button (`#cameraScanBtn`) exist; on desktop the app removes it from the DOM
  entirely. Desktop layouts/tools are unchanged.
- Tapping the button opens a shared full-screen overlay (`public/camera-scan.js`
  + `camera-scan.css`) with a live rear-camera preview, centered rounded
  viewfinder + animated scan line, status/last-scan feedback, **Done/Cancel**,
  plus **Light** (torch) and **Flip camera** buttons when the device/browser
  reports support. It asks for camera permission through `getUserMedia` from
  the click gesture (HTTPS required; localhost works for dev). **Every accepted
  barcode scan plays a single short 1760 Hz Web Audio ding (one chime, never a
  double beep) in addition to vibration when supported; the AudioContext is
  created/unlocked synchronously from the camera-button tap so the ding also
  plays on iOS Safari after the async permission prompt. Denied/busy/
  missing/insecure errors show a recovery panel with iPhone/iPad and Android
  permission steps + **Try again**.
- Decoding prefers the browser's native **BarcodeDetector** (Chrome/Edge on
  Android) and falls back to a self-hosted **ZXing-C++ WebAssembly**
  `barcode-detector` ponyfill (`public/vendor/barcode-detector.js` +
  `zxing_reader.wasm`, cached by the service worker) for iOS Safari/Firefox.
  Supported formats: UPC-A, UPC-E, EAN-13, EAN-8, Code 128, Code 39, ITF.
  GS1 zero-prefixed EAN-13 values are normalized to 12-digit UPC-A to match
  the reference databases; only digit codes (6-24 digits) are accepted.
- **Spoilage:** camera mode is single-scan — on a detection the overlay closes
  and the normal reference-lookup flow opens the delivery or inventory-check
  dialog for that product. **Inventory:** camera mode is continuous — scans
  feed the normal scan queue (add/increment, Audit lost tags, Audit product catalog, or Audit inventory
  single-scan popup); the overlay stays open with the last result/qty from the
  app's notice line, increments scan count, and the same barcode is ignored
  while it remains in view (re-accepted only after leaving the frame for
  ~0.9 s) so a stationary item cannot double-increment. Camera scanning uses
  the normal online/offline queue and permissions; no new Worker API/schema
  change was needed.
- **Mobile layout:** compact sticky header with app nav pills and stats,
  scan card with segmented mode toggle, large full-width blue **Scan with
  camera** button, manual input + Enter row, search + mobile sort bar, stacked
  two-column card list instead of the wide table (status/time/product/brand/
  stock/location/source/UPC + inline category select in spoilage/inventory),
  and a fixed bottom action bar with horizontally scrollable thumb-friendly
  actions (desktop still has the toolbar). Inventory cards are compact
  3-row cards showing Status, Product, Brand, Size, Category, Qty, SRP and
  Cost so more products fit on screen; UPC and Last scanned remain visible in
  the mobile **Table** view. Inventory also has a **Cards / Table** toggle in
  the sort row: Table mode shows a read-only scrollable table (horizontal and
  vertical) with every column and heading-click sorting, while hiding row
  editing, inline selects, checkboxes, and add/edit toolbar controls.
  Modals become bottom sheets with
  single-column fields and 16px inputs (prevents iOS zoom); safe-area padding
  for notches/home indicators; login card and audit/DB controls are
  phone-sized. `apple-mobile-web-app-*`/viewport-fit meta tags added.
- Tests/verification: real Chrome/WebKit-pipeline decode of an actual EAN-13
  barcode PNG (normalized to UPC-A `036000291452`) through the WASM fallback
  and through a mocked native `BarcodeDetector`; spoilage delivery modal and
  inventory-check modal opened from camera scans; inventory continuous mode
  incremented quantity once while holding the barcode 2.5 s; permission-denied
  panel + **Try again**; cancel/Done cleanup; desktop screenshot checks show
  the camera button absent and the original table layout intact.

**Offline + local device backups:** both web apps are offline-capable (service
worker shell cache plus `localStorage` state/catalogue snapshots). Offline
writes queue in an outbox with idempotent `op_id`s and sync automatically when
the connection returns. The inventory web app also persists its per-database
lookup backlog in D1 (`inventory_lookup_queue`) and drains it while the page is
open / when it is reopened, matching the desktop scanner's per-database queue.
Pending lookups are also drained when no page is open: the Worker's native
Cloudflare cron trigger runs `scheduled()` every 15 minutes (lookup drain,
due price batches and the report email schedule), and the private data repo's
GitHub Actions workflow remains a backup ping to the protected `/api/run-cron`
endpoint with `CRON_SECRET`. The `spoilage-tracker` desktop app
remains a local-first SQLite copy; the sibling `barcode-inventory` desktop app
now has a background local-mode adapter (`cloud_agent.py`) that pulls the
cloud change feed (`/api/sync/changes`) into its local SQLite databases and
replays local scans/edits/quantity changes/moves/deletes through a persistent
op-id outbox (plus additive push, manual **Sync Data → Override cloud with
local** to push bulk local deletions/moves after reorganizing, and Live Mode). The
daily email workflow now calls the Worker's D1 report endpoint first
(`/api/run-daily-email`) and retains the snapshot SMTP path as a fallback.

## Requirements

- Python **3.10+** (stdlib only: `tkinter`, `sqlite3`, `csv`, `json`, …)
- The scanner app's product databases to use as the reference catalogue
  (e.g. a sibling clone of `barcode-inventory` with its `databases/` folder)
- A display server for the GUI (the CLI runs headless)

## Installation

```bash
git clone https://github.com/YOUR-ORG/barcode-inventory.git
git clone https://github.com/YOUR-ORG/spoilage-tracker.git
cd spoilage-tracker
```

Nothing else to install. Keep the two repos side by side so
`spoilage-tracker` can find `barcode-inventory/databases/` automatically, or
point at the reference folder explicitly:

```bash
python3 spoilage_app.py --reference-dir /path/to/barcode-inventory/databases
# or copy the scanner's product *.db files into ./reference/
# or: export SPOILAGE_REFERENCE_DIR=/path/to/barcode-inventory/databases
```

## Usage

### GUI

```bash
python3 spoilage_app.py
python3 spoilage_app.py --reference-dir ../barcode-inventory/databases
python3 spoilage_app.py --store /path/to/spoilage.db
```

Workflow:

1. Choose a mode: **Delivery check-in** (default) or **Inventory check**.
2. **Scan or type a UPC/EAN** and press Enter (a wireless scanner sends the
   digits + Enter automatically).
3. If the code is **not** in any reference database, the Activity Log notes
   it ("not found in reference databases — no expiration logged") and
   nothing is stored.
4. **Delivery mode —** when the code matches, the **Log expiration** window
   opens automatically:
   - **Expiration date** — `YYYY-MM-DD` accepted (`MM/DD/YYYY`, `M/D/YY`,
     `Dec 25, 2026`, and bare `MM/DD` for the current year also work).
   - **Stock / inventory** — whole number of units received (0 or more).
   - **Location** — Backstock (default) or Shelf.
   - **Current stock** at the bottom shows the total and shelf/backstock split,
     updating with the resulting total as units are typed. Save adds the units
     to stock automatically; **Cancel** / Esc discards.
5. **Inventory check mode —** when the code matches, the **Inventory check**
   window opens: choose **Shelf stock** or **Backstock**, enter the **total
   units counted**, then add an **expiration date + unit count** lot. If the
   count is below the total, the dialog refreshes for another lot (showing
   assigned/remaining and the lots added so far); Save happens automatically
   once all units are assigned and replaces that location's stored lots.
6. Repeat for the delivery/check. To record spoiled units: select a row and
   press **Thrown away…**, enter how many units were thrown away, and confirm —
   the row becomes struck through and stock counts drop by that amount. Double-
   click a row to edit its date/stock/location; select + **Delete** removes it
   (with confirmation).
7. **Expiring report…** shows the plain-text list for the coming 7-day week
   with red-flag notices and a **Copy text** button.
8. **Export ▾** writes CSV or JSON of the currently filtered list; the
   **Reference database** dropdown limits the table (and export) to one aisle
   ("All databases" shows everything).
9. **Send email** sends the report email immediately; **Email recipients…**
   edits the desktop recipient list; **Sync now** uploads the database to the
   cloud data repo. Automatic sends/sync also happen — see below.

Default reference location search order: `$SPOILAGE_REFERENCE_DIR` →
`../barcode-inventory/databases` → `./reference`. Default store:
`spoilage.db` next to the scripts (override with `--store` or
`$SPOILAGE_STORE`).

### CLI

Interactive mode (prompts `UPC>`; a scanner sends the code + Enter):

```bash
python3 spoilage_cli.py [--store PATH] [--reference-dir PATH]
```

At the `UPC>` prompt: enter a code and it matches the reference, then asks
`Expiration date (YYYY-MM-DD):` and `Stock / inventory:`. Commands: `list`,
`report [days]`, `stats`, `search <text>`, `delete <id>`, `export
<file.csv|.json>`, `reference`, `help`, `quit`.

Non-interactive reports and utilities:

```bash
python3 spoilage_cli.py --report                    # coming week (today + 6 days, text)
python3 spoilage_cli.py --report --days 5           # narrower window
python3 spoilage_cli.py --report --json             # JSON rows for email tooling
python3 spoilage_cli.py --list                      # full status list
python3 spoilage_cli.py --list --search milk --source Dairy
python3 spoilage_cli.py --stats
python3 spoilage_cli.py --export spoilage.csv       # or .json
```

## Email reports (button + automatic daily)

Create a git-ignored `spoilage-mail.json` next to the scripts from
`spoilage-mail.example.json` (or set environment variables):

```json
{
  "smtp_host": "smtp.gmail.com",
  "smtp_port": 465,
  "security": "ssl",
  "username": "you@gmail.com",
  "password": "your-16-char-app-password",
  "from_addr": "you@gmail.com",
  "to_addrs": ["you@gmail.com"],
  "daily_time": "07:00",
  "subject_prefix": "Spoilage report"
}
```

- **Gmail:** use an **App Password** (Google Account → Security → 2-Step
  Verification → App passwords), not your normal password. Other providers
  work too (`security`: `ssl` on 465, `starttls` on 587, or `none`).
- Env overrides (used by the cloud workflow too): `SPOILAGE_SMTP_HOST`,
  `SPOILAGE_SMTP_PORT`, `SPOILAGE_SMTP_SECURITY`, `SPOILAGE_SMTP_USER`,
  `SPOILAGE_SMTP_PASS`, `SPOILAGE_EMAIL_FROM`, `SPOILAGE_EMAIL_TO` (comma
  separated), `SPOILAGE_DAILY_TIME` (`HH:MM` 24-hour local time).
- **Manual send:** the GUI **Send email** button, `spoilage_cli.py --email`,
  or the interactive `email` command. **Email recipients…** edits the running
  desktop recipient list (`to_addrs`, written to `spoilage-mail.json`). The
  email has a plain-text body and a color-coded HTML version covering the
  **coming 7-day week** (today red / tomorrow orange / in 2 days yellow) with
  a red-flag banner (subject e.g. `Spoilage report — 2026-12-16 (2 items
  expiring)`).
- **Automatic daily send:** while the GUI is open, a timer checks roughly
  every 15 seconds; once the configured `daily_time` passes (and today's
  email hasn't gone out yet — tracked in the store's `meta`
  `last_daily_email_date`), it sends the report in the background and logs
  the result. If the app is opened later in the day and the email wasn't sent
  today, it catches up and sends immediately. Set `"daily_auto": false` in
  `spoilage-mail.json` to turn the GUI's automatic daily send off while
  keeping the **Send email** button working — do this when the GitHub Actions
  cloud workflow is your daily sender, so you don't get two emails on days
  the laptop is open.
- **CLI daemon (runs without the GUI):**

```bash
python3 spoilage_cli.py --daemon      # stays running, sends daily at daily_time
python3 spoilage_cli.py --email       # send the report now
```

- `spoilage-mail.json` is git-ignored — credentials never go into the repo.

**Troubleshooting Gmail / SMTP errors**

- **`Connection unexpectedly closed` or `SMTP login rejected`:** you're almost
  certainly using your **normal Gmail password** instead of an **App
  Password**. Gmail requires 2-Step Verification + an App Password for SMTP.
  1. Turn on 2-Step Verification (Google Account → Security → 2-Step
     Verification) if it isn't already on.
  2. Create an App Password: Google Account → Security → **App passwords**
     (`https://myaccount.google.com/apppasswords`); name it e.g.
     "Spoilage Tracker". Google shows a **16-character** code (often shown
     as 4 groups of 4 letters). Paste it **without spaces** into
     `spoilage-mail.json`'s `password` field (and into the data repo's
     `SPOILAGE_SMTP_PASS` secret for the cloud workflow).
  3. Check port/security: `465` + `ssl` or `587` + `starttls`.
  4. If you ever typed your normal password somewhere insecure, change your
     Google account password and create a new App Password.
- Scheduled retries after a failure are throttled to once every 5 minutes
  (manual **Send email** still tries immediately) so the log doesn't fill with
  repeats.

### Using a non-Google SMTP relay

The app works with **any standard SMTP server** — the Gmail settings above are
only one option.

**Do you need to buy a domain?** Not for one report email a day:

- **No domain, no extra accounts:** Gmail SMTP + a 16-character **App
  Password** (steps above) is free and reliable — especially when the
  recipient is also a Gmail inbox. That's the simplest path.
- **No domain, avoiding Google SMTP:** **Brevo** and **Mailjet** free plans
  accept signup with an ordinary email address and let you verify a sender
  address (they email you a confirmation link/code). Sending "from" a free
  Gmail/Outlook address through them can be flagged because SPF/DKIM don't
  align with the From domain, so deliverability is less certain — test it.
- **SMTP2GO requires a domain:** signup rejects Gmail/Yahoo addresses
  ("error code 6 — please use an email at your own domain"). Skip it unless
  you buy a domain.
- **Buying a domain** (roughly $10–15/year at Cloudflare Registrar, Porkbun,
  Namecheap, …) is optional, not required today. It lets you fully
  authenticate SPF/DKIM with any relay and use a permanent sender like
  `spoilage@yourdomain`, and it's reusable later for the cloud web
  interface/API or the Android app. Only worth it if you want guaranteed
  third-party-relay deliverability now or a branded address.

| Provider | Signup email | SMTP host / port / security | Credentials | Free tier (Dec 2026) |
|---|---|---|---|---|
| **Gmail SMTP** (no domain needed) | existing Gmail account | `smtp.gmail.com` · `465` + `ssl` (or `587` + `starttls`) | Gmail address + 16-char **App Password** | free |
| **Brevo** | any email | `smtp-relay.brevo.com` · `587` + `starttls` (or `465` + `ssl`) | Brevo login email + SMTP key (SMTP & API → SMTP tab) | 300 emails/day, no card |
| **Mailjet** | any email | `in-v3.mailjet.com` · `587` + `starttls` (or `465` + `ssl`) | API key (username) + API secret | 6,000/month (200/day); verify sender |
| **SMTP2GO** | own/business domain only | `mail.smtp2go.com` · `587` + `starttls` (or `465` + `ssl`) | SMTP username + password from SMTP Users | 1,000/month (200/day) |

For example, a Brevo `spoilage-mail.json` (also
`spoilage-mail.brevo.example.json`):

```json
{
  "smtp_host": "smtp-relay.brevo.com",
  "smtp_port": 587,
  "security": "starttls",
  "username": "you@example.com",
  "password": "your-brevo-smtp-key",
  "from_addr": "your-verified-sender@example.com",
  "to_addrs": ["store@example.com"],
  "daily_time": "07:00",
  "subject_prefix": "Spoilage report"
}
```

- `to_addrs` can still be `store@example.com` — only the **sending relay**
  changes.
- `from_addr` must be a sender address you **verify** in the provider's
  dashboard.
- For the cloud GitHub Actions workflow, put the same values (host/port/
  security/user/pass/from/to) in the data repo secrets — names are unchanged
  (`SPOILAGE_SMTP_HOST`, `SPOILAGE_SMTP_PORT`, `SPOILAGE_SMTP_SECURITY`,
  `SPOILAGE_SMTP_USER`, `SPOILAGE_SMTP_PASS`, `SPOILAGE_EMAIL_FROM`,
  `SPOILAGE_EMAIL_TO`).

## Cloud sync (D1 two-way parity + automatic database backup)

The desktop app keeps its local SQLite store in **two-way sync with the web
app's Cloudflare D1 database** (`POST /api/sync/spoilage`, protected by the
Worker `SYNC_TOKEN`), and then uploads a snapshot backup to the **private**
GitHub data repository (`YOUR-ORG/spoilage-tracker-data`) using the GitHub
Contents API — no git binary needed:

| File | Contents |
|---|---|
| `spoilage.db` | consistent SQLite snapshot (entries + meta + sync columns) |
| `reference.json` | snapshot of the reference product catalogue |
| `report.json` | coming 7-day week expiring rows (today + next 6; export fields incl. `thrown_away` / `remaining_quantity`) |
| `report.txt` | same report as plain text (snapshot SMTP fallback body) |

**How D1 parity works** (so desktop and `/spoilage/` show the same entries,
including thrown-away strikethroughs and remaining stock):

- Each local entry gets a stable `client_key` (`desk-…`; auto-assigned by the
  local DB migration). The Worker matches by `cloud_id` → `client_key` →
  one-time **legacy adoption** (same id + UPC + `recorded_at` for pre-sync
  desktop rows, assigning the desktop key without duplicating).
- Local writes store the last synced field snapshot in `cloud_base_json`.
  Sync sends `base_fields`; only fields changed on the desktop are considered.
  If the web changed the same field too, the **cloud value wins** and the
  conflict is reported in the sync log/response; non-conflicting desktop
  fields merge. Rows without a baseline (first/legacy sync) compare
  `updated_at` and the newer side wins.
- New web entries are pulled into the local SQLite store; web deletions are
  returned as tombstones and remove matching local rows. Local deletes queue a
  tombstone in `sync_deleted` and soft-delete the D1 row on the next sync.
  Desktop edits made while a sync request is in flight are guarded and stay
  dirty for the next sync.
- Touched fields feed the existing per-field metadata (`field_updates`) and
  activity log (`sync-spoilage` summary with actor/device labels from
  `X-Actor`/`X-Device`).

Create a git-ignored `spoilage-sync.json` next to the scripts from
`spoilage-sync.example.json`:

```json
{
  "enabled": true,
  "provider": "github",
  "repo": "YOUR-ORG/spoilage-tracker-data",
  "branch": "main",
  "web_url": "https://store.example.invalid"
}
```

- **Cloud token lookup:** `SPOILAGE_CLOUD_TOKEN` → `SPOILAGE_CLOUD_TOKEN_FILE`
  → `web_token` → `web_token_file` → sibling
  `barcode-inventory/cloud-sync.json` (`url`/`token`/`operator`; the
  production token lives there) → `./cloud-sync.json`. `SPOILAGE_WEB_URL`
  overrides `web_url`. `SPOILAGE_ACTOR` / `SPOILAGE_DEVICE` override the
  activity labels (`actor` / `device` in config also work). The token is
  never printed or written by the app.
- **GitHub backup token lookup:** `SPOILAGE_SYNC_TOKEN` → `GITHUB_TOKEN` →
  `token` in `spoilage-sync.json` → `token_file` → `gh auth token` (if
  you're logged in with the GitHub CLI, nothing else is needed). Env
  overrides: `SPOILAGE_SYNC_ENABLED`, `SPOILAGE_SYNC_REPO`,
  `SPOILAGE_SYNC_BRANCH`, `SPOILAGE_SYNC_TOKEN`, `SPOILAGE_SYNC_TOKEN_FILE`.
- **Automatic when online while the app is open:** every local change bumps
  `dirty` + `revision` in the store's `meta` table. A background tick (15 s)
  runs D1 push+pull when `dirty=1`; when clean it still pulls D1 every ~15 s
  so web/other-device changes (including strikethroughs) appear without a
  restart. A GitHub backup runs after D1 sync when dirty, on manual sync, or
  when D1 returned changes. Failures log once ("will retry automatically
  when online") and retry on later ticks (~5 s for local changes, ~15 s for
  pulls), so reconnection needs no restart. Only if no new local edit
  happened during the request is `dirty` cleared.
- **Automatic before exit:** on window close (or `app.shutdown()`), if local
  changes/tombstones/unsynced rows remain it attempts a final D1 sync + backup
  (up to 8 s) before closing.
- **Manual:** the GUI **Sync now** button, `spoilage_cli.py --sync`, or the
  interactive `sync` command; logs report D1 created/updated/deleted/conflict
  counts and pulled/removed rows, plus backup files/repo/timestamp. `meta`
  records `last_cloud_sync_at` / `last_cloud_sync_result` (last D1 sync) and
  `last_sync_at` / `last_sync_repo` (last GitHub backup).
- **Backup repo** must already exist (create it once; e.g.
  `gh repo create YOUR-ORG/spoilage-tracker-data --private`). If no
  `spoilage-sync.json` exists (or `enabled=false`), cloud sync is off and
  nothing leaves the laptop. D1 sync requires `web_url` plus a token.

## Cloud daily email (D1 report + Brevo HTTP API, Cloudflare cron + GitHub fallback)

The Worker has a native Cloudflare cron trigger (`[triggers] crons =
["*/15 * * * *"]` in `web/wrangler.toml`) that runs `scheduled()` every
15 minutes: it drains the lookup queue, applies due price batches, and checks
the saved report email schedule. The private data repo
`YOUR-ORG/spoilage-tracker-data` also runs
`.github/workflows/daily-email.yml` hourly as a backup trigger and on manual
dispatch (with a `force` input that defaults true); scheduled GitHub runs
call the same schedule-gated endpoint and skip (`sent:false,
skipped:"not_due"`) instead of double-sending. The Worker endpoint:

```bash
curl -X POST -H "Authorization: Bearer $CRON_SECRET" \
  https://store.example.invalid/api/run-daily-email
# preview only (no email): add ?dry=1
# bypass saved schedule/time (manual test): add ?force=1
```

- Worker vars/secrets: `DAILY_EMAIL_FROM` (var, e.g.
  `Spoilage Tracker <spoilage@store.example.invalid>`), `DAILY_EMAIL_TO`
  (secret, fallback recipients when the D1 admin list is empty),
  `BREVO_API_KEY` (secret, Brevo v3 API key `xkeysib-…`; **not** the
  `xsmtpsib-…` SMTP key), `CRON_SECRET` (already set). `GET/POST` requires
  `Authorization: Bearer <CRON_SECRET>`; `?dry=1` returns
  subject/text/HTML/count plus `red_flags` and recipient config without
  sending; `?days=N` overrides the `REPORT_DAYS` window (default `6` = the
  coming 7-day week: today + next 6, `America/New_York`).
- **Recipient running list + schedule (admin-editable):** D1 tables
  `report_recipients` and `report_settings` (migration `0020_report_schedule.sql`;
  default send time `07:00`, frequency `daily`, timezone `STORE_TZ`
  (`America/New_York` in production); stores `last_sent_at`/`last_sent_date`).
  Admins open **Report recipients & schedule** in `/spoilage/` (`GET/PUT/POST
  /api/report/recipients`) and **Send email** (`POST /api/report/send-email`).
  The dialog edits the recipient list (one per line/comma), send time (24h
  store time) and frequency: **2x a day** (chosen time + 12 hours), **1x a
  day**, **1x 3 days**, or **1x week** (interval anchored on the last sent
  local date). GET returns `schedule:{send_time,frequency,frequency_label,timezone,last_sent_at,last_sent_date}`;
  PUT accepts `{emails:[…], send_time:"HH:MM", frequency:"twice_daily"|"daily"|"every_3_days"|"weekly"}`
  and validates everything before replacing the list. Every address on the
  saved list receives both scheduled daily runs and manual **Send email**
  messages; when the saved list is empty the Worker falls back to
  `DAILY_EMAIL_TO`. Recipient/schedule changes, scheduled sends, manual sends
  and desktop `POST /api/report/mark-sent` markers are written to the activity
  log. `POST /api/run-daily-email` checks the schedule due gate before
  sending (unless `?force=1`); a successful send records `last_sent_at` and
  `last_sent_date` so repeated cron pings and manual sends do not duplicate.
  The desktop **Report email recipients & schedule** dialog edits local
  `spoilage-mail.json` (recipients, `daily_time`, `frequency`, `daily_auto`)
  and syncs the same list/schedule to the cloud when cloud sync is connected;
  desktop manual SMTP sends refresh the cloud effective list and mark the
  shared schedule. Desktop `_check_scheduled_email` skips local auto-send while
  cloud sync is connected (Worker cron owns delivery); offline/no-cloud
  desktop auto-check and CLI `--daemon` honor the selected frequency.
  `RED_FLAG_UNITS` (default `12`) controls the 3-4 day red-flag threshold used
  in report/email/UI.
- The email content mirrors the desktop week report: Today/Tomorrow/In N days
  for 7 days, color-coded HTML rows (today `#fee2e2` red, tomorrow `#ffedd5`
  orange, in 2 days `#fef9c3` yellow) with a color key, and a red-flag banner
  for products with ≥ threshold units expiring in 3-4 days; subject
  `<prefix> — <date> (N items expiring)`.
- The workflow tries D1 first; if the endpoint is unavailable or unconfigured
  (for example if `BREVO_API_KEY` is missing), it falls back to the original
  data-repo snapshot + `spoilage_cli.py --email` SMTP path if those secrets
  exist. Dry-run manual trigger: `gh workflow run daily-email.yml -R
  YOUR-ORG/spoilage-tracker-data -f dry_run=true`; real send:
  `gh workflow run daily-email.yml -R YOUR-ORG/spoilage-tracker-data`.
- **Domain authentication (`store.example.invalid` in Brevo):** completed in
  production 2026-12-18. Run `python3 web/scripts/setup_brevo_domain.py` with
  a Brevo API v3 key saved at git-ignored `.brevo-api-key` (or env
  `BREVO_API_KEY`) and a Cloudflare DNS API token (Zone:Read + DNS:Edit for
  this zone) saved at git-ignored `.cloudflare-dns-token` (or env
  `CLOUDFLARE_DNS_TOKEN`). Brevo's current v3 API takes `{"name": domain}` on
  `POST /v3/senders/domains` (not `domain`) and returns dual **CNAME** DKIM
  records (`dkim1Record` at `brevo1._domainkey` → `b1.store.example.invalid.dkim.brevo.com`,
  `dkim2Record` at `brevo2._domainkey` → `b2.store.example.invalid.dkim.brevo.com`,
  plus the classic TXT `dkim_record` fallback); the script publishes those,
  the `brevo-code:…` TXT at the root, DMARC at `_dmarc`
  (`v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com`) and SPF at the root
  (`v=spf1 include:spf.brevo.com ~all`) via Cloudflare DNS, checks DoH
  visibility by record type, then calls Brevo's authenticate endpoint. It
  never prints credentials. **Production status:** DNS records created and
  visible via DoH; Brevo authenticate succeeded (`verified: true`,
  `authenticated: true`, all `dns_status` true); Worker secret
  `BREVO_API_KEY` installed (dry-run `brevo_key_configured: true`); real send
  workflow `50220864664` returned `sent: true` + `messageId`
  `<202612180356.60015671733@smtp-relay.mailin.fr>` and Brevo's event log
  shows it **delivered and opened** for the configured recipient.

**Fallback/desktop SMTP secrets (existing legacy path, never in chat/code):**

```bash
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_SMTP_HOST   --body "smtp.gmail.com"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_SMTP_PORT   --body "465"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_SMTP_SECURITY --body "ssl"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_SMTP_USER   --body "you@gmail.com"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_SMTP_PASS   --body "your-app-password"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_EMAIL_FROM  --body "you@gmail.com"
gh secret set -R YOUR-ORG/spoilage-tracker-data SPOILAGE_EMAIL_TO    --body "you@gmail.com"
```

(Or set them in the repo's Settings → Secrets and variables → Actions.) Until
at least `SPOILAGE_SMTP_HOST` and `SPOILAGE_EMAIL_TO` are set, the workflow
exits cleanly with a "SMTP secrets not configured — skipping" notice instead
of failing.

- **Manual cloud send:** `gh workflow run daily-email.yml -R YOUR-ORG/spoilage-tracker-data`
  and watch it with `gh run list -R YOUR-ORG/spoilage-tracker-data` /
  `gh run view <id> -R YOUR-ORG/spoilage-tracker-data`.
- **Change the schedule:** edit the `cron:` line in
  `.github/workflows/daily-email.yml` (hourly backup; Cloudflare native cron
  every 15 minutes is the primary trigger and reads the saved store-time
  schedule/frequency). GitHub Actions cron can be delayed by load, so it only
  sends when the Worker says the slot is due (`?force=1` for manual dispatch).
  Production manual send via the Worker was verified delivered to both saved
  recipients in Brevo event logs.
- **What triggers the cloud copy being fresh:** the D1 path is always
  current (no desktop upload needed). The fallback snapshot is refreshed by
  the desktop app when changes happen / on exit. If the laptop is off and
  the fallback is active, it sends the last uploaded snapshot.
- GitHub Actions includes 2,000 free minutes/month on private repos. The
  daily email job itself uses only a few seconds per day; the
  `lookup-queue-drain.yml` workflow is scheduled every 5 minutes (GitHub's
  minimum, often delayed in practice) and each run bills at least 1 minute
  — if it fires every slot that is up to ~8,640 minutes/month, which can
  exhaust the private-repo allowance. The Worker's native Cloudflare cron
  every 15 minutes handles scheduled report email + queue drain + due price
  batches without GitHub minutes; keep the GitHub workflows as backup/manual
  triggers or reduce their frequency if the private-repo allowance matters.
  Scheduled workflows in *public* repos are
  auto-disabled after 60 days without repo activity — the data repo is
  private, and a manual `workflow_dispatch` re-runs it anytime.

## Free hosting options & the cloud roadmap

> **Implemented:** the web interface now runs on **Cloudflare Workers + D1**
> in `web/`, live at https://store.example.invalid (custom domain
> `store.example.invalid`). The table below explains the trade-offs that led
> there; the daily email still runs via GitHub Actions.

Short version of what is actually free/possible (checked Dec 2026):

| Option | Can run the Python apps? | Scheduled daily email? | Always-on web UI / DB? | Cost |
|---|---|---|---|---|
| **GitHub Actions** (implemented) | Runs report scripts on a schedule (ephemeral worker) | ✅ cron + manual | ❌ no inbound web server / interactive UI | Free (public unlimited; private 2,000 min/mo) |
| **GitHub Pages** | ❌ static files only | ❌ | ⚠️ read-only static dashboard only (can be generated by Actions); no server code or DB writes | Free for public repos |
| **Cloudflare Workers + D1 + Cron Triggers** | Rewrite in JS/TS (or call an API) | ✅ Cron Triggers | ✅ always-on web UI + SQLite-like D1 DB + API; needs port of the logic; email via HTTP API (e.g. Resend/Brevo) | Free tier: 100k req/day, D1 5 GB total/500 MB per DB, cron included |
| **PythonAnywhere (free)** | ✅ one web app + 512 MB persistent disk (SQLite OK) | ❌ scheduled tasks are paid-only for accounts created after Jan 2026 (could be poked daily by GitHub Actions) | ✅ web UI at `username.pythonanywhere.com` | Free web app; scheduled tasks need $10/mo tier |
| **Render / Vercel-style free web services** | ✅ Python web app | ❌/limited; free instances sleep and disks are ephemeral (need external DB) | ⚠️ sleeps when idle | Free tier |

**Current state:** the always-on cloud backend is **Cloudflare Workers + D1**
(`store.example.invalid`, see `web/`); barcode-inventory syncs to it via its
background `cloud_agent.py`, spoilage-vs-web parity runs through
`POST /api/sync/spoilage` (desktop client in `spoilage_sync.py`), and the
GitHub data repo remains the backup + daily-email snapshot fallback. The
options below document how this hosting choice was made.

**Recommendation for the eventual always-on system:** keep the desktop apps
as they are now (barcode scanner + spoilage tracker local, sync to cloud),
use **GitHub Actions** now for daily email, and when you want an always-on
cloud database + web interface, move the sync target to **Cloudflare Workers
+ D1 + Cron Triggers** (or a small always-free VM / PythonAnywhere web app
waking itself via HTTP). Both desktop apps already keep product data and
spoilage data in portable SQLite; a web API over the same tables is the
straightforward next step, and the Android app can then talk to that API
instead of touching SQLite. GitHub Pages can show a read-only daily report
dashboard generated by the same Actions workflow, but it cannot host the
editing UI or database. None of the truly free web hosts give a full
"run Python via cron + always-on server + persistent DB" without either a
paid tier or a rewrite; the GitHub Actions + private data repo setup covers
the daily-email requirement at $0 today.

## Reference databases

The reference catalogue is read-only. Every `*.db` file in the reference
folder with a `products` table (the barcode-inventory schema: at least
`upc`, `title`, `brand`, `category`, `size`) is loaded; `order.json` from
the scanner app is honoured for the label order. If the same UPC appears in
several databases, the first database in that order wins. Each matched
product remembers its source database label, which is stored with the entry
(`source_db`) and shown in the **Source** column.

## Expiration status rules

| Days until expiry | Status | Row highlight |
|---|---|---|
| < 0 | `Expired Nd` | red tint |
| 0 | `Today` | red |
| 1 | `Tomorrow` | orange |
| 2 | `In 2 days` | yellow |
| 3–7 | `In N days` | alternating rows |
| > 7 | `In N days` | alternating rows |

- **Expiring report / daily email body:** entries whose expiration date is
  **today through today + 6 days** (7-day coming week), using remaining
  quantity after `thrown_away` and excluding fully thrown entries. Grouped
  under `Today`, `Tomorrow`, `In 2 days`, … `In 6 days`. Already-expired
  entries are excluded from that report but counted in the header stats
  (`N expired`). Partially thrown lines note `(N thrown away)`; remaining
  units drive stock totals, current-stock popups and red-flag counts.
- **Red-flag notice:** products with a **large amount of units expiring in
  3-4 days** (aggregated per UPC across those two days; default ≥ 12 units,
  configurable with `RED_FLAG_UNITS` on the Worker or
  `SPOILAGE_RED_FLAG_UNITS` for desktop) appear at the top of the text/HTML
  report, email and web banner as `🚩 RED FLAG — plan a sale`, so a sale can
  be planned to move the product quicker.
- **Follow-up (later stage):** once inventory is current, flag slow movers /
  high-spoilage items; the entry log now records `location`, `entry_mode`,
  timestamps and per-field editor metadata as base data.
- **For programmatic report/email integration:** use `daily_report_text(expiring_entries(
  store, catalog))` from `spoilage_db.py`, or run
  `spoilage_cli.py --report [--json]`.

## Data files

- `spoilage.db` (and `-wal`/`-shm`) — this app's store; git-ignored runtime
  data. Never touches the reference databases.
- Schema:

```sql
CREATE TABLE expirations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    upc             TEXT NOT NULL,
    expiration_date TEXT NOT NULL,              -- ISO YYYY-MM-DD
    quantity        INTEGER NOT NULL DEFAULT 0, -- stock / inventory received
    source_db       TEXT DEFAULT '',            -- reference database label
    location        TEXT NOT NULL DEFAULT 'backstock', -- shelf | backstock
    entry_mode      TEXT NOT NULL DEFAULT 'delivery',  -- delivery | inventory
    thrown_away     INTEGER NOT NULL DEFAULT 0, -- units thrown away/spoiled
    note            TEXT NOT NULL DEFAULT '',   -- shared note for the upc+expiration_date group (max 1000)
    recorded_at     TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    client_key      TEXT,                       -- stable desktop<->D1 sync key
    cloud_id        INTEGER,                    -- D1 expirations.id once synced
    cloud_rev       INTEGER NOT NULL DEFAULT 0,
    cloud_synced_at TEXT NOT NULL DEFAULT '',
    cloud_synced_local_at TEXT NOT NULL DEFAULT '',
    cloud_base_json TEXT NOT NULL DEFAULT ''    -- last synced fields for merge
);
CREATE TABLE sync_deleted (                    -- local deletes awaiting D1 sync
    client_key TEXT PRIMARY KEY,
    cloud_id   INTEGER,
    deleted_at TEXT NOT NULL
);

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,                     -- 'dirty', 'revision',
    value TEXT                                  -- 'last_daily_email_date',
                                                -- 'last_sync_at',
                                                -- 'last_cloud_sync_at', ...
);
```

Product title/brand/category/size are looked up live from the reference
databases when displaying, exporting and reporting, so a corrected product
name in barcode-inventory shows up here automatically.

## Project structure

| File | Purpose |
|---|---|
| `spoilage_app.py` | Tkinter GUI: scanner-burst detection, mode selector, status table (merged shelf/backstock rows, Shelf / Back split, shared note column, color + strikethrough thrown tags), `ExpiryDialog`, `InventoryCheckDialog` (location → total → lot loop), `EntryDetailsDialog` (per-lot list + shared note), `StockAuditDialog` (admin quick recount), `ThrowawayDialog`, `RecipientsDialog`, `ReportDialog`, export, reference filter |
| `spoilage_cli.py` | Terminal CLI: interactive scan/expiry prompting plus `throw <id> <units>`, `--report` / `--list` / `--stats` / `--export`, `--email`, `--daemon`, `--sync` |
| `spoilage_db.py` | Reference catalogue reader (dir or JSON snapshot), spoilage SQLite store + `meta`, date/quantity validation, location/inventory-check replacement, thrown-away tracking + remaining quantity, `group_entries` merged shelf/backstock grouping + shared `note`/`combine_notes`, `audit_stock` quick recount, current stock, status rules, red-flag grouping, daily report text, export rows |
| `spoilage_mail.py` | SMTP config (`spoilage-mail.json`/env), plain+HTML report email, send, daily-schedule helpers |
| `spoilage_sync.py` | D1 two-way sync (`cloud_sync_now`/`resolve_cloud`, per-field base merge, tombstones) + GitHub Contents backup (`sync_now`/`build_bundle`); config/token resolution |
| `spoilage-mail.example.json` | Template for git-ignored `spoilage-mail.json` |
| `spoilage-sync.example.json` | Template for git-ignored `spoilage-sync.json` |
| `test_spoilage.py` | Offline unit tests (reference, dates, store, report, CLI, cloud sync push/pull/conflict/tombstones) |
| `spoilage.db` | Runtime spoilage entries (created on first use, git-ignored) |
| `web/` | Unified Cloudflare Worker + D1 cloud apps (spoilage + inventory), offline PWA assets, sync API — live at https://store.example.invalid; see `web/README.md` |
| `web/public/outbox.js` | Shared offline outbox + device-label helper (classic script) |
| `web/public/camera-scan.js` | Shared mobile camera scanner overlay: mobile detection, `getUserMedia`, viewfinder + torch/flip, native BarcodeDetector + ZXing WASM fallback, permission recovery |
| `web/public/camera-scan.css` | Camera overlay + mobile-only app redesign (scan card, card tables, bottom action bar, bottom-sheet modals, safe areas) |
| `web/public/vendor/` | Self-hosted barcode-detector IIFE + `zxing_reader.wasm` (+ third-party licenses) |
| `web/tests/` | Node test suite (`npm test`, 147 tests, including Trash retention/restore/sync and hidden thrown-away markers): fields/conflicts/meta/notices, lookup parity, offline outbox, report/recipients/mapEntry/groupEntries/schedule due-gates + handler delivery tests, shared notes, admin audit stock + parity, camera mobile detection, session cookies, undo history, inventory all-databases + data quality, CoPOS codecs/bridge import plans (target isolation, multi-target, safety), price batches draft/approval/schedule/apply/rollback/permissions, category parity/audit/approval preview+apply/reject, multi-user workflow roles/per-aisle/tasks/notes/inbox/conflict+email, admin-only access log |
| `HANDOFF.md` | Handoff notes: cloud architecture, deploy/run, offline/sync, pitfalls, next steps |

## Tests

```bash
xvfb-run -a python3 -m unittest test_spoilage -v   # 66 tests (including Xvfb workflow GUI tests; skips GUI without DISPLAY)
cd web && npm test                     # 105 Node tests (all web suites incl. merge/notes/audit stock, bridge, price batches, category changes, workflow)
```

## Notes & limits

- This app is for **existing products**: create/identify products with the
  barcode-inventory scanner app first; then scan them here to log expiration
  dates and incoming stock.
- Shelf and backstock lots for the same UPC + expiration date are shown as one
  merged listing row; multiple rows per UPC appear when expiration dates
  differ (each distinct date lot stays separate). Raw rows remain one lot per
  location/entry so stock parity and per-lot Details actions stay exact.
- Anomaly detection (repeatedly spoiled cases, etc.) is planned for a later
  iteration; the entry log (upc, date, stock, timestamp, source) is the base
  data for it.
- No third-party packages needed; Pillow is not required.

## License

Licensed under the GNU Affero General Public License (AGPL) v3.0 or later — see the [LICENSE](LICENSE) file.
