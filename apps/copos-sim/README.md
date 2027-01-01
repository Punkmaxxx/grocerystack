# CoPOS Sim (clean-room test double)

A **local, blue-screen clone of the CoPOS terminal** and a **clean-room test
double of CoPOS data interfaces** for testing the
[copos-bridge](../copos-bridge) translation layer and viewing your own catalog
in CoPOS terms — without touching real store data or a real CoPOS server.

> **Not affiliated with CoPOS.** Built only from CoPOS's publicly published
> templates, manual and knowledge-base screenshots. No CoPOS code, binaries,
> templates or proprietary data are included. It is a test harness, not a POS.

The GUI is styled after real CoPOS terminal screenshots: deep royal-blue
screen, white monospaced text, cyan active input fields, `[4.1]` /
`>>> Title <<<` headers, a numeric command prompt and the light `You Can:`
choice bar at the bottom.

Desktop entry point: `sim_app.py` (PySide6 by default; legacy Tk via
`--legacy-tk` / `GROCERY_UI=tk`); CLI companion `copos_sim_cli.py`.

## CoPOS 4.4 reference pages + key commands + two-system audit (2026-12-31)

- **Same key commands on local Qt, local Tk and web:** `F10` Help, `.v` Version/License, `.o` export filenames, `ON` signed-on/station status, `13` / `controller` / `Ctrl+Alt+F2` Controller (server console), `.q`/`12` log out. Typing a CoPOS option path such as `9.8`, `10.20`, `13.1` opens the matching screen from any prompt.
- **Public reference pages** (clean-room, from the CoPOS 4.4 public corpus snapshot — no vendor files bundled, no live server/network touched): 4.11 employees, 6.21 export items, 6.26 ingredients, 8.8.1/8.8.2 TPR, 8.9.8/8.9.9 sale/price file processing, 9.4 devices, 9.5 stations 100-114, 9.8 paths/USB, 9.15 daily export table, 9.16 email export tables, 9.20 path map, 9.22 MPMTS, 9.24 custom templates, 10.5 CoSAT, 10.14 remote register, 10.17 rename files, 10.20 controller status, 10.28 channel #115, 10.30 USB list, 10.31 Companion, 11.10 export filenames, 13.1-13.6 Controller.
- **3.21 Daily Sales (Movement) By Item** export (`DAILYMOVEMENT.TXT`) on local and web, in the bridge's 43-column movement format (net Qty Sold; Qty Spoiled 0 without a waste stream). Local CLI: `export daily --from-date 2026-12-19 --to-date 2026-12-19`.
- **10.10 App ↔ CoPOS Catalog Audit** report compares App source vs CoPOS items (exact + PLU aliases): app-only items, CoPOS-only items/movers, cost/SRP/description mismatches — each with the existing bridge/Populate next step. Works read-only in App mode.

## PySide6 desktop UI (default)

`sim_app.py` launches the PySide6 (Qt 6 Widgets) port in `copos_sim_qt/` by
default; the data/logic modules (`copos_sim_db.py`, `copos_sources.py`,
`copos_codec.py`, `copos_xlsx.py`) are reused unchanged and `copos_sim_qt/`
only replaces the UI layer (blue-screen CoPOS QSS) while sharing the vendored
`suiteqt/` framework with the other Grocery Suite desktop apps.

- **Full desktop parity**: menu/command/alias resolution, register ring/qty/
  price override/tenders/returns/void/price check, items CRUD/search/sort/
  merge, categories/locations/inventory/pricing/reports/import/export/backup/
  counts/replace-text/constants/calculator/help, read-only App source refusal
  on every write, source switch (read/write CoPOS SQLite vs read-only App view).
- **One-release Tk escape hatch**: `python3 sim_app.py --legacy-tk …` or
  `GROCERY_UI=tk python3 sim_app.py …` runs the legacy Tk simulator; existing
  flags/defaults stay (`--db`, `--demo`, `--today`, `--app-db`, `--source`;
  default `copos-sim.db` and sibling `barcode-inventory/databases`). If
  PySide6 cannot be imported the launcher warns and falls back to Tk.
