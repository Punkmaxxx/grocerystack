# Barcode Inventory Scanner

A local-first inventory app for a **standard wireless barcode reader**: scan
UPC/EAN codes, look up full product information online, and keep a per-aisle
SQLite inventory with quantity tracking. Comes with a **PySide6 (Qt 6) GUI**
(`scanner_app.py`, backed by `inventory_qt/`), a one-release legacy **Tkinter**
UI (`--legacy-tk` / `GROCERY_UI=tk`), and a **terminal CLI**
(`barcode_scanner.py`).

![Python](https://img.shields.io/badge/Python-3.10%2B-blue) ![GUI](https://img.shields.io/badge/GUI-PySide6%20%2F%20Qt%206-blue) ![DB](https://img.shields.io/badge/Storage-SQLite-lightgrey)

## Unknown-product handoff quick add (2026-12-30 — latest)

- **No item-edit dialog, database choice first:** the Spoilage Tracker unknown-product dialog's **Open Barcode Inventory** action (`--add-upc UPC`) opens a compact **Add product to Barcode Inventory** dialog that starts with **Select database…** and keeps **Add product** disabled until an aisle database is chosen. Confirming adds the UPC as a quantity-0 placeholder with no product details, queues the online lookup automatically, switches to that database, and leaves the window on it with the new row visible (even if the lookup returns not found) so you can see whether it was found automatically. No manual edit/add form ever opens.
- **Permissions:** requires `canCreateProducts` and `canWriteInventory`; only writable accessible aisle databases are listed. Duplicate UPCs in the target database report it without adding another row.
- **Qt + Tk:** Qt uses `QuickAddProductDialog` (`quick_add_product_to_label`, `open_quick_add_for_upc`, back-compat `open_add_product_prefilled` alias); legacy Tk uses the same flow in a simple Toplevel and `--add-upc` launches it after the window opens. `Quick add:` activity log line.
- **Tests:** Tk inventory **185/185** (`xvfb-run`), Qt inventory **199/199** (new `test_quick_add_requires_database_selection_and_lands_on_chosen_db`, updated Tk quick-add test).

## Override cloud sync + local moves/deletes (2026-12-30)

- **Sync Data → Override cloud with local (push deletes & moves):** new sync mode (`cloud_sync.override_cloud_catalog` + `POST /api/sync/inventory/override`) makes the cloud D1 catalog match this computer: every local database/category/product row is written to cloud (including edits and quantities, reviving destination rows), cloud-only products and extra cloud databases are soft-deleted (moved sources / pruned items), and local outbox + sync state are rebuilt from the resulting cloud export (local rows receive the new cloud `rev`). Before writing, the desktop saves a JSON backup of the pre-override cloud export to `databases/backups/sync-override-cloud-<timestamp>.json`. Available in Qt (`SyncDataDialog`) and legacy Tk with a confirmation dialog, and reflected in `summarize_result`.
- **Moves & deletes no longer resurrect:** `CloudAgent.enqueue_move` omits `base_rev` for locally-owned rows (rev 0) so the server cannot reject the move on a stale guard, attaches the local destination product snapshot (server `handleMoveProduct` applies it after the move, preserving local edits), and a revision conflict on move retries once with `force: true` (destination-active conflicts still warn and point at Sync Data override). Additive pull/merge (`pull_cloud_additions`) skips cloud rows that still have a pending local `delete`/`move` outbox op, preventing immediate resurrection while the mutation flushes.
- **Tests:** Tk inventory **184/184** (`xvfb-run`), Qt inventory **199/199**, suiteqt **55/55**, web **168/168** (new `tests/sync-override.test.mjs`). Worker deployed **`REDACTED-DEPLOYMENT-ID`** (shell unchanged `spoilage-tracker-shell-v81`); live endpoint verified (unauth 401, authenticated empty override 200).

## Granular per-user permissions + inventory-add deep link (2026-12-30)

- **Permissions catalog + per-user toggles:** desktop `workflow_client.py` mirrors the Worker's 27-permission catalog with Admin / Manager / Staff / Read-only presets. Qt (`suiteqt/workflow_ui.py` copies) and Tk (`workflow_ui.py`) UserEditor show grouped checkboxes, reset toggles to role defaults on role change (+ Reset button), and submit `permissions` overrides. Desktop `_workflow_perm` falls back to the same presets for cached/offline identities. Enforced: `canCreateProducts` (manual add + new scanned UPCs), `canRemoveStock` (−1/bulk decrease/edit/inline quantity decrease), `canResetStock` (zeroing + Audit inventory override), `canEditProductMetadata` (details, category inline/bulk, discontinued, manually-populated, moves), `canImportData` (Populate from CoPOS); existing checks (delete products = `canDeleteInventory`, relookup, categories, databases, sync, audits, users) remain. Individual toggles override role presets in both directions (e.g. staff granted metadata edit, admin denied manage-users unless another manager-user remains).
- **Deep link `--add-upc UPC`:** Qt uses the streamlined database chooser/quick add and Tk does too (superseded later; no ManualAddDialog). Used by Spoilage Tracker's unknown-product dialog **Open Barcode Inventory** button.
- **Tests:** Tk inventory **180/180** (`xvfb-run`; slim **176/176**), Qt inventory **198/198** (new deep-link test + updated staff/manager metadata expectations), suiteqt **55/55**; web **167/167** (slim **119/119** after sync). Migration/web deploy live from spoilage-tracker side (Worker `REDACTED-DEPLOYMENT-ID`, shell `spoilage-tracker-shell-v81`).

## Alphabetical database dropdowns (2026-12-29)

- **UI dropdown/menu order A–Z:** Qt (`inventory_qt/app.py`, `dq_ui.py`, `category_manage.py`, `copos_populate_qt.py`, `dialogs.py` except the Edit-databases reorder list) and Tk (`scanner_app.py`, `data_quality_ui.py`, `copos_populate_ui.py`) sort every database label list feeding dropdowns, menus, move/copy/populate/scope pickers case-insensitively (`sorted(..., key=str.casefold)`). Existing `order.json` saved order is still honored by the registry and the **Edit databases…** reorder dialog, but dropdown/menu display is always alphabetical. Web `/inventory/` database lists (`inventory.js`, `data_quality.js`, `copos_bridge.js`, `copos_app_source.js`, `users.js`, `sync.js`, `workflow.js`) query `ORDER BY label COLLATE NOCASE, slug`.
- **Tests:** Tk inventory **180/180** (`xvfb-run`), Qt inventory **197/197** (new `test_database_dropdown_is_sorted_alphabetically`; updated workflow dropdown expectation to `Dairy` before `Default`); web **163/163** (slim **115/115**, slim Qt **176/176** after sync).
## Duplicates: multi-select delete + aisle-first keeper (2026-12-29)

- **Qt + Tk Data quality → Duplicates multi-select:** the duplicates table now supports extended selection (Ctrl/Shift-click or drag). **Remove selected duplicates…** shows one confirmation listing the selected rows (first 20 plus a count) and deletes all selected copies in one batch, logging each `Data quality: removed duplicate …`, queuing cloud deletes for non-current databases, and reloading the report once. Single-selection actions (`Open product`, `Set keeper`, `Fill blank fields…`, `Move to aisle…`) stay enabled only for exactly one selected row; with multiple selected only removal is enabled. Existing single-row removal behavior/return shape is unchanged.
- **Keeper no longer assumes Default:** `data_quality.analyze_products` (Python) and `analyzeProducts` (web JS) now attach `keeper_slug` chosen by `choose_duplicate_keeper`: real aisle database over `default` first (Default is staging, even if it has more data/stock), then a stocked row, metadata completeness and quantity. Qt, Tk and web inventory duplicate tables use `keeper_slug` before the old row-0 fallback; manual **Set keeper** still overrides.
- **Tests:** Tk `test_inventory.py` **180/180** (`xvfb-run`; new `test_duplicate_keeper_prefers_aisle_over_default_even_when_default_has_more_data`), PySide6 `inventory_qt` **196/196** (new aisle-keeper + multi-row delete tests in `test_dq_ui.py`); spoilage web **163/163** (+ keeper test). No migration.

## Local↔web UI/feature parity wave (2026-12-28)

- **Desktop Qt:** Product ▾ now includes **+1 Qty** and **−1 Qty** beside **Edit quantity in bulk…** (matching the web Product menu), enabled with the same selected-row/write permission gate. Tests: inventory Qt **194/194** (upstream and staging); slim override synced.
- **Web `/inventory/`:** bulk category change is now easy to reach — search-row **Category:** select and **Bulk ▾ → Set category** list apply the category to all selected products; **+ Add product…** manual modal backed by new `POST /api/inventory/products`; **Tools ▾ → Populate from CoPOS…** moved under Tools to match desktop; menus ordered **Databases/Sync/Product/Tools/Categories/Audit**; Audit adds **Reset audit marks**; product/source controls congruent. Web tests **155/155**; Worker **`REDACTED-DEPLOYMENT-ID`**, shell **`spoilage-tracker-shell-v71`** (slim **`groceryslim-shell-v20`**).

## PySide6 desktop UI (default)

`scanner_app.py` launches the PySide6 (Qt 6 Widgets) port in `inventory_qt/`
by default. The data/logic modules (`inventory_db.py`, `data_quality.py`,
`spoilage_bridge.py`, `workflow_client.py`, `cloud_sync.py`, `cloud_agent.py`)
are reused unchanged; `inventory_qt/` only replaces the UI layer and shares the
vendored `suiteqt/` framework with the other Grocery Suite desktop apps.

- **Full desktop parity**: labeled registry + Edit databases, All databases
  read-only view, scan flow + background persisted per-DB FIFO lookup queue
  (resume, retries, status, cancel/rename), product details with GS1/image
  actions + optional thumbnail, Audit lost tags + Audit product catalog modes +
  3-stage Audit inventory override (spoilage dated stock + deep link), **Move to:** bulk move to another
  aisle database (dialog, Live Mode request, cloud move enqueue), **inline
  Category cell editor** (single/double click dropdown, Escape cancels) and
  multi-select quick category combo, undo history, price batches, category
  changes, CoPOS populate, manage categories, full data-quality/enrichment UI,
  workflow UI with per-aisle permissions, Sync Data, Live Mode, local-mode
  **CloudAgent** background pull/outbox events + exit merge, CSV/JSON export.
- **Negative stock exposed for bad movement:** `quantity_on_hand`, `shelf_stock`
  and `back_stock` accept negative whole numbers end-to-end (SQLite, cloud
  sync, web API/UI, edit/bulk dialogs, Qt/Tk); no clamping at zero. Negative
  quantities render red on web, the Qt/web quick filters show **Negative (N)**
  working, and `+1/-1` from a negative value steps toward zero normally. Daily
  movement over-sales/shrinkage therefore surfaces directly in inventory so
  bad movement numbers can be found and corrected.
- **One-release Tk escape hatch**: `python3 scanner_app.py --legacy-tk …` or
  `GROCERY_UI=tk python3 scanner_app.py …` runs the legacy Tk UI; every
  existing flag/default is preserved (`--db`, `--label`; default `databases/`,
  `cloud-sync.json` and `workflow-session.json` next to the scripts). The Qt
  CLI also accepts `--databases-dir`, `--spoilage-db`, `--copos-db`,
  `--offline` (opt-out; online lookup is the default, matching Tk), the
  compatibility `--online` flag, `--workflow-session`, `--cloud-config`. If
  PySide6 cannot be imported the launcher warns and falls back to Tk.
  While lookups or re-lookups are pending, the top status strip shows a
  prominent teal pill — **Lookup queue: <Database> — N pending** (or
  **Lookup queue: N pending (Dairy 1 · Default 2)** across aisles), with the
  per-aisle breakdown in its tooltip.
- **Layout**: `inventory_qt/` (UI package + `tests/`), `suiteqt/` shared
  framework (+ `suiteqt/tests/`: framework, workflow UI, cross-app integration
  that skips CoPOS scenarios when those sibling repos are absent),
  `prepare_demo.py` (optional SQLite-backup demo copies into git-ignored
  `data/`; never run automatically).
- **Compact toolbar**: discontinued flag lives only in the product edit dialog;
  main-screen qty `+1/-1` buttons were removed, and the long button rows are
  now grouped dropdown sets (**Databases ▾** new/edit/Move to, **Sync ▾** Sync
  Data/Live Mode, **Product ▾** Details/Add/Export CSV-JSON/Export selected/
  Mark-Clear discontinued, **Tools ▾** Data quality/Populate from CoPOS/Price
  batches/Category changes/Undo changes, **Categories ▾** Add/Manage, **Audit
  ▾** Audit lost tags/Audit product catalog/Audit inventory/Anomalies/Reset, **Columns ▾**) plus
  **Bulk ▾** on the search row (Set category submenu, discontinued, Export
  selected, Move to). Search, Category selector, Re-lookup, Delete and Bulk
  share one row.
- **Bulk actions + inline editing (#11/#16)**: the table keeps
  ExtendedSelection (Ctrl/Shift-click) and adds Export selected CSV/JSON,
  Mark/Clear discontinued, bulk Set category (dynamic submenu) and Move to;
  the same actions are on the right-click menu. Double-clicking SRP, Cost or
  Qty edits that single cell inline through `suiteqt.widgets.InlineEditDelegate`
  (validated via `inventory_db`; Details… remains for complex edits; Category
  keeps its inline dropdown).
- **Settings + dark theme (#20)**: Help → Settings… (or `Ctrl+,`) opens the
  shared `suiteqt.preferences.SettingsDialog`: theme light/dark/system, table
  font size, default aisle, auto-refresh interval, confirm-before-delete,
  auto-sync toggle; saved under `QSettings` `settings/*` and applied live
  (incl. `default_aisle` when no database/remembered choice exists,
  `confirm_before_delete` confirmation gate and live refresh interval).
- **Edit quantity in bulk**: **Product ▾ → Edit quantity in bulk…** sets quantity on hand to one number for every selected row using a numeric spin box (up/down counter, 0–100,000,000, prefilled when selected rows share a quantity). Applying opens an extra confirmation dialog ("Are you sure you want to change the quantity on hand to N for X selected products?") defaulting to **No**; confirming writes through `set_quantity` (back stock preserved up to the new quantity, remainder to shelf, undo history/activity log/parity preserved). Web `/inventory/` has the matching **Product ▾ → Edit quantity in bulk…** entry with a native number field and `window.confirm` extra warning. Column count = current search result; all-databases/read-only guards apply.
- **One consistent dropdown arrow**: every `QComboBox` (Database/Category pickers, dialogs, Settings) shows the same bundled arrow image through `QComboBox::down-arrow`, and menu buttons hide Qt's native indicator (`::menu-indicator { image: none }`) while showing the matching arrow image (`suiteqt/assets/arrow-down-{light,dark}.png`, 10×6 in QSS); `menu_button()` strips literal `▾` from labels and sets a `hasMenu` property for uniform right padding, so menus and combos show exactly one congruent triangular arrow (light/dark safe). `QSpinBox`/`QDoubleSpinBox` number fields use bundled `arrow-up-{light,dark}.png` / `arrow-down-{light,dark}.png` for their always-visible up/down counter buttons.
- **Dark-mode readability + collapsible activity log**: dark palette
  secondary/disabled text contrast is tuned for readability; status pills and
  row tints (including the amber Not found tint and audit marks) register with
  `suiteqt.theme.register_theme_variants` and swap in place on live theme
  changes; inline status labels use QSS objectNames instead of baked colors.
  The bottom **Activity Log** has **Hide log / Show log** in its header
  (persisted per user under `ui/inventory/log_collapsed`), collapsing the log
  to one header line so the table gets the freed vertical space while log
  recording continues.
- **Table UX**: per-cell status pills (`OK` / `LOW` / `OUT`, audit `New` /
  `Missing`, `Not found`, `Discontinued`); **Columns ▾** menu (show/hide, drag
  reorder, reset, persisted with `QSettings`); sticky/frozen UPC column
  (overlay activates only after horizontal scrolling, avoiding seams/selection splits);
  Ctrl+C + context-menu copy (Copy UPC, row as TSV, selection as TSV);
  non-blocking toasts for saves/errors/syncs; responsive toolbar rows; all
  headings use consistent Interactive resizing (no Stretch column or
  duplicate sort arrows). Product Details opens non-modally and supports
  Enter = Save & close (Ctrl+Enter in multiline fields).
- **Workflow polish (Qt-native)**: window geometry/state, last search, sort
  column/order, quick-filter chips and recent databases persist per user via
  QSettings (skipped under offscreen test backends); quick filter chips
  (`Not found (N)`, `Missing info`, `Low stock`, `Discontinued`), visible match
  counts in the search row, keyboard shortcuts (`Ctrl+F`, `Esc`, `F5`, `F2`,
  `Delete`, `Ctrl+Z`, `Ctrl+E`) with a Help → Keyboard shortcuts sheet,
  unsaved-changes guard on product Details (discard prompt; Enter/Ctrl+Enter
  still save), Help → Health & diagnostics (local, copyable, no telemetry), and
  Recent databases menu in File.
- **Not found products hidden/view toggle + unknown-last sorting** — products
  with `lookup_status` not `found` and `manually_populated = 0` (no info yet)
  are **hidden from the normal table** by default; the Product ▾ menu toggle
  **Show not found products (N)** (synchronised with the **Not found (N)**
  quick-filter chip) isolates them for pruning. In-flight lookup rows and
  audit modes stay visible (new scans keep green highlights); marking a
  product manually populated makes it a normal visible row; `Clear filters`
  returns to the normal view. Sorting always groups unknown/no-info rows after
  identified/manual rows in both ascending and descending order, so blank
  titles no longer sort to the top. Works in single-database and All databases
  views; the chip count reflects the current search result. **Identified counts
  treat manually populated rows as identified** (`lookup_status` found OR
  `manually_populated` set) in the header stats, All databases stats, Missing
  info filter, and web `/inventory/` state/server stats — matching the
  Not found classification everywhere.
- **Parity fixes**: Audit inventory defaults to the sibling Spoilage Tracker
  store and **Open Spoilage check ↗** launches it; scanner bursts work while
  the product table has focus; the audit count dialog detects a scanner burst
  in the qty field and Enter confirms; wipe-and-refresh cancels pending
  lookups; read-only users can view Data quality; Populate from CoPOS works
  in Live Mode; switching databases preserves sort order.
- **System-following typography**: `suiteqt/theme.py` reads the desktop's
  font family, point size and GNOME `text-scaling-factor` (e.g. 85%) from
  `gsettings` and derives all QSS/inline sizes from that effective base size,
  matching the system UI instead of a fixed DejaVu size. Light/dark/system
  palettes share the same QSS builder (dark palette + pills + row tints swap
  in place); theme mode and table text scale persist in QSettings. Overrides
  for tests/screenshots: `SUITEQT_UI_FONT`, `SUITEQT_MONO_FONT`,
  `SUITEQT_FONT_PT`, `SUITEQT_FONT_SCALE` (and `SUITEQT_DISABLE_SYSTEM_FONT=1`).
- **Tests**: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s
  inventory_qt/tests` (**194/194**) and `QT_QPA_PLATFORM=offscreen python3 -m
  unittest discover -s suiteqt/tests` (**54/54**). Needs PySide6 (e.g.
  `python3 -m venv .venv && .venv/bin/pip install "PySide6==6.12.1"`). The
  existing `test_inventory.py` (**179/179**, `xvfb-run -a python3 -m unittest
  test_inventory -q`) keeps guarding the data layer and legacy Tk UI.
- **Packaging**: Linux `.deb` adds the PySide6 runtime (`python3-pyside6.*`
  packages or vendored `PySide6-Essentials` + xcb/EGL system libraries);
  Windows builds use PyInstaller onedir + per-user Inno Setup on a Windows CI
  runner (no cross-compile).

## Features

- **HID barcode scanner support** on Linux desktop with a Tkinter GUI and CLI.
- **Product lookup** from Open Food Facts, UPCitemdb, OpenGtinDB and Open Library; unknown items are saved and queued for re-lookup.
- **Labeled SQLite databases** — one per aisle/section, with a persistent per-database FIFO lookup queue.
- **Resizable web inventory columns** — `/inventory/` header edges are draggable (`.col-resizer`), resizing each column live; widths persist per browser in `localStorage` (`inventory_column_widths_v1`), exact pixel table width while custom sizing is active, Product keeps the flexible remainder, and double-click resets a column. Sorting handles are preserved through `.th-label` and resize clicks never trigger sorting. Tests `tests/inventory-columns.test.mjs` (web **89/89**).
- **Current product fields** — Vendor, SRP, Cost, Shelf stock, Back stock and a **Discontinued / no longer available** flag on the edit form and main table (kept in the database for reference; legacy fields auto-migrate with a backup). The web `/inventory/` table shows sortable **SRP, Cost, Vendor** columns with fixed compact widths (Size 92px, SRP/Cost 52px, Vendor 76px; Product takes remaining width; 1600px max page; no horizontal scroll at 1280/1440); mobile cards keep SRP/Cost/Qty and mobile Table mode shows every column.
- **Absolute stock parity with Spoilage Tracker** — Spoilage Tracker is an extension of this inventory. Its final **Confirm this is all the stock** inventory-check step (plus delivery check-in, edits, thrown-away marks, deletes, undo and desktop cloud sync) writes the exact same shelf stock, back stock and total quantity on hand onto the matching product row — directly in the local `databases/<aisle>.db` file on desktop and in D1 `inventory_products` via the Worker — so both inventories agree. In the other direction, every Barcode Inventory stock change (Audit inventory override, scan +1, qty +/−, inline/product edit, bulk quantity, multi-select qty, Live Mode scans, undo, manual add and CoPOS populate) mirrors into the local Spoilage Tracker SQLite lots (and D1 `expirations` for web sessions) so tracked UPCs keep matching shelf/backstock and items-on-hand totals; audit overrides on untracked UPCs create placeholder lots dated `9999-12-31` with a verify-expiry note, while bulk/scan changes leave untracked UPCs out of Spoilage Tracker. No schema change in this repo.
- **Multi-select bulk actions** — select several rows with Ctrl/Shift or checkbox clicks; **⌫ Delete**, **↻ Re-lookup**, **+1 Qty** and **−1 Qty** apply to every selected product, and **Move to:** on the audit (second) row moves the selection to another aisle database (not a category) with optional discontinued status. The quick category dropdown and the Discontinued checkbox also apply to all selected rows. Each row change is recorded individually in Undo history. Confirmation previews the count for destructive deletes; recent deletions remain restorable.
- **All databases view** — the Database dropdown includes **All databases**, a read-only combined table of every aisle database (Database column, combined stats, search and sorting, combined CSV/JSON export). Duplicate UPCs stay distinct by database; scanning/editing/deleting/moving/undo/sync stay disabled until a specific database is selected.
- **Category parity & approval (web + desktop)** — web header **Categories** modal and desktop **Workflow… → Categories…** window audit cloud category labels vs the shared registry, preview merges/renames across all aisles (product count by aisle, registry effects, warnings/samples), submit manager/admin approval requests, and let admins approve & apply (updates all active cloud products + repairs registry) or reject (products unchanged). For example, a merge request such as `Bakery & Bread → Bread` can be approved by an admin and applied to the affected cloud products (the old registry label is soft-deleted); run desktop Sync Data pull/merge to align any remaining local old labels. Category audit uses a dedicated responsive modal layout (up to 1080px, stacked sections, grid form fields, wrapping aisle chips, fixed-layout table, preserved form state; similar-name review normalized-equal/1-letter variants).
- **Price batches (staged SRP/Cost changes)** — add lines by **Auto-detect aisle (by UPC)** or an explicit aisle; failed entries stay in the form, wrong-aisle errors name the aisle that actually contains the product. manager/admin header **Price batches** button opens the staged price-change workbench (also a **Price batches…** button inside the desktop **Workflow…** window). Drafts hold product lines (aisle + UPC + new SRP and/or Cost) with current SRP/Cost/title snapshots; manager/admin can add/remove lines and edit title/effective date/note while draft, admin approves (no date = approved/ready, future date = scheduled), due scheduled batches auto-apply lazily or via the scheduled cron, applied batches roll back using previous-value snapshots while skipping products changed since apply. Only entered price fields are written (other price/inventory fields preserved, rev increments for sync); no CoPOS writes yet — lines are designed for a future bridge translation layer.
- **Data quality & enrichment** — the **Data quality…** dialog reports duplicate UPCs across aisles, missing vendor/cost/category fields, and GS1 check-digit/length issues, with filter/search and jump-to-product. Guided actions: choose a keeper and preview filling only empty fields on other duplicates, move a duplicate to another aisle, explicitly remove a duplicate (confirmation + Undo history; never automatic), bulk enrichment preview with source choice per batch (**cross-aisle** same-UPC copy or **external** UPCitemdb/Open Food Facts chain), field + database scope selection, dry-run preview, and apply only to still-empty target fields — existing values are never overwritten.
- **Multi-user workflow (desktop + web parity)** — **Workflow…** in the header opens the shared Inbox / Tasks / Activity / Users window. Sign in with a named user account: the session is cached in git-ignored `workflow-session.json` (mode 0600; passwords are never saved) and the last-known identity remains as an offline fallback for role/aisle gating. Roles are admin / manager / staff / readonly; admins manage users, roles, email notification toggles and per-aisle **none / read / write / manage** assignments (unrestricted users keep historical role defaults until restricted). Local DB controls, scans/edits/deletes/moves/relookups/undo and All databases rows are filtered or blocked for inaccessible aisles and read-only access; DB/category/sync controls follow role permissions. Tasks cover counts, markdowns, aisle resets, receiving and custom: statuses open/in_progress/blocked/finished, with an explicit **Finished tasks** filter/button (web and desktop) plus All tasks so completed work stays easy to find; priorities low/normal/high/urgent, assignee, aisle, optional UPC, due date and description; staff claim/unclaim unassigned tasks, update assigned task status and add notes; managers/admins create, assign, edit, delete and close tasks. Notes support `@username` / `@"Display Name"` mentions, creating inbox notifications; the Inbox defaults to unread items with a **Show read** toggle, **Mark read / Mark all read** work, and notifications for tasks marked finished or deleted clear automatically; edit conflicts generate conflict inbox entries; optional per-user Brevo email notifications use the Worker mail path once an admin sets the user email and enable the toggle. `workflow_client.py` + `workflow_ui.py` are shared with the Spoilage Tracker desktop app.
- **Admin-only Access log** — header **Access log** button + modal (web) and **Workflow… → Access log** tab (desktop) for admin accounts only: **site access** entries from `site_access_log` (authenticated page loads logged server-side via Worker `run_worker_first=true`, plus successful sign-ins) merged with the global **change log** from `activity_log` (database edits, tasks, notes/@mentions, imports, price batches, category approvals, user admin, etc.; no-op syncs hidden). Filter All / Site access / Changes + search user/action/target/details; server `GET /api/admin/access-log` requires a signed-in admin session (manager/staff/readonly 403; machine sync token refused). Migration `0016_site_access_log.sql`; desktop shared `workflow_ui.py` + `workflow_client.py` parity; admin UI never renders the button/tab for non-admins.
- **Populate from CoPOS… (targeted UPC parity tool)** — available on desktop `barcode-inventory` (toolbar action) with the same backend/field rules as web `/inventory/`: looks up one selected product or a pasted UPC list read-only in `copos-tracker-db` via `WorkflowClient.copos_lookup` → `POST /api/copos/bridge/lookup` (fallback: read-only local `../copos-sim/copos-sim.db` through `../copos-bridge/translator.py` `lookup_copos_items`, or the dialog's "Use local copos-sim.db copy" checkbox). **Zero-padded PLU UPCs** (local codes with **5+ leading zeros**, e.g. `000000050128`, `000000800235`, `000000506670`) cross-check PLU codes: the **last 3–6 digits** (`50128`, `050128`, `0128`, `128`) plus the **PLU reference prefix** formed by dropping one trailing digit from significant 4/6/8-digit forms (`000000800235 → 80023`, `000000506670 → 50667`, `000000003032 → 303`), with `.PLU` forms, as a fallback when normal GTIN/PLU candidates miss; the dialog displays **Matched via PLU cross-check (CoPOS PLU N)** and method `plu_suffix` (verified `000000050128 → 50128 POTATO SALAD`, `000000050111 → 50111 TURKEY & BRIE SANDWICH`, `000000800235 → 80023 GEORGES MILL MILLSTONE WASH RIND`, `000000506670 → 50667 APRICOT RESERVES`). Preview compares current inventory vs CoPOS for **Title, Brand, Vendor, Category, Size, SRP, Cost, Qty** (Qty unchecked by default), with a per-field include checkbox + mode **Keep existing (default for populated fields) / Fill empty only / Overwrite**; target database defaults to the current aisle and each batch item can be reassigned. Apply goes through existing `_save_product` / inventory PATCH path (per-field `base_fields`, optimistic conflict checks, undo history, activity log, shelf/back split preserved for Qty). Staff role can populate Qty only; missing target rows are not created (add via scan/bridge first); simple quantity/price/category candidate mapping reuses `FIELD_SPECS`/`coposLookupCandidate`/`coposApplyPlan` and no CoPOS writes occur.
- **Compact desktop Populate from CoPOS dialog** — default window reduced to **960×510** (min 860×460): two-line UPC box, shorter top controls, compact action row + status line, footer with Apply selected / Close, **5-row scrollable item table** (UPC 112 / Status 64 / Target DB 70 / Product stretch) beside a flexible field grid; Current/CoPOS columns wrap (**wraplength 128**), Mode dropdowns use concise **Keep / Fill empty / Overwrite** labels and fit with no clipping; left table uses short statuses (`Matched`, `Not in DB`, `No CoPOS`, `Missing`) with full warnings in the note; field grid columns fit inside the right pane. No workflow/apply behavior changed; layout assertions added to `TestCoposPopulate` (inventory 165/165).
- **Manually populated flag (edit dialog + right-click bulk actions)** — products keep their `lookup_status` (found/not_found) but gain a `manually_populated` flag (D1 migration `0017_manually_populated.sql`; desktop SQLite auto-adds the column). Mark it in the product edit/details dialog — web `#pfManuallyPopulated`, desktop `DetailPopover` after Discontinued — or from the desktop product-table right-click menu / **Product ▾** / **Bulk ▾** menus (**Mark manually populated** / **Clear manually populated**, working on one row or a multi-selection; legacy Tk has the same `<Button-3>` tree context actions) — which hides the automatic Found / Not found highlight: web rows lose the yellow `level-notfound` background and show a neutral **Manual** status cell with secondary-color text (for both found and not_found products); the desktop main table has no Lookup column but applies the same pale-yellow `not-found` row tag (`#FFF8E1` / `#5C4A00`) to `not_found` products unless this box is ticked (unchecking restores the highlight); the detail badge shows **✎ Manually populated**. All saves route through the normal PATCH/`update_fields` path (per-field `base_fields` conflict checks, undo history, activity log, cloud sync `edit_product`/pull, exports), preserve `lookup_status` and quantity, and never duplicate or drop selected rows; unchecking restores the normal Found / Not found display. Staff/readonly cannot toggle metadata; implemented in web `src/inventory.js`/`src/inventory_products.js`/`src/fields.js`/`src/sync.js`/`public/inventory/app.js` + `index.html` and desktop `inventory_db.py`/`scanner_app.py`/`inventory_qt/app.py`/`cloud_agent.py`; tests web `tests/manual-populated.test.mjs` + `tests/fields.test.mjs`, desktop `TestNotFoundHighlight`/`TestManualPopulatedGui`/`TestInventoryDB`/`TestCloudAgent`/`TestUndoHistory` (web 89/89 in that layer; current web 122/122, inventory Tk 176/176, Qt 190/190).
- **Desktop table header & column cleanup** — removed the **Lookup** column from the desktop table/All databases view (edit details still show lookup info and the manually-populated badge). Tree clicks now use `identify_region` so clicks in the Category heading always sort and dragging the category column separator resizes it without activating the row inline category dropdown; header/separator clicks are never treated as cell clicks. Tests: `TestTreeHeaderInteractions` + `TestManualPopulatedGui` (inventory 165/165).
- **Edit-dialog paste + Workflow session refresh** — `DetailPopover` Entry/Text widgets now bind `<<Paste>>`, `Ctrl+V` and `Shift+Insert` to delete the selected range before inserting clipboard text (Tk default inserted at the cursor); pasting with no selection still inserts normally. Shared `WorkflowWindow` refreshes cached session cookies via `WorkflowClient.restore()` on open and when refreshing an offline/last-known identity, so a valid cached desktop login shows **Connected** instead of “offline / sign in required”. Tests: `TestDetailPopoverPaste`, `TestWorkflowWindowSessionRestore` (inventory 165/165).
- **Desktop edit-dialog Enter saves & closes** — in the product details dialog, Return and numpad Enter in single-line Entry/Combobox/Checkbutton fields trigger **Save & close** (duplicate-field conflict/validation paths unchanged). Multiline Text fields keep plain Enter for newlines, with **Ctrl+Enter** (and Ctrl+numpad Enter) also saving & closing; Enter on a focused button is left to that button. Tests: `TestDetailPopoverEnterSave` (Return, KP_Enter, multiline newline + Ctrl+Enter; inventory 165/165).
- **CoPOS Bridge safety (sibling repo `copos-bridge` + web `/co-pos/bridge/`)** — web and desktop **Create new items** defaults off; ticking it makes Apply import confirm “Are you sure you want to write X new items?” (new CoPOS codes × target DBs). Target dropdown follows checked scope: single target is target-only; **Write selected databases** updates matches/new items across all checked DBs; **Deselect all databases** clears scope; desktop Create new items defaults off and confirms count, with Import tab Database/source bar defaulting to aisle databases.
- **Manage categories…** — a search-row dialogue lists every preset/custom category with cross-database usage counts. Rename moves all products in every local database to the new name (including orphan categories present only on imported rows) and queues one cloud `category-rename` op; delete is refused while any product still uses the category (reassign its products via the category cell/details dialog first) and otherwise queues `category-delete`. Saved `databases/categories.json` is authoritative, so renamed/deleted built-in defaults stay changed, and cloud category tombstones update other desktops' registries during sync.
- **Undo changes… (per-user recent edits)** — opens a query window listing
  the last 10 edits by the current desktop user in the current database
  (`edit_history` table in each SQLite file; keyed by OS login unless
  `INVENTORY_UNDO_USER` overrides it). Select one or more changes
  (Ctrl/Shift-click; newest-first unwind) — scan addition, quantity/field
  edit, database move or delete — and press **Undo selected change(s)**.
  Undoing a scan/add that created a new product removes it; undoing an edit
  restores only the fields that edit changed; undoing a delete restores the
  full snapshot and, with cloud sync on, queues
  `POST /api/inventory/products/:upc/restore` so the cloud row is resurrected;
  undoing a move returns the product to its source database. A newer edit to
  the same field blocks the older undo with a conflict message (`Undo the
  newer edit(s) first`); a partial multi-undo stops at the first conflict and
  reports how many succeeded. History is isolated per user, keeps 20 rows per
  user/database, clears on Clear database and is not copied by database
  copies. Live Mode reports that undo is local-mode only (use the web app's
  Undo changes… there).
- **Stock recount warning** whenever shelf stock + back stock does not equal quantity on hand.
- **Audit lost tags** (known catalog items marked seen; amber missing-tag highlights) and **Audit product catalog** (existing UPCs ignored; new UPCs added with green highlights), plus an **Anomalies** popup split into **Missing tags** and **New items** sections; **Audit inventory** for units-on-hand counts.
- **Multi-select, bulk re-lookup, bulk +1/−1 quantity, bulk move to another aisle database, category rename/delete, quick category curation, CSV/JSON export, All databases view** and search.
- **Audit-hardened I/O** — quantity bounds (max 100,000,000), http(s)-only product image links, formula-neutralized CSV exports, and shelf/back stock kept in sync when setting quantities.
- **Undo changes…** — a per-user query window lists the last 10 edits in the current aisle database (scans, quantity/field edits, deletes, database moves) and supports selecting several entries to undo newest-first; newer edits to the same field block stale undos with a clear conflict message, and undoing a delete queues an explicit cloud restore so restored products come back on other devices too.
- **Sync Data / Live Mode / background cloud sync** against the shared multi-user D1 inventory at `store.example.invalid/inventory/`.

## Detailed features

- **Works with any HID barcode scanner** — no drivers, no vendor SDK.
- **Product lookup** from several free, no-API-key public databases (the
  Open Food Facts family, UPCitemdb, OpenGtinDB, Open Library) checked in
  order — the first source that has the product wins.
- **Quantity tracking** — every re-scan increments `quantity_on_hand`.
  Stock is split into **shelf stock** and **back stock**; scans add to shelf
  stock, absolute counts preserve back stock, and the product-details window
  warns when `shelf stock + back stock` does not equal quantity on hand so a
  recount can be done.
- **SRP, Cost and Vendor** — product entries carry numeric **SRP** and
  **Cost** plus a **Vendor** field; the desktop table displays SRP, Cost and Qty,
  the web table displays SRP, Cost and Vendor (Vendor after Cost, compact fixed
  widths),
  (the old manufacturer / model / color / currency / price-range / serving-size
  fields are removed). Opening a pre-change database automatically backs it
  up to `backups/<name>-pre-fields.db` and migrates `manufacturer`→`vendor`,
  old prices→`srp`, and the counted quantity→`shelf_stock` (with `back_stock`
  0). Newer databases also migrate in place to add the default
  `discontinued` flag (0 = active).
- **Discontinued products** — tick **Discontinued / no longer available** in
  the product-details window or the quick checkbox above the table (works on
  one or multiple selected rows). Discontinued products stay in the database
  with a `DISCONTINUED ·` prefix in the Product column, can still be edited,
  searched, exported and looked up, and remain available in case another
  vendor is found; uncheck to mark active again. The flag syncs with cloud
  sync/Undo history and is included in CSV/JSON exports.
- **Labeled databases** — one SQLite file per aisle/section/store, switchable
  from the GUI dropdown or with `--label` on the CLI; the GUI **Edit
  databases…** popup reorders, copies, renames, clears and deletes them
  (delete/clear ask for confirmation; Default is protected from rename/delete).
- **GTIN validation** with check digits; invalid scans are warned about but
  still recorded.
- **Editable entries** — double-click a product row to open an editable
  product-details window: every database field is a text entry; **Save
  changes** validates and writes back without closing (status shows Saved ✓),
  while **Save & close** validates, saves, and closes the window only on
  success (validation/save errors keep the window open so nothing is lost).
  Prices, quantity, and stock split are validated before write. Legacy
  allergens, ingredients, and nutrition fields remain stored, exported and
  synced, but are no longer shown/edited in the product-details window.
- **Quick category curation from the table** — click any Category cell in
  the main table (or use the “Category for selected product” dropdown) to
  pick or clear a preset category and save immediately, without opening the
  product-details window. The dropdown applies the chosen category to every
  selected row; for a brand-wide change select all matching rows and use
  the category dropdown for the selected row(s) or **Manage categories…** to
  rename the category itself across all local databases; use **Move to:** to
  move selected products to another aisle database.
- **Audit lost tags and Audit product catalog modes (toolbar toggles)** — the
  former audit mode is split into two mutually exclusive modes (both also
  mutually exclusive with Audit inventory). **Audit lost tags** curates a
  known catalog against the physical aisle: scanning an existing UPC marks it
  seen (no quantity change) and catalog items not scanned are highlighted
  amber as missing tags; unknown UPCs are skipped with a message directing
  you to Audit product catalog. **Audit product catalog** scans against the
  existing database for new items: existing UPCs are ignored (quantity
  unchanged); an unseen UPC is added once as an unknown placeholder (qty 1),
  highlighted green, and queued for lookup. Each mode stays ON across database
  switches/new databases and its button (`Audit lost tags: ON` /
  `Audit product catalog: ON`) plus window title show the active state.
  Highlights appear only in the matching mode (green new items in Audit product
  catalog, amber missing tags in Audit lost tags) and disappear in the default
  and Audit inventory modes. The **Anomalies** popup is split into two
  stacked sections — **Missing tags** (catalog items unscanned in Audit lost
  tags) and **New items** (UPCs added in Audit product catalog) — with a
  reset-marks action for the current database. Desktop Qt and legacy Tk match
  the web `/inventory/` workflow and messages.
- **Audit inventory mode (toolbar toggle)** — recount override flow with
  explicit confirmation: scanning an item already in the current database opens
  the **Override stock count** dialog showing the product, current Barcode
  Inventory stock split, Spoilage Tracker dated stock for that UPC and a **New
  overall units on hand** field (prefilled with current stock). Press
  **Review override (Enter)** to see **Confirm override stock count** — the
  current → new stock split and Spoilage Tracker dated total. Nothing saves
  until **Confirm override**; Cancel/Escape/click-outside/window close discard
  the count (there is no 5-second auto-save). Confirming writes the override and
  **automatically mirrors the new shelf/backstock/total into Spoilage Tracker
  lots** (existing dates/notes kept; decreases consume earliest-expiring lots
  first, increases extend the latest lot or create one from the newest date,
  untracked UPCs get placeholder lots dated `9999-12-31` with a verify-expiry
  note), then queues a background D1 spoilage sync. Only if the local spoilage
  store is unavailable/unwritable does it show **Spoilage check needed**: web
  opens a direct **Open Spoilage check ↗** link to
  `/spoilage/?inventory_check=UPC&shelf=S&backstock=B&total=N` (new tab on
  desktop, same tab on mobile) that opens the Spoilage inventory check with
  those totals prefilled; desktop opens the sibling Spoilage Tracker GUI via
  `spoilage_app.py --inventory-check UPC --shelf S --backstock B --total N`.
  If totals already match, the override saves and closes with no spoilage prompt.
  Scanning the next UPC while the entry field is focused queues it to open
  after the current override is confirmed/saved (it is not silently saved).
  Unseen UPCs are skipped (use Audit product catalog to add them). Mutually
  exclusive with Audit lost tags and Audit product catalog; stays ON across
  database switches/new databases.
- **Sync Data (top toolbar button)** — opens a dialog to sync this computer's
  local catalog copy with the shared cloud catalog (`https://store.example.invalid`):
  add local new items to cloud only, bring cloud new items into local only,
  merge both ways (recommended additive merge), override the cloud with the
  local catalog (push local deletes/moves/database changes after bulk
  reorganizing; cloud backup saved locally first), or wipe local (after
  automatic backup) and refresh from the cloud copy. Additive sync never
  overwrites existing rows/quantities, so multiple employees can use the
  system at once.
  Audit buttons now live on their own row below the database selector.
- **Live Mode (toolbar toggle)** — default OFF keeps the local SQLite database
  as the working copy (manual Sync Data, plus a safe additive cloud merge on
  app exit when cloud sync is configured). Turning Live Mode ON switches this
  desktop into a cloud-database client like the web app: cloud data mirrors
  into `databases/live-mirror/`, scans and edits go straight to the shared
  cloud D1 database, a background refresh runs every 30 seconds, and
  per-field conflict notices appear when the same field was edited/added on
  another device: edits to different fields merge cleanly, while conflicting
  fields are listed with your value, their value and editor (Keep existing
  data vs Force this add/edit). Turning Live Mode OFF returns to the
  untouched local databases.
- **Background cloud sync (auto-pull + outbox)** — in the default local mode,
  when cloud sync is configured (`cloud-sync.json`), the app keeps the local
  catalog in step with the shared cloud automatically: every 30 seconds it
  pulls the incremental cloud change feed (missing cloud items, databases and
  categories are added locally; cloud-tracked rows refresh when newer unless a
  local edit for that UPC is still queued), pushes additive local-only
  additions (databases, categories and products the cloud lacks — existing
  cloud rows and quantities are never overwritten), and replays local
  mutations (scans, field edits, absolute quantity sets, deletes) through a
  persistent outbox with idempotent `op_id`s and offline retry. The header
  shows `Cloud sync: …` status. Live Mode, Sync Data dialogs and `--db`
  single-file mode stay out of the adapter's way (it pauses for manual
  sync/Live Mode and stops on exit).
- **Resilient lookups** — unknown/new UPCs are written into the database
  immediately as `lookup_status = not_found` with their quantity, then
  enriched when the online lookup finishes; nothing can be lost while
  offline or while switching databases, and unknown rows can be re-looked-up
  later without losing counts.
- **Per-database ordered lookup queue** — rapid scans are queued and looked up
  one at a time in scan order; queues are kept per database and persisted in
  each database file, so switching databases, creating a new database, or
  restarting the app never drops a backlog — the old aisle's lookups keep
  finishing in the background while the new aisle starts its own queue.
  Flaky connections get brief automatic retries, so a scan is never dropped
  or overtaken by the next one.
- **Export** to CSV or JSON; search across UPC, title, brand and category.
- **Offline unit tests** for validation, scanner-burst detection and DB
  behaviour.

## How it works with a wireless scanner

Almost all wireless/USB barcode readers work in **HID (keyboard wedge)
mode**: pulling the trigger types the barcode digits exactly like a
keyboard, then sends **Enter**. No driver or special API is needed.

- **GUI** (`scanner_app.py`): modern-minimal Graphite + Teal desktop UI
  (PySide6/Qt 6 by default; the one-release legacy Tk escape hatch shares the
  light palette), with scanner bursts detected by keystroke timing (digits
  arriving milliseconds apart, ending with Enter) anywhere in the window
  except the Search box.
  You can also type/paste a code into the entry box and press Enter. New
  products are looked up in a background thread while you keep scanning.
- **CLI** (`barcode_scanner.py`): keep the `UPC>` prompt focused and scan;
  each barcode arrives as one input line. Also supports one-shot and batch
  modes.

> **One-time scanner setup:** make sure the reader is in **HID/keyboard
> mode** with an **Enter/Return suffix** enabled (the factory defaults on
> most readers already do both). Pair it over Bluetooth/USB and the computer
> sees it as a keyboard.

## Requirements

- Python **3.10+** (3.14 tested)
- **No third-party packages required** (stdlib only: `tkinter`, `sqlite3`,
  `urllib`, …)
- Optional: **Pillow** — if installed, the details window shows a product
  thumbnail
- A display server for the GUI (the CLI runs headless)

## Installation

```bash
git clone https://github.com/YOUR-ORG/barcode-inventory.git
cd barcode-inventory
```

Nothing to install. (If you want image thumbnails: `pip install pillow`.)

## Usage

### GUI

```bash
python3 scanner_app.py                          # default database
python3 scanner_app.py --label "Canned Goods"   # one labeled database (aisle)
python3 scanner_app.py --db /path/to/my.db      # explicit file outside databases/
```

GUI highlights: modern-minimal Graphite + Teal design with neutral surfaces,
restrained teal accent, semantic status colours, compact regular-weight
buttons, alternating table rows, **Database:**
dropdown + **+ New database** dialog for switching labels, an **Edit
databases…** popup for reordering, copying, renaming, clearing and deleting
databases, live search across
UPC/title/brand/category, double-click a row for a **streamlined editable product
details window** (description, **Save changes** writes back to SQLite; compact
**Image** button, GS1 lookup, thumbnail, inline re-lookup), and action buttons for
**↻ Re-lookup**, **+1/−1 Qty**, **Delete**, and **Export CSV/JSON** via
dropdown menu (the export filename follows the current label). Select multiple
rows with Ctrl/Cmd-click or Shift-click and press **↻ Re-lookup** — every
selected row is queued in on-screen order on the per-database FIFO lookup
queue (quantity unchanged; summary log reports queued/skipped). Click any
column heading to sort the table — first click sorts ascending (▲), a
second click sorts descending (▼); the chosen sort stays active as scans
arrive and the list refreshes.

### CLI

```bash
# Interactive: scan at the prompt
python3 barcode_scanner.py [--label NAME | --db PATH]

# One-shot / batch
python3 barcode_scanner.py [--label NAME] 012000161155 036000291452

# Stats, search, export, all databases
python3 barcode_scanner.py --databases
python3 barcode_scanner.py --label Beverages --stats
python3 barcode_scanner.py --label Beverages --search water
python3 barcode_scanner.py --label Beverages --export beverages.csv   # or .json
```

Interactive commands: a bare UPC/EAN records a scan; also `list`, `stats`,
`search <text>`, `qty <code> <n>`, `delete <code>`, `refresh <code>`,
`export <file>`, `databases`, `new <label>`, `use <label>`, `help`, `quit`.

## Labeled databases (one per aisle)

Each label is its own SQLite file under `databases/`, named after the label:
`Canned Goods` → `databases/canned-goods.db`.

- **GUI**: pick a label from the **Database:** dropdown (the order there is
  the saved order), or create one with **+ New database**. The **Edit
  databases…** button next to it opens a popup where you can:
  - reorder the list with **↑ Move up** / **↓ Move down** (saved to
    `databases/order.json`, so the dropdown and CLI listings follow it),
  - clone the selected database with **Copy database** — it gets the next
    free numbered name (`Chips` → `Chips 2`, then `Chips 3`, …; copying
    `Chips 2` continues the numbering),
  - rename the selected database (the `.db` file is renamed, data kept),
  - wipe all products with **Clear entries** (a confirmation dialog shows
    the product/unit counts; the database and its label are kept),
  - delete the selected database — the confirmation dialog shows the
    product/unit counts before deleting.
  The `Default` database can be reordered, copied and cleared, but is
  protected from rename and delete. Pending lookups are kept per database:
  switching or creating a new database keeps the old database's queue
  running and writes its results there — it never discards a scan.
- **CLI**: pass `--label "Canned Goods"` to any command, or use the
  interactive `new` / `use` / `databases` commands.
- `--db PATH` and `--label NAME` are mutually exclusive.
- With neither option, the `default` database is used: a legacy
  `inventory.db` next to the scripts is picked up automatically as
  "Default"; otherwise `databases/default.db` is created.

## Product information lookup

For each new (or previously unknown) code the public sources are checked
**in order**, and the first one that has the product wins — a "not found"
simply moves on to the next source:

| # | Source | Covers |
|---|---|---|
| 1 | [Open Food Facts](https://world.openfoodfacts.org) | food & drinks |
| 2 | [Open Beauty Facts](https://world.openbeautyfacts.org) | cosmetics & hygiene |
| 3 | [Open Pet Food Facts](https://world.openpetfoodfacts.org) | pet food |
| 4 | [Open Products Facts](https://world.openproductsfacts.org) | other products |
| 5 | [UPCitemdb](https://www.upcitemdb.com) (trial endpoint, ~100 lookups/day) | general retail: title, brand, vendor (from manufacturer), description, category, size, images |
| 6 | [OpenGtinDB](https://opengtindb.org) | general EAN database (free demo queryid; may be rate-limited) |
| 7 | [Open Library](https://openlibrary.org) | books — only queried for ISBN-13 codes (978/979) |

The Open * Facts sources are unlimited and keyless, so they come first (and
cover most groceries); UPCitemdb's small free daily quota is only spent when
all of them miss. `lookup_sources` records which source answered.

**Weights & measures are stored in English units.** When a lookup finds a
product, its imported `size` is converted automatically
from metric to US customary units before it reaches the database — e.g.
`28 g` → `1 oz`, `170 g` → `6 oz`, `330 ml` → `11.2 fl oz`, `2 L` →
`67.6 fl oz`, `16 oz`-and-up → pounds (`3000 g` → `6.6 lb`). Strings that
already carry an English measure are normalised and lose their redundant
metric part (`170 g / 6 Oz` → `6 oz`, `5 oz (142 g)` → `5 oz`,
`1 portion (30 g)` → `1 portion (1.1 oz)`). Conversion is idempotent and
only applies to imported lookup data — manual edits are kept exactly as you
type them.

**Brands are normalized on import too** — every lookup's `brand` lands in one
house style: trimmed/collapsed spacing + consistent Title Case (`KETTLE BRAND`
→ `Kettle Brand`, `living intentions` → `Living Intentions`, `The GOOD Crisp
Company` → `The Good Crisp Company`, `BOOM CHICKA POP` → `Boom Chicka Pop`).
Short acronyms (`USA`, `SA/NV`, `P&G`) and deliberate mixed-case names
(`LesserEvil`, `PopCorners`) are preserved; small connectors stay lowercase
(`Party Of` → `Party of`, `Snyder's of Hanover`); curly apostrophes become
straight and a stray ` s` becomes `'s` (`Mark’s` → `Mark's`, `Barbara s` →
`Barbara's`). Manual edits through the details window are kept as typed.

**Categories are a curated preset list.** The `category` field is chosen from
a dropdown of **60 general grocery-store categories** (`Baby & Toddler` …
`Yogurt`, alphabetized). Provider-imported categories are kept only when
they exactly match a preset — otherwise the category stays blank for you to
pick from the dropdown (the details dialog refuses non-preset values on
save). Need a new category? Use **＋ Add category** next to the Search box:
it amends the shared category list (`databases/categories.json`) which feeds
every database's dropdown; names are normalized (Title Case, collapsed
spacing) and duplicates are refused. **Manage categories…** lists every
registry + orphan category with usage counts across local databases and lets
you rename or delete it: rename updates all products using that name (and
queues one cloud `category-rename` op); delete is refused while any product
still uses it, so reassign those products first using the category cell/details dialog or Manage categories. To move whole products between aisles use **Move to:**.
Renamed/deleted built-in defaults stay changed because the saved category
list is now authoritative; cloud category tombstones update other desktops'
registries during sync. The existing Chips database was remapped to presets —
  `Chips & Crisps` (106), `Popcorn, Puffs & Pretzels` (38),
`Cheese` (2), `Crackers` (2), `General Merchandise` (1).

**New items auto-categorize on import.** When a lookup finds a product,
`infer_category()` resolves a preset category for it in this order:
1. exact preset name in the provider category (including `>` breadcrumb
   segments);
2. keyword rulebook scored over title / provider category / brand — the
   provider category is *conformed* to the nearest preset (`Corn chips` →
   `Chips & Crisps`, `Dairy Products > Cheese` → `Cheese`, `Snack Foods >
   Popcorn` → `Popcorn, Puffs & Pretzels`) and the product name resolves
   items without a usable category (`Orange Juice` → `Beverages`, `Frozen
   Blueberries` → `Frozen Fruit`, `Dry Dog Food Chicken` → `Pet Food &
   Supplies`);
3. description as a last fallback;
4. if nothing resolves, the category stays **blank** until you pick one from
   the dropdown or add a new category from the main screen.

Specifics beat generics (`cheese puffs` before `cheese`, `chips` before
`salt`, bakery before produce), and OFF's `Food, Beverages & Tobacco …
Fresh & Frozen Vegetables` taxonomy paths don't trigger false hits.

### GS1 Verified lookup (GTIN-14 correction, manual assist)

GS1's public **Verified by GS1** search on gs1.org is not a keyless API:
queries sit behind a Terms-of-Use dialog and Google reCAPTCHA (max 30
queries per 24 h), and programmatic API access is only sold through GS1
member organisations. So the app cannot query GS1 automatically — but it
does the GTIN correction for you:

- A UPC-A that GS1 matches as GTIN-14 is zero-padded automatically:
  `850077328084` → `00850077328084`. `gtin14()` / `gs1_verified_url()` in
  `inventory_db.py` produce the canonical form.
- When no provider finds a code, the Activity Log (GUI) and the CLI print
  the GS1 link for the padded GTIN:
  `https://www.gs1.org/services/verified-by-gs1/results?gtin=00850077328084`
- **GS1 lookup ↗** in the product details window opens that page in your
  browser (accept the terms / solve the captcha to see brand, product
  description, net content and the global product category). External
  details/GS1 links use the system browser or injected URL opener and never
  launch Spoilage Tracker; the spoilage deep-link callback is only used by
  Audit inventory override checks.
- Log the GS1 **Global product category (GPC)** in the **GS1 category
  (GPC)** field of the details window — it lives in the `gpc_category`
  column (searchable, exported to CSV/JSON) alongside the provider
  `category` for cross-referencing. Older databases gain the column
  automatically when opened.
- CLI: `python3 barcode_scanner.py --gs1 850077328084` (or `gs1 <code>` at
  the interactive prompt) prints the same URL.

If no source knows the code (or the network is down), the scan is still
saved with `lookup_status = not_found` and the quantity incremented.
Re-scan the item later (or use **Re-lookup selected**) and the details fill
in without losing your count.

**Lookup queue (GUI):** lookups run in a single background worker, one
scan at a time in the exact order they were scanned (FIFO), with jobs tagged
by database. Every unknown/new scan is saved immediately as an unknown row
(UPC + quantity) and its lookup is queued — so the UPC is already in the
database before the network answers. Queues are kept **per database** and
stored in each `.db` file (`pending_lookups` table): switching to another
database or creating a new one does **not** clear the backlog — the old
database's lookups keep finishing and write into that old database while the
new database gets its own queue, and pending lookups resume on restart. The
header shows per-database progress, e.g. `Lookup queue: Chips — 3 pending` or
`Lookup queue: 4 pending (Chips 3 · New aisle 1)`. The cloud `/inventory/` web
app mirrors this queue in D1 (`inventory_lookup_queue`) with the same
placeholder-first, per-database persistence semantics (see
`spoilage-tracker/web/README.md`). If the connection is
spotty, a lookup that failed due to network errors is retried briefly (up to
3 attempts) before staying unknown; a clean "not found" from all sources is
kept as an unknown row with its quantity. Scanning the same queued code
again immediately increments its quantity instead of starting a second
lookup.

**Audit lost tags mode (GUI):** press **Audit lost tags** on the toolbar to
mark known catalog items as seen while walking the aisle. Each scan checks
the current database by UPC: an existing item is marked seen (no quantity
change, no lookup); an unknown UPC is skipped with a log message directing
you to Audit product catalog. Once any catalog item is marked seen, unscanned
catalog items are highlighted amber (`audit-missing`) as missing tags. The
button turns highlighted (`Audit lost tags: ON`) and the window title appends
`AUDIT LOST TAGS` while active. Marks persist per database across database
switches/new databases and reset with **Anomalies** → **Reset audit marks**.

**Audit product catalog mode (GUI):** press **Audit product catalog** on the
toolbar to scan for new items against the existing database. Existing UPCs
are ignored (no quantity change, no lookup). A new UPC is added once as an
unknown placeholder with qty 1, highlighted green (`audit-new`), and queued
for that database's persistent lookup queue. The button shows
`Audit product catalog: ON` and the window title appends
`AUDIT PRODUCT CATALOG`. Switching to either other audit mode clears this one
(both catalog modes and Audit inventory are mutually exclusive).

**Anomalies:** opens a popup split into **Missing tags** (existing catalog
items not scanned during Audit lost tags, amber) and **New items** (UPCs added
during Audit product catalog, green), each with its own count, empty-state
hint and table; **Reset audit marks** clears both lists for the current
database. Legacy Tk and Qt dialogs share the split layout; the web
`#anomaliesModal` has matching two-section markup.

**Audit inventory mode (GUI):** press **Audit inventory** on the toolbar (green
`Audit inventory: ON`; window title appends `AUDIT INVENTORY`). Scanning a UPC
that exists in the current database opens the **Override stock count** dialog
showing the product, current Barcode Inventory stock split, and the local
Spoilage Tracker dated stock read from the sibling `spoilage-tracker/spoilage.db`
(via `spoilage_bridge.py`; `SPOILAGE_STORE`/`SPOILAGE_TRACKER_DIR` can override
the path). The **New overall units on hand** field is prefilled with current
stock. Press **Enter / Review override** to switch to **Confirm override stock
count**, which shows the current → new total and shelf/backstock split plus
Spoilage Tracker dated stock. Nothing is written until **Confirm override**
(replacement absolute count; Enter alone only reviews). **Cancel**, Escape,
window close and turning the mode off discard unconfirmed changes; there is no
5-second auto-save. Confirming writes the override and reconciles the local
Spoilage Tracker lots automatically (dates/notes kept; FIFO decrease,
latest-lot increase, placeholder `9999-12-31` lots for untracked UPCs) and
schedules a background cloud spoilage sync. Only if the local spoilage store is
unavailable or cannot be written does it show **Spoilage check needed** with
**Open Spoilage Tracker check ↗**, which launches the sibling desktop
`spoilage-tracker/spoilage_app.py --inventory-check UPC --shelf S --backstock
B --total N` directly into its Inventory check dialog with those location
totals prefilled. If totals match, the dialog closes with no spoilage prompt.
Scanning the next UPC while the entry field is focused queues it to open after
the current override is confirmed/saved. Unknown UPCs are skipped with a log
message (add them in Audit product catalog mode). Audit inventory, Audit lost
tags and Audit product catalog are mutually exclusive and the active mode
persists across database switches/new databases.

## Sync Data (computer ↔ shared cloud catalog)

The **Sync Data** button on the top toolbar (next to the database selector)
opens a modal asking how the local catalog copy should sync with the shared
cloud catalog served by `https://store.example.invalid`:

| Mode | Effect |
|---|---|
| **Merge both ways (recommended)** | Add local new items/databases/categories to cloud (missing rows only), then bring cloud new items into local. Existing items and quantities on either side are never overwritten. Cloud rows with a pending local delete/move outbox op are skipped. |
| **Override cloud with local (push deletes & moves)** | Make the cloud catalog match this computer: local products write/overwrite cloud (preserving moves into destination databases), cloud-only products and extra cloud databases are soft-deleted, and cloud lookup queue entries for locally-found items are cleared. Backs up the cloud export to `databases/backups/sync-override-cloud-<timestamp>.json`, clears the outbox and records new cloud revisions locally. Use after bulk reorganizing/pruning locally. |
| **Add local new items to cloud only** | Upload rows/databases present locally but missing from cloud. Existing cloud rows (including quantities and soft-deleted tombstones) are skipped. |
| **Bring cloud new items into local only** | Download active cloud rows/databases missing locally. Existing local rows are preserved. |
| **Wipe local & refresh from cloud** | Back up `databases/*.db`, `order.json`, `categories.json` to `databases/backups/sync-refresh-<timestamp>/`, then completely replace the local catalog with the active cloud copy. Cloud is untouched. |

- **Configuration:** the dialog stores the cloud URL + sync token in the
  git-ignored `cloud-sync.json` (mode `0600`) next to the script; see
  `cloud-sync.example.json`. Environment overrides:
  `BARCODE_SYNC_URL`, `BARCODE_SYNC_TOKEN`, `BARCODE_SYNC_CONFIG`,
  `BARCODE_SYNC_ACTOR` (employee/operator label, `X-Actor`),
  `BARCODE_SYNC_DEVICE` (device/machine label, `X-Device`; defaults to the
  computer hostname). Both labels appear in the cloud activity log.
- **What is sent:** local database metadata + product rows in batches of 80
  via `POST /api/sync/inventory/add` (additive server-side only), override mode
  via `POST /api/sync/inventory/override` (full upsert + `delete_keys` /
  `delete_databases` soft-deletes), and cloud data via
  `GET /api/sync/inventory/export`. Additive writes use
  `INSERT OR IGNORE` / `ON CONFLICT DO NOTHING`, so they are safe while other
  employees are scanning/editing; a local copy with stale quantities cannot
  overwrite cloud values. Override mode is explicit and admin-gated; it saves
  the pre-override cloud export as a local JSON backup first.
- **Multi-user rule:** the inventory app, spoilage app, and shared D1
  database are intended for multiple employees at once. Web apps refresh
  cloud state every 30 seconds; cloud scan writes use an atomic SQLite
  `INSERT ... ON CONFLICT DO UPDATE` so concurrent scans of the same new UPC
  cannot collide or lose counts. Desktop Sync Data is manual and additive; in
  local mode the background auto-pull/outbox adapter (below) additionally
  keeps the desktop copy fresh and pushes local mutations idempotently.
- **Testing:** desktop cloud-sync client lives in `cloud_sync.py` and the
  background adapter in `cloud_agent.py`; local `cloud_sync`/`cloud_agent`
  tests use temporary registries and an in-memory fake cloud, and the Sync
  Data dialog runs network I/O on a worker thread with a queue polled by
  Tk's `after`.

## Live Mode (desktop as a cloud client)

Default mode is local-first: the SQLite files under `databases/` are saved on
every scan/edit, cloud uploads are manual via **Sync Data**, and closing the
program performs a best-effort additive cloud merge when `cloud-sync.json` is
configured (so unsynced additions/new cloud items meet at exit; cloud rows are
never overwritten).

Press **Live Mode** on the top toolbar to switch into cloud-client mode:

- The desktop builds a disposable mirror under `databases/live-mirror/` from
  `GET /api/sync/inventory/export`; the original local databases are not
  touched.
- Scans call `POST /api/inventory/scan` through a background FIFO worker (UI
  scanner input stays responsive); product edits, inline categories, quantity
  amendments, Delete and Audit inventory stock saves call the cloud API with
  optimistic `base_rev` checks.
- A worker refreshes the mirror from the cloud every **30 seconds** (and after
  queued lookups) unless a dialog is open; other devices' additions and edits
  appear automatically.
- **Conflict alerts:** if the server returns HTTP 409 (`conflict`), a modal
  alert says the item is being edited/added elsewhere and lists each
  conflicting field (yours vs theirs, editor, time). Only changed fields are
  sent with `base_fields` baselines, so another device's edit to an unrelated
  field merges automatically (the save notice reports it). Choose **Keep
  existing data** (default; keeps the other device's values for conflicting
  fields, adopts the server row and still saves your non-conflicting fields)
  or **Force this add/edit** (retries with `force:true` + the latest
  revision). Same behavior covers simultaneous scanner additions of the same
  new UPC; known-product scans increment atomically without a base rev.
- Attribution/device labels: cloud requests carry `X-Actor` from `"operator"`
  in `cloud-sync.json` (env `BARCODE_SYNC_ACTOR`; defaults to `desktop-sync`)
  and `X-Device` from `"device"` (env `BARCODE_SYNC_DEVICE`; defaults to the
  hostname). Set e.g. `"operator": "Zack"` and `"device": "Front counter PC"`
  per machine. The machine uses the admin `SYNC_TOKEN`; per-employee
  accounts/roles apply to the web tools.
- Database/category management and manual Sync Data are disabled while Live
  Mode is on; exit Live Mode to return to local SQLite. The button turns green
  (`Live Mode: ON`) and the window title appends `LIVE MODE`.

## Background cloud sync (auto-pull + outbox)

In the default local mode the app runs one background daemon thread
(`cloud_agent.py`) whenever `cloud-sync.json` is configured and the registry
is the default `databases/` folder. It keeps the local-first catalog
participating in the shared multi-user cloud without manual clicks:

- **Auto-pull (every ~30 s):** calls `GET /api/sync/changes?since=<rev>` with
  a cursor persisted in `databases/cloud-sync-state.json`. Missing cloud
  databases (creating the local SQLite file), categories and products are
  added locally; cloud-tracked rows (local `rev` > 0) adopt newer cloud rows
  when no local mutation for that UPC is pending in the outbox; identical
  pre-existing rows are linked to the cloud revision; divergent local-only
  rows (`rev` = 0) are never overwritten, and cloud tombstones only remove
  cloud-tracked rows.
- **Additive push:** uploads local databases, categories and product rows
  that the cloud does not have yet (`POST /api/sync/inventory/add`, batches
  of 80). Existing cloud rows, quantities and tombstones are never
  overwritten. Pending scan deltas are subtracted from the pushed snapshot
  quantity so the queued scan operations still apply exactly once (and queue
  the cloud lookup).
- **Outbox:** every local mutation made in the GUI's current database —
  scans, product field edits, absolute quantity sets, moves between aisle
  databases, deletes and restores — appends an op with a unique `op_id` to
  `databases/cloud-outbox.json` and is replayed in order through the cloud's
  existing mutation endpoints (`POST /api/inventory/scan` atomic increment
  without a base revision, `PATCH/DELETE /api/inventory/products/:upc?db=`,
  `POST /api/inventory/products/:upc/move?db=`, `op_id` dedupe server side).
  Moves omit `base_rev` for locally-owned (rev 0) rows, carry the local
  destination snapshot so local edits survive, and retry once with `force` on
  a stale-revision conflict; additive pull/merge skips keys with pending
  delete/move ops so moved/deleted rows are not resurrected. Use **Sync Data →
  Override cloud with local** after bulk reorganization to push all local
  deletes/moves/database changes to the cloud. Product field edits record only the changed fields plus their
  original `base_fields` baselines; if another device changed the same field,
  the outbox keeps the cloud value for the conflicting field (adopts it
  locally), replays any non-conflicting fields, and logs an Activity warning;
  edits to different fields merge. Repeated scans of the same UPC coalesce
  into one delta; deleting an
  item supersedes its queued scan/edit ops. Bulk quantity changes write the
  local rows under one agent lock and persist the outbox once
  (`SyncedInventoryDB.set_many_quantities` → `CloudAgent.enqueue_edits`),
  skipping rows already at the target quantity. The agent flushes up to 40
  leading distinct `qty` ops per batched
  `POST /api/inventory/products/quantity-batch` request (falling back to
  individual PATCHes against older Workers), reports
  `Cloud sync: syncing — N queued` progress, and yields between batches when
  paused for manual **Sync Data**, so large bulk edits drain quickly and Run
  Sync does not freeze. Offline or 5xx failures keep the
  queue and retry with backoff across app restarts; a 401/403 keeps the queue
  and shows an auth warning (fix the token in Sync Data); explicit 4xx
  rejections or rows deleted on the cloud are dropped with an Activity Log
  warning. Desktop changes carry `X-Actor` (`operator`) + `X-Device`
  (`device`) labels from `cloud-sync.json`.
- **Status and coordination:** the header shows a compact `Cloud sync: …`
  badge (synced time, queued count, offline/auth error). The adapter pauses
  while manual **Sync Data** runs (from its worker thread) and while **Live
  Mode** is on, and stops before the exit merge/close. `wipe_local_refresh`
  resets the cursor and clears the outbox because local then equals cloud.
  `BARCODE_SYNC_INTERVAL` (or `ScannerApp(..., sync_interval=)`) overrides
  the 30 s pull interval; tests can pass `sync_background=True` with a temp
  registry (`--db` mode stays offline).

## Database schema (`products` table, SQLite)

`upc` (PK) · `title` · `brand` · `vendor` · `description` ·
`category` · `gpc_category` · `size` · `image_url` · `srp` · `cost` ·
`shelf_stock` · `back_stock` · `discontinued` (0/1) · `allergens` ·
`ingredients` · `nutriments` (JSON) · `lookup_status`
(`found`/`not_found`) · `lookup_sources` · `quantity_on_hand` ·
`last_scanned_at` · `created_at` · `updated_at` · cloud sync
`rev`/`created_by`/`updated_by` columns.

`shelf_stock + back_stock` should equal `quantity_on_hand`; the details window
shows a recount warning when they differ.

Each database also has an internal `pending_lookups` table (`id`, `upc`,
`queued_at`) holding pending lookup markers so unfinished queues resume
after switching databases or restarting the app.

`databases/cloud-sync-state.json` (change-feed cursor + cloud key/index) and
`databases/cloud-outbox.json` (pending cloud mutations) are runtime files next
to the SQLite databases and are git-ignored with the rest of `databases/`.

## Project structure

| File | Purpose |
|---|---|
| `scanner_app.py` | Desktop GUI launcher: PySide6 (Qt) UI with modern-minimal Graphite + Teal theme; legacy Tk `DetailPopover` escape hatch shares the light palette; scanner-burst detection, product table, database switching, Audit modes, Sync Data dialog, Live Mode, background cloud-sync status, export |
| `cloud_sync.py` | Desktop ↔ shared D1 catalog sync: additive push/pull/merge, authoritative override push (deletes/moves/databases + cloud export backup), backed-up wipe refresh, sync state + outbox persistence helpers (`reset_sync_state_after_wipe`) |
| `cloud_agent.py` | Background local-mode auto-pull + outbox adapter (`CloudAgent`, `SyncedInventoryDB`) |
| `barcode_scanner.py` | Terminal CLI: interactive scanning, one-shot mode, export/stats |
| `inventory_db.py` | SQLite layer + UPCitemdb/Open Food Facts lookup + GTIN validation |
| `test_inventory.py` | Offline unit tests (validation, burst detection, DB behaviour, cloud sync adapter) |
| `databases/` | Labeled SQLite databases (created at runtime, git-ignored) |

## Tests

```bash
python3 -m unittest test_inventory -v   # 179 offline tests, incl. mocked-HTTP lookup mapping, burst/keyboard queue integration, bulk re-lookup/delete/qty/move selection, all-databases view, data-quality reports/enrichment core + Xvfb GUI, workflow client/UI + per-aisle permissions + Xvfb GUI, schema migration, category registry rename/remove + cloud category sync, discontinued flag, manually-populated right-click bulk actions, multi-select undo history, bulk outbox batching/pause/conflict sync, stock warning (also runs under pytest if installed)
# Qt UI (PySide6 venv, offscreen): inventory_qt/tests 194, suiteqt/tests 54
```

## Troubleshooting

- **Scans type into the wrong place (GUI)**: click the main window first; the
  Search box intentionally ignores scanner bursts.
- **Nothing happens when scanning**: check the reader sends an Enter suffix
  and is in HID mode; test it in a text editor first.
- **Lookup always says not found**: the free APIs are rate-limited and have
  partial coverage. Unknown items are kept and can be refreshed later.
- **No thumbnail in the details window**: install Pillow.

## Notes & limits

- Lookup coverage depends on the free APIs: grocery/food items are well
  covered by Open Food Facts, general retail by UPCitemdb.
- The UPCitemdb trial endpoint is rate-limited; heavy bulk scanning may hit
  limits. Unknown items are saved and can be refreshed later.
- For very heavy use, UPCitemdb offers keyed endpoints; add a key by
  changing `UPCITEMDB_URL` in `inventory_db.py`.

## License

Licensed under the GNU Affero General Public License (AGPL) v3.0 or later — see the [LICENSE](LICENSE) file.