- **Workflow polish (Qt-native)**: QSettings window state persistence; item
  search match counts + `Ctrl+F`/`Esc`/`F5` shortcuts; Help→Keyboard shortcuts
  and Help→Health & diagnostics local report.
- **Table UX + parity fixes**: per-cell item Status pills, Ctrl+C + context
  menu copy (Copy UPC / row TSV / selection TSV), non-blocking toasts, and
  consistent Interactive heading widths (no conflicting Stretch on register
  tables); a cart line whose item is deleted no longer breaks totals (shows
  `removed`). The 4.1 item list uses ExtendedSelection (Ctrl/Shift-click):
  **Delete** removes all selected items after one confirmation and the
  right-click menu offers **Delete selected** / **Export selected as CSV…**
  (also testable via `export_selected_items_to(path)`).
- **Layout**: `copos_sim_qt/` (`app.py`, `copos_bridge.py`, `copos_models.py`,
  `copos_style.py`, `tests/`), shared `suiteqt/` + `suiteqt/tests/` (framework,
  workflow UI, cross-app integration; CoPOS scenarios skip when sibling repos
  are absent).
- **Tests**: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s
  copos_sim_qt/tests` (**39/39**) and `… -s suiteqt/tests` (**54/54**). Needs
  PySide6. `test_copos_sim.py` (**44/44**, `xvfb-run -a python3 -m unittest
  test_copos_sim -q`) keeps guarding the data layer and legacy Tk UI.
- **Packaging**: Linux `.deb` adds the PySide6 runtime
  (`python3-pyside6.*` packages or vendored `PySide6-Essentials` + xcb/EGL
  libs); Windows builds use PyInstaller onedir + per-user Inno Setup on a
  Windows CI runner (no cross-compile).

## Web version

The same clean-room simulator is also available as a web app in the
`spoilage-tracker` repo's Worker/D1 site at **https://store.example.invalid/co-pos/sim/**
(portal at `/co-pos/`, linked from the home page and the Spoilage/Inventory nav
bars):

- **Blue-screen browser UI** — main menu, prompt (`Job =>:` / `Option =>:`),
  choice bar and screens 1 Register, 3 Reports, 4.1 Items, 4.2 Categories,
  4.6 Locations, 6.1.2 Counts, 8.1 Price & Sale editor, 8.2 Margin calculator,
  9.1 Store constants, 9.8 Status/valuation, 10.6 Import/Export, 11 Help; Esc
  goes back/closes dialogs.
- **Shared cloud store + switchable read-only App view** — own cloud D1
  `copos_*` tables (migration `0010_copos.sql`, no store data seeded) or a
  live read-only derived view over the same cloud Barcode Inventory catalog as
  `/inventory/`.
- **Parity highlights** — server-side item search/sort/paging with clickable
  heading sort ▲/▼, item/category/location editors, register sale/return with
  sale windows + tax + member discount, reports, counts, price editor, store
  constants, CoPOS file exports, TXT/ITMCAT/IPTMP/XLSX imports (browser XLSX
  reader, chunked uploads) and a shared login cookie with the other site apps.
- **Web parity update (2026-12-28)** — web simulator now matches desktop reports (movement/returns/missing-cost/on-sale), exports movement + TLOG, imports sale (SA######.TXT) and location files, merge items/categories, replace text, 8.9 price/sale file processing, JSON backup download, disk usage, item count, department list, desktop-congruent menu labels and informational scope pages. Remaining platform differences: backup is a JSON snapshot (not SQLite) and movement/TLOG are export/report outputs, not import files; one tax rate for all taxable classes; cloud D1 replaces the local `copos-sim.db`. The desktop app in this repo remains the full local
  SQLite path (PySide6 GUI by default, legacy Tk escape hatch; the XLSX reader
  is mirrored in `spoilage-tracker/web/public/co-pos/lib/xlsx.js`). Web implementation and
  API docs live in `spoilage-tracker/web/README.md` → "CoPOS area".

**Clean adapter contract:** field mappings, file templates, synthetic fixture packs and the reversible pre-write backup/ledger/restore contract live in [`../copos-bridge/docs/ADAPTER_CONTRACT.md`](../copos-bridge/docs/ADAPTER_CONTRACT.md) (GitHub: https://github.com/YOUR-ORG/copos-bridge/blob/main/docs/ADAPTER_CONTRACT.md).

**Current tests (2026-12-21):** simulator `test_copos_sim.py` **44/44**; companion bridge `test_copos_bridge.py` **50/50** + integration **1**; sibling web suite `spoilage-tracker/web` **89/89** (Worker `REDACTED-DEPLOYMENT-ID`, shell `spoilage-tracker-shell-v46`).

## Shared workflow user permissions sync (2026-12-30 — latest)

- Synced canonical `suiteqt/workflow_ui.py` from `pyside6-conversion` so the simulator workflow Users dialog shows the grouped per-user permission toggles/reset behavior. No simulator logic change; tests **44/44** (6 skipped), Qt **39/39**.
## Alphabetical reference database list (2026-12-29)

- `copos_sources.AppCatalogSource._ordered_db_paths` ignores legacy `order.json` and orders reference database labels alphabetically (case-insensitive), so desktop and web simulator source/database dropdowns are A–Z. The shared `/api/copos/app-source` query sorts `label COLLATE NOCASE`.
- Tests: `test_copos_sim.py` **44/44** (6 skipped; new `test_app_source_database_labels_are_sorted_alphabetically`).

## Features

- **Blue-screen CoPOS terminal clone** — main menu, register, item/category/location/inventory/pricing/reports/system/other screens with published CoPOS layout and commands.
- **Two switchable sources** — read/write simulator SQLite database or a strictly read-only view over your `barcode-inventory` labeled aisle databases.
- **Register + sales history** — scan/PLU/quantity ringing, returns/voids, cash/card tender, price check and sales reports.
- **PLU reference lookup** — `find_item()` resolves 5+ leading-zero local UPCs to CoPOS PLU codes, including scale-style trailing-digit references (`000000800235 → 80023`, `000000506670 → 50667`) in addition to last-3–6-digit suffix matches.
- **Full catalog operations** — item/category add/edit/delete/merge, `.PLU` auto-numbering, locations, replace-text, periodic counts and CoPOS-file import/export.
- **Shared import/export formats** — ITEMS, ITMCAT, IPTMP pricing, sale files, inventory counts and TLOG for round-trip testing with `copos-bridge`.
- **Current barcode-inventory fields in App mode** — Vendor, SRP, Cost, stock and sizes mapped into CoPOS item views; legacy rows still read via price fallback.
- **Read-only source for inventory "Populate from CoPOS…" desktop fallback** — `../copos-sim/copos-sim.db` is opened SQLite `mode=ro` by `../copos-bridge/translator.py` `lookup_copos_items(...)` (no writes; bytes verified unchanged in tests); the dialog matches item `code`/`alt_code` and shows live CoPOS fields against local inventory. Cloud web uses `copos-tracker-db` via `/api/copos/bridge/lookup` instead.
- **Clickable column sorting** — click any heading in Items, Categories, Inventory or Locations to sort ascending; click again for descending. Numeric columns (cost, SRP, QOH, margin, Int#, linear feet) sort numerically, blanks always stay last, headings show ▲/▼, and sort state persists across search/refresh/source switches. Sorting runs over all filtered rows *before* the 3,000-row GUI display cap.
- **Keyboard-friendly navigation** — Enter/keypad-Enter submits prompts and Esc walks back through the menu hierarchy.
- **Fast bulk import** — linear item import (~5,000 rows ≈ 0.6 s), capped GUI tables and headless CLI companion.

## Two data sources (switchable)

CoPOS's real terminal reads one database. This simulator has two sources and a
**SOURCE bar** at the top of every screen to switch between them:

| Source | What it reads | Writes |
| --- | --- | --- |
| **CoPOS database** (default) | the simulator's own SQLite database (`copos-sim.db` / `--db`). Import large store CoPOS exports here, ring sales, edit items/prices/counts. | read/write |
| **App database (READ-ONLY)** | your `barcode-inventory` labeled SQLite databases (`../barcode-inventory/databases`, `--app-db DIR`, or `$BARCODE_DB_DIR`): every aisle DB becomes one unified CoPOS item list with a `Source DB` column. | read-only — sales, edits, imports and backups are disabled in this mode |

Switching sources re-renders the current CoPOS screen with the other database:
import your store's CoPOS exports into the CoPOS database, view them as CoPOS
items, then switch to App database to see your app's catalog in the same item
database / categories / inventory / reports screens ("conversely").

### App-database → CoPOS field mapping (read-only view)

| CoPOS field | Source in barcode-inventory `products` |
| --- | --- |
| Item Code | `upc` (UPC/EAN or `.PLU` kept as-is; duplicates across aisles deduplicated by canonical GTIN, preferring the row with stock > 0, then a usable price, then first database) |
| Description | `title` → `description` → `brand` → `upc` |
| Category Code | deterministic unique ≤8-char code derived from the local `category` name (e.g. `BULKFOOD`, `CHIPSSNA`); descriptions ≤30 chars |
| Brand | `brand_display` = raw brand; `brand_code` = derived ≤6-char code for exports |
| Unit SRP | positive `srp` (new schema), else first positive of `lowest_price` then `highest_price` (blank if neither) |
| Unit Cost | `cost` when present (new schema), else blank |
| Qty On Hand | `quantity_on_hand` |
| Pack Size | `size` |
| Units of Sale / Random Weight | `LBS` + random-weight `Y` for Produce/Bulk/Meat/Seafood/Deli/Bakery/Floral-style categories, `EA` otherwise |
| Department | `1` (the app database has no department column) |
| Sale prices / sales history | blank — barcode-inventory has no sale tables; app-mode sales reports explain there is no sales history (rows without local cost also show Unit Cost blank) |

## What's modeled (clean-room clone scope)

Menu numbering mirrors the documented CoPOS menu tree:

| Menu path | Screen / features |
| --- | --- |
| `1`, `1.1` | **Register — Record a Sale**: member/cashier, scan/PLU/alt/+word, qty, sale lines with Tax?/Price/Qty/Extension, live Gross/Discount/Tax/Total, `[Ring Item] [Tender Cash] [Tender Card] [Return Sale] [Price Check] [Void Last] [Clear Sale]`; sale numbers restart per date; unknown/inactive items rejected. `1.2` void last sale, `1.3` return current cart, `1.10` price check (effective sale price + SRP + category) |
| `3` | **Reports/Labels/Graphs**: 3.1 Sales Recap, 3.2 Department Sales, 3.4 Monthly Sales (Movement), 3.7 Returned Items, 3.12 Top Items, 6.5.4 Inventory Valuation/Status, 8.10.7 Items Missing Cost, 8.10.2 Items On Sale; optional From/Thru dates; text report pane |
| `4` | **Database** menu → `4.1` Item (add/edit/query/delete/merge; `.PLU` auto-assigns next 4-digit PLU starting 1001; delete blocked when sales history exists; merge moves sales lines/counts and deletes source), `4.2` Item Category (add/edit/delete/merge; merge moves items; delete blocked while in use; 8/30 char limits), `4.6` In-Store Locations (add/edit/delete) |
| `6` | **Inventory/Item** menu → `6.1.1`/`6.1.2` periodic count entry (count sets item QOH and stores an `INYYYYMM` count snapshot), `6.1.3` Export Count (`INYYYYMM.TXT`), `6.2.1` locations, `6.5` valuation/status, `6.8` Export Items, `6.9` Replace Text in Items (case-insensitive search, case-preserving replacement in description/pack size/receipt description), `6.10` inactivate guidance |
| `8` | **Pricing/Margin** menu → `8.1` Item Prices and `8.2` Sale Prices (load item, edit cost/margin/SRP/sale price/sale window, `[Calc SRP from Cost+Margin]`, `[Calc Margin from Cost+SRP]`, save), `8.9` Process Files (`8.9.8` sale files `SA######.TXT`, `8.9.9` price files `IPTMP###.TXT`), `8.10.1` price inquiry, `8.10.2`/`8.10.7` reports |
| `9` | **System Maintenance** → `9.1.1` Edit Constants (store name, tax rate, member discount rate), `9.8.1` Database Backup (consistent SQLite backup via API), `9.8.3` Disk Usage, `9.10.6` Item Count |
| `10` | **Other/Custom/Controller** → `10.6.1` File Import, `10.6.2` File Export, `10.8.1` Margin/Markup Calculator, `10.9` Department List |
| `11` | **Help and Resources** (menu map, scope, files, two-source explanation) |
| `12` | LOG OUT (closes the simulator window) |

The **SOURCE bar** (CoPOS database / App database) is the integration layer
we're adding for testing; everything else follows the CoPOS screen language.
Menu screens accept typed option numbers at the `Select the desired Option By
Number:` prompt (e.g. `4.1`, `6.1.2`, `10.6.1`) and menu lines are also
clickable. **Enter or numeric-keypad Enter (`KP_Enter`)** submits prompts and
entry fields (menu command, register scan/qty, item search, counts, item code
lookup, calculator); **Esc** walks back to the parent menu (items → Database →
Main Menu, register → Main Menu, editors → their list, etc.; on the main menu
Esc only shows a hint).

### Not modeled (clean-room scope boundaries)

`2` Receivables/IOUs, `5` Special Orders, `7` Membership (equity/patronage/
dues), `10.5` CoSAT, timekeeping/employees, hotlists, lending library, EBT,
security/users, labels/shelf tags, SPINS categories, multi-register/FTP sync,
vendor catalogs and the proprietary CoPOS runtime itself open an explanatory
page or are absent. CoPOS's floating/fixed margin editor is simplified into
explicit `Calc SRP` / `Calc Margin` buttons. Reports are text-only (no
printing/PDF/email).

## Requirements

- Python 3.10+ (3.14 tested) — stdlib only (`tkinter`, `sqlite3`).
- No CoPOS installation, network, or credentials.

## Quick start

```bash
cd copos-sim

# CLI — CoPOS database (read/write)
python3 copos_sim_cli.py --db /tmp/copos.db init --demo --today 2026-12-19
python3 copos_sim_cli.py --db /tmp/copos.db list-items --search chips
python3 copos_sim_cli.py --db /tmp/copos.db import /path/to/ITEMS001.TXT   # large files OK
python3 copos_sim_cli.py --db /tmp/copos.db sale 012000161001:1 .1001:0.5 --date 2026-12-19
python3 copos_sim_cli.py --db /tmp/copos.db report recap --from 2026-12-19 --to 2026-12-19
python3 copos_sim_cli.py --db /tmp/copos.db export items /tmp/out/ITEMS001.TXT
python3 copos_sim_cli.py --db /tmp/copos.db export tlog /tmp/out/tx121926.txt --date 2026-12-19

# CLI — App database (READ-ONLY view of barcode-inventory)
python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases list-items
python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases show-item 012000161001
python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases categories
python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases summary
python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases export items out.txt
python3 copos_sim_cli.py sources          # show both sources + active one

# GUI — starts in CoPOS database mode; use the SOURCE bar to switch to App database
python3 sim_app.py --demo
python3 sim_app.py --app-db ../barcode-inventory/databases --source app   # start in app view
```

Default CoPOS DB is `./copos-sim.db` (git-ignored). Default app databases dir
is `../barcode-inventory/databases` (or `$BARCODE_DB_DIR` / `--app-db`).

### Importing large store CoPOS exports

- Import files via GUI `10.6.1 File Import` or CLI `import FILE...`; kinds
  auto-detected by filename/content: **CoPOS 4.1 Item Database `.xlsx`
  spreadsheets**, items (`ITEMS###.TXT`, 74 cols), categories (`ITMCAT.TXT`),
  pricing (`IPTMP###.TXT`), sale file (`SA######.TXT`), counts
  (`INYYYYMM.TXT`), location file. Raw spreadsheets/DBs are git-ignored.
- Spreadsheet import (`databasedec2026.xlsx` / any CoPOS 4.1 Item Database
  export): preamble rows skipped, header row detected (74 item fields + WIC
  Status / Country of Origin / Inactive extras), rows streamed into one
  transaction; Excel serial dates become ISO dates; leading `'` text-prefixes
  are removed from code-like fields (UPC/PLU, vendor SKU, alt code, location)
  while product names such as `'NDUJA` keep their apostrophe; blank cells are
  applied as blanks/NULLs (full snapshot); dirty values are preserved
  (`Taxable` `Y1`/`Y2`/`Y3`, `Random Wt` `UNFI`, blank shelf tags); missing
  category codes are created as categories (descriptions are not part of the
  item export, so they start blank). Re-importing updates existing codes, no
  duplicates. Large item exports import in about **5 s**.
- Item import is a single transaction with cached next-internal-number, so a
  5,000-row item file imports in about **0.6 s** (was quadratic before). A
  4,000-row regression test asserts completion under 10 s and sequential
  `item_int`s.
- Tables in the GUI render at most 3,000 rows at once and show
  `N item(s) found (showing first 3000) / total`; click a column heading to
  sort the full filtered list (ascending → descending) before that cap is
  applied. Use the Query/Find box or CLI `list-items --search ... --limit N`
  for big datasets.
- After import, switch the SOURCE bar to **App database (READ-ONLY)** to see
  your barcode-inventory catalog in the same screens, then back to CoPOS
  database for the imported store data.

## GUI screenshots verified

Checked under Xvfb against public CoPOS screenshots: main menu (`v4.4`,
`<<<< CoPOS - Main Menu >>>>`, numbered `*1)`–`*11)` list + `12) LOG OUT`,
`Select the desired Option By Number:` prompt), item database, register sale,
item add/edit form, app-database mode, inventory, and reports. Blue palette:
background `#0000A8`, white text, cyan input fields `#00AAAA`, light-gray
`You Can:` choice bar `#C0C0C0` with red selected action `#AA0000`. The `X`
visible in raw captures is the X11 mouse cursor, not a widget.

## CLI reference

```
python3 copos_sim_cli.py [--db PATH] [--source copos|app] [--app-db DIR] <command> ...

init [--demo] [--today YYYY-MM-DD]     create/initialise DB; --demo seeds dirty data (copos only)
reset                                  clear all data (copos only)
import FILE...                         import by filename/content detection (copos only):
                                       CoPOS 4.1 Item Database .xlsx or TXT/TSV exports
export {items,categories,pricing,movement,counts,tlog} [OUT]
                                       write a CoPOS-format file; counts --month, tlog --date
                                       (all kinds work in app mode except tlog, which needs sales)
list-items [--search TEXT] [--limit N] list/search items (both sources)
show-item CODE                         show every non-empty field of one item (both sources)
categories                             list categories (both sources)
sale CODE[:QTY] ... [--cashier BR] [--member NO] [--tender cash|card] [--date YYYY-MM-DD]  (copos)
return CODE[:QTY] ... [--cashier BR] [--date YYYY-MM-DD] [--method 1]                    (copos)
count CODE QTY [--month YYYY-MM]       periodic count: set QOH + snapshot (copos)
report {recap,dept,returns,top,valuation,missing-cost,on-sale} [--from D] [--to D] [--limit N]
                                       print a CoPOS-style report (both sources; app explains no sales)
summary [--date YYYY-MM-DD]            sales/item count overview + active source line
sources                                show both sources (CoPOS DB, App DB) + active one
detect FILE...                         detect CoPOS file kind (xlsx_items, items, categories, …)
```

Writes in `--source app` mode fail cleanly with `ERROR: ... requires CoPOS
database mode (--source copos); App database mode is read-only.` A missing
`--app-db` folder also exits 1 with a clear error.

## Supported file formats

| File | Kind | Import behaviour | Export |
| --- | --- | --- | --- |
| `*.xlsx` (CoPOS 4.1 Item Database spreadsheet export) | `xlsx_items` | Preamble skipped, header auto-detected (77 cols: 74 item fields + WIC Status / Country of Origin / Inactive), full-snapshot update (blank cells applied), Excel serial → ISO dates, apostrophe prefix rules, dirty tax/random-weight values preserved, categories auto-created from non-empty codes (blank descriptions), extra columns reported. `.xls` legacy refused; save as `.xlsx` | — (use `export items` for a 74-col TSV) |
| `ITEMS###.TXT` | items (74-col template) | Required code + description; defaults for new items; existing items update non-empty cells only; `Old Item Code` renames with collision check; linear single-transaction import | `export items` writes preamble + 74-col header + all items |
| `ITMCAT.TXT` | categories (5 cols) | New/updated by code; code ≤8, description ≤30; internal numbers assigned | `export categories` |
| `IPTMP###.TXT` | pricing (7 cols) | Matches exact code then canonical GTIN; updates non-null cost/SRP/qty-case/case fields; unknown codes reported | `export pricing` (rows with cost/SRP) |
| `SA######.TXT` | sale file (9 cols) | Matches by code or vendor SKU; sets `sale_price`, `sale_cost`, `sale_starts`, `sale_ends`; register applies sale price inside the date window | — |
| `INYYYYMM.TXT` | counts | Matches by code (canonical fallback); sets QOH; snapshots counts for month (from filename) | `export counts` snapshots current QOH |
| Movement report | 18 cols | Export-only benchmark | `export movement`: 6mo/3mo/30d net qty, COGS, gross profit/margins, last sold, inactive |
| `txMMDDYY.txt` | TLOG (May 2021 spec) | Not imported (generated at register) | `export tlog`: S H 104 / S L 36 / R H 40 / R L 22; app-source mode refuses (no sales) |
| Location file | 3 cols | Upserts locations | — |

### Register / tax / discount model (simplified)

- Retail = active `sale_price` inside `sale_starts..sale_ends` (inclusive;
  blank ends open) else `unit_srp`; explicit line `price` overrides.
- Member discount = `member_discount_rate` meta (default 10%) when member # is
  provided and item `discountable = Y`; tax = `tax_rate` (default 7%) on the
  discounted line extension when the tax flag is taxable (`Y`, and CoPOS tax
  class codes `Y1`/`Y2`/`Y3` count as taxable; the class number itself is not
  separately modeled).
- Totals: `gross_sale = pre-tax extensions + tax`; `total_sale = gross −
  discounts`; `net_sale = total_sale − tax`; `cogs = qty × unit_cost`; `gross
  profit = net − cogs`; `items_count = rounded units`.
- Returns use current `unit_srp` (or supplied price) and `return_method_code`
  (1 cash, 2 card, 3 EBT, 4 store credit); separate `R` TLOG records.
- Sales do **not** decrement `qty_on_hand` (counts imports/snapshots adjust
  stock) — keeps count comparisons stable.
- Periodic count (`6.1.2`/`record_count`) sets QOH to the counted quantity and
  stores a monthly snapshot; real CoPOS's periodic figure processing is more
  elaborate (the manual's help line mentions adding counts to QOH during
  valuation processing) — documented simplification.

## Tests

```bash
python3 -m unittest test_copos_sim -v                    # 44 tests (all pass under xvfb-run; GUI subtests skip headless)
xvfb-run -a -s "-screen 0 1280x800x24" python3 -W error::ResourceWarning -m unittest test_copos_sim -v
```

Coverage: codec round trips, detection, dirty seed, lookups, sale math/windows/
returns/errors, all file imports/exports, CLI flow, **AppCatalogSource mapping/
dedupe/exports/read-only guards**, **CLI app source mode + sources + errors**,
**item/category CRUD + merge/delete/rename/` .PLU` + replace text + locations +
periodic counts**, **pricing math/reports/backup/void**, **4,000-row linear
import**, **CoPOS 4.1 .xlsx import (header map for all 77 real export headers,
apostrophes, Excel serial dates, blank snapshot cells, dirty Y1/Y2/Y3 tax and
UNFI random-weight values, category creation, idempotent re-import, bad/legacy
workbooks, CLI + GUI import)**,
**clickable table-heading sorting (real Tk heading commands, asc/desc toggle, ▲/▼
indicators, numeric cost/SRP/QOH/margin/locations sorting, blanks last, sort
persists across search, all four tables, and sort-before-3000-cap on 3,505
rows)**, and **Tk GUI dual-source switching, read-only enforcement,
command-prompt menus, CRUD forms, price editor, reports, constants, calculator,
returns, Esc menu-back hierarchy and numpad-Enter submission** plus the
original register/screens flow.

## Project structure

| File | Purpose |
| --- | --- |
| `copos_codec.py` | Standalone TSV layout codecs + TLOG field maps (104/36/40/22), readers/writers, `detect_kind` |
| `copos_xlsx.py` | Stdlib XLSX reader for CoPOS 4.1 Item Database spreadsheet exports: shared strings, streaming sheet rows, header alias map (77-col 2026 export + template aliases), Excel-serial date conversion, apostrophe cleanup, dirty flag preservation |
| `copos_sim_db.py` | `CoPOSSim` SQLite store: schema, imports/exports (linear item import + full-snapshot XLSX import), register/return/void, movement windows, count snapshots, CRUD (`save_item`, `merge_items`, `delete_item`, category/location CRUD), pricing math, reports, backup, dirty demo seed |
| `copos_sources.py` | `AppCatalogSource` (read-only CoPOS-style view over barcode-inventory SQLite databases), `SourceUnavailable`, `default_app_db_dir`, app exports/reports |
| `copos_sim_cli.py` | Headless CLI with `--source copos|app`, `--app-db`, `sources`, `report`, `count`, `--limit` |
| `sim_app.py` | Blue-screen COPOS-style Tkinter clone GUI: SOURCE bar, prompt menus, authentic palette, register/items/categories/locations/inventory/pricing/reports/system/other screens, clickable ascending/descending column-heading sorting on all tables (▲/▼, numeric-aware, blanks last) |
| `test_copos_sim.py` | 44 offline tests incl. app-source, dual-source GUI, CRUD/reports, large import, XLSX import (synthetic workbook writer), heading sorting, Esc/numpad-Enter, current barcode-schema fields |
| `copos-sim.db` | Runtime CoPOS DB (git-ignored) |

## Known simplifications / limits

- Clean-room test double, not a full CoPOS replacement: membership/IOUs,
  special orders, CoSAT, timekeeping, labels, security, vendor catalogs and
  the original runtime are not modeled (see scope list above).
- App database mode is a **derived view**: category codes, brand codes,
  department 1 and random-weight flags are approximations; sale prices and
  sales history do not exist in barcode-inventory's tables, and Unit Cost is
  blank when a local row lacks `cost` (current-schema `cost` is read when
  present; legacy rows fall back to the old price pair).
- App database mode is **strictly read-only**; switching back to CoPOS database
  mode is required for sales/imports/edits.
- Original CoPOS floating/fixed margin semantics are simplified to explicit
  Calc buttons; periodic count/valuation processing is simplified; reports are
  text-only (no print/PDF/email); sales don't decrement QOH.
- Period/TLOG dates follow the published `MM/DD/YYYY` spec; internal DB dates
  are ISO. Category internal numbers are simulator-assigned. Item import
  treats blank cells as "leave unchanged"; blank description for a new item is
  noted (XLSX snapshot imports instead apply blanks). `INYYYYMM.TXT` header is
  simulator-documented (manual fixes only the filename); bridge reads it plus
  CoSAT worksheet layout.
- CoPOS 4.1 XLSX exports do not include category descriptions, so imported
  categories start with their code and a blank description (edit in 4.2).
  Extra 2026 columns `WIC Status` and `Country of Origin` are not stored (they
  are blank in current exports and reported as ignored extras). Tax class
  codes `Y1`/`Y2`/`Y3` are preserved as text and treated as taxable with the
  single simulator tax rate; class-specific rates are not modeled. `Random Wt`
  anomalies such as `UNFI` are preserved as exported. Legacy `.xls` workbooks
  are refused — save them as `.xlsx`. Raw `.xlsx` exports and runtime `.db`
  files are git-ignored and never committed.

Licensed under the GNU Affero General Public License (AGPL) v3.0 or later — see the [LICENSE](LICENSE) file. See `HANDOFF.md` for architecture, verification and pitfalls.
