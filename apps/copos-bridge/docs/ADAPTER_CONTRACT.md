# Clean CoPOS Adapter Contract

This is the in-repo, clean-room adapter contract for the CoPOS bridge and the
simulator/App data source. It was written from publicly published CoPOS file
layouts and our own synthetic data — no CoPOS code, binaries, store data, or
vendor template files are redistributed here.

**Ownership:** `copos-bridge` owns this contract, the templates in
[`docs/templates/`](templates/), the synthetic fixture packs in
[`fixtures/`](../fixtures/), and the reversible pre-write backup/ledger tooling
(`backups.py`). `copos-sim` and `spoilage-tracker` docs link here instead of
duplicating the contract.

## 1. File templates and canonical names

Header-only templates (preamble + column names, no store rows) live in
`docs/templates/`:

| Template | CoPOS load | Columns | Stable keys |
| --- | --- | --- | --- |
| `ITMCAT.TXT` | Option 4.2 | Category Code, Description, Food Item, Random Weight, Category Default Margin | `code`, `description`, `food_item`, `random_weight`, `margin` |
| `ITEMS###.TXT` | Option 4.1 / 8.1 / 8.8.8 | 74-column Item Template | see `ITEM_COLUMNS` in `copos_formats.py` (`code`, `description`, `department`, `category_code`, `brand_code`, `vendor_code`, `vendor_sku`, `unit_cost`, `margin`, `unit_srp`, `case_cost`, `case_retail`, `qty_case`, `break_pack`, `single_item_price`, `member_price`, `pack_size`, `item_units`, `food_item`, `random_weight`, `ebt_eligible`, `discountable`, `taxable`, `shelf_tags`, `receipt_desc`, `location`, `hotlist`, `bottle_deposit`, `tare_weight`, `expiry_days`, `keyword1`…`keyword7`, `shelf_tag_status`, `green_*`, `basics`, `custom`, `qty_received`, `sale_*`, `member_sale_*`, `qty_on_hand`, `reorder_level`, `ideal_level`, `out_of_stock`, `age_minimum`, `active`, `date_added`, `date_last_sold`, `sales_6mo`, `alt_code`, `signage_text`, `old_code`, `item_int`, `allergen_string`) |
| `IPTMP###.TXT` | Option 8.9.9 | UPC/PLU, Description, Unit Cost, Unit SRP, Qty/Case, Case Cost, Case Retail | `code`, `description`, `unit_cost`, `unit_srp`, `qty_case`, `case_cost`, `case_retail` |
| `SA######.TXT` | Option 8.9.8 | UPC/PLU, Vendor SKU, Description, Qty/Case, Start Date, End Date, Sale Cost, CS/EA, Sale Unit Price | `code`, `vendor_sku`, `description`, `qty_case`, `starts_on`, `ends_on`, `sale_cost`, `sale_unit`, `sale_price` |
| `INYYYYMM.TXT` | inventory counts | Item Code, Quantity, Break Pack, Description, Brand, Location, Department, Category | `code`, `quantity`, `break_pack`, `description`, `brand`, `location`, `department`, `category` |
| `MOVEMENT-REPORT.TXT` | movement export (18 cols) | Item Code … Inactive | see `MOVEMENT_COLUMNS` (`code`, `description`, `department`, `category`, `brand`, `vendor`, `cost`, `srp`, `cogs`, `gross_profit`, `achieved_margin`, `applied_margin`, `date_added`, `date_last_sold`, `sold_6mo`, `sold_3mo`, `sold_30d`, `inactive`) |
| `DAILY-MOVEMENT-REPORT.TXT` (synthetic fixture `pack-daily-movement/`) | **Option 3.21 Daily Sales (Movement) By Item** (44 cols; title + Created On/From/Thru/filter/summary preamble + `Report Totals` row) | Item Code, Item Description, Brand, Pack Size, Vendor Code, Vendor SKU, Category Code, Department, Item Location, Current/Avg SRP+Cost, Applied/Achieved Margin, Qty Sold, Qty Sold (While On Sale), Total SRP/COGS/Gross Profit, Member & Non-Member columns, Last Sold On, Gen/M-O Sale fields, Qty Low, Qty Spoiled, Qty/Case | `format.detect_kind === "daily_movement"`; parser returns metadata (`from_date`/`to_date` ISO, filters, include_spoilage_figures, summary), 44 row fields (`code` strips leading apostrophe, numeric decimal fields, ISO date fields) and report totals. Apply contract: subtract `Qty Sold` + `Qty Spoiled` from matched inventory (shelf first, backstock preserved), reconcile tracked spoilage lots FIFO, and record `Qty Spoiled` as `entry_mode='spoilage'` thrown-away markers (`quantity == thrown_away`, zero remaining, excluded from stock math). Idempotent per period: previously applied quantities are stored per target+UPC and only the delta is applied on re-import. Cross-app fields: inventory `quantity_on_hand`/`shelf_stock`/`back_stock`; spoilage `upc`, `expiration_date` (Thru Date), `quantity`, `thrown_away`, `location='shelf'`, `entry_mode='spoilage'`, `note`, `client_key=copos-dm-<start>-<end>-<upc>`; daily movement rows stored in `daily_movement` (local `copos-bridge.db`) / `copos_daily_movements` (main D1, migration 0021) with report metadata/totals |
| `LOCATION.TXT` | location maintenance | Location Code, Description, Linear Feet | `code`, `description`, `linear_feet` |
| `CATALOG.TXT` | catalog reference | SKU, Brand, Description, Pack, Size, UPC, Department, CoPOS Category, Vendor's Category, Unit Cost, MSRP | `sku`, `brand`, `description`, `pack`, `size`, `upc`, `department`, `copos_category`, `vendor_category`, `unit_cost`, `msrp` |
| `TLOG-FIELD-LAYOUT.txt` (`txMMDDYY.txt`) | transaction log | S H = 104 fields, S L = 36, R H = 40, R L = 22 (May 2021 layout) | names per record in the layout file; first cells are `S`/`R`, `H`/`L` |

All tab-delimited files use a UTF-8 header row; item/category/pricing writers
also emit a 2–3 line explanatory preamble that readers tolerate. Blank optional
cells never overwrite existing local values. The simulator also accepts CoPOS
4.1 `.xlsx` Item Database workbooks (not a text layout above); `.xls` is
refused (see `copos_xlsx.py`).

## 2. Canonical keys and validation

- 8–14 digit codes normalize to a zero-padded **GTIN-14** (12/13 digit forms
  match the same product); vendor pack suffixes such as `036000291452-2`
  split into base GTIN + pack index.
- Short numeric codes (≤7 digits) and `.PLU` values become `PLU:n` keys.
- Other values become `RAW:UPPER`.
- Check digit is the standard GS1 mod-10 calculation (3,1,3,1… from the right
  excluding the check digit). Invalid checksums are reported by data quality
  tools and warned during lookup, but scans/imports are still recorded.
- Dates normalize to ISO `YYYY-MM-DD`; numbers accept blanks as “no value”
  (never zeroing an existing quantity/price on a blank cell).

## 3. Field mapping

### 3.1 Local barcode-inventory (current schema) → CoPOS

| Local column | CoPOS destination | Notes |
| --- | --- | --- |
| `upc` | `code` (ITEMS/IPTMP/SA/counts/movement) | preserves PLU and pack suffix |
| `title` | `description` (ITEMS/IPTMP/SA/counts/movement) | cleaned text |
| `category` | mapped `category_code` via `MappingConfig` | local category → max 8-char code + department; ITMCAT row from mapping |
| `brand` | `brand_code` | |
| `vendor` | `vendor_code` | legacy `manufacturer` fallback |
| `size` | `pack_size` | |
| `srp` | `unit_srp`; legacy fallback `lowest_price`/`highest_price` | numeric; blank allowed |
| `cost` | `unit_cost`; fallback `srp × (1 − margin/100)` only when cost absent | numeric |
| `quantity_on_hand` | `qty_on_hand` (ITEMS) / `quantity` (counts) | counts preserve shelf/back split on import |
| `shelf_stock` + `back_stock` | counts/quantity import split | current schema invariant `shelf + back == quantity_on_hand` |
| `discontinued` | not exported to CoPOS yet | local only |

Legacy local DBs are read with fallbacks: `manufacturer → vendor`,
`lowest_price/highest_price → srp`, counted quantity → `shelf_stock`,
`back_stock = 0`.

### 3.2 CoPOS → local importable fields (`translator.FIELD_SPECS`)

| Field key | CoPOS headings | Local current schema | Legacy schema | Merge behavior |
| --- | --- | --- | --- | --- |
| `title` | Item Description / Description | `title` | `title` | fill empty; conflict unless `--overwrite` |
| `brand` | Brand Code / Brand | `brand` | `brand` | fill empty only |
| `vendor` | Vendor Code / Vendor / Vendor Name | `vendor` | `manufacturer` | fill empty; conflict unless overwrite |
| `category` | Item Category Code | `category` | `category` | mapped via category mapping/reference; fill empty |
| `size` | Pack Size | `size` | `size` | fill empty |
| `price` | Unit SRP | `srp` | `lowest_price` + `highest_price` | fill empty unless overwrite/field preset |
| `cost` | Unit Cost / Cost | `cost` (gated by schema) | ignored on legacy | fill empty unless overwrite |
| `qty_on_hand` | Inventory QOH | `quantity_on_hand` + split (`shelf_stock`, `back_stock`) | `quantity_on_hand` | untouched unless `--overwrite-qty`; preserve back stock clamped to new qty |

Explicit field selection (`--fields`/`--headings`/`--only` or GUI checkboxes)
limits both comparison and writes; new rows receive only selected fields and
matching always uses UPC/alt codes. Sequential field-only imports preserve
earlier fields (e.g. price then vendor/cost).

### 3.3 App source → CoPOS simulator read-only view

`AppCatalogSource` maps the current/legacy inventory schemas to the CoPOS
`items` view: `upc → code`, `title/description/brand/upc → description`,
positive `srp` (else legacy price pair) `→ unit_srp`, `cost → unit_cost`,
`quantity_on_hand → qty_on_hand`; categories/brand codes are derived
approximations and department defaults to `1` (documented simulation limits:
no sales history, no TLOG export).

## 4. Import merge rules

- Default: **fill empty fields only**; conflicts are reported and preserved.
- `--overwrite` replaces differing title/brand/vendor/category/size/price/cost;
  `--overwrite-qty` additionally writes QOH (still only when `qty_on_hand` is
  selected and CoPOS supplied a value).
- `--no-new` prevents creation of new local items.
- `--db-scope DB[,DB]` restricts matching/updates to selected databases; in the
  desktop/CLI path an existing target outside the scope is refused; explicit new
  target labels are allowed. In the web bridge, **2. Databases to update /
  scope** drives the target dropdown (single chosen DB = target-only; **Write
  selected databases** = matched updates in every checked DB containing the UPC
  and new items in each checked DB unless `Do not create new items` is checked;
  **Deselect all databases** clears scope; no new DB creation in multi mode).
- `--no-new` / web **Do not create new items** (checked by default on web)
  prevents creation of new local items; the web bridge confirms the total new
  item count before writing when unchecked.

## 5. Reversible imports: pre-write backups, manifest, ledger, restore

Every local apply (`import-items --apply`, `import-counts --apply`,
`counts --apply`, `import-daily-movement --apply`, GUI Apply) snapshots all touched SQLite databases/files
**before** the first write:

1. Snapshot directory:
   `<base>/backups/copos-bridge-<UTC timestamp>-<microseconds>-<shortid>/`
   containing consistent SQLite backups (online backup API) or file copies,
   plus `manifest.json` (`schema_version`, `id`, `created_at`, `event`, `kind`,
   `target`, per-file `original`/`existed`/`backup`/`sha256`/`size`,
   `source_files`, `metadata`, `summary`, `status`).
2. Append-only ledger: `<base>/backups/copos-bridge-ledger.jsonl` holds one
   JSON row per import/pre-restore/restore event. `manifest.json` is the
   authoritative per-snapshot record; the ledger drives CLI/GUI listing.
3. Retention: newest **20** snapshots per target (the `target` path stored in
   the ledger); older snapshot directories are removed and their rows marked
   `pruned_at` (history retained). Manual cleanup: `backups delete <id>`.
4. Restore (`backups restore <id>` or GUI **Backups… → Restore selected**):
   first takes a `pre-restore` safety snapshot of the current state, then
   restores every backed-up file (verifying sha256) or removes files that did
   not exist before the import (`existed:false`, including `-wal`/`-shm`
   sidecars). Restores are themselves reversible via the safety snapshot.
5. CLI: `copos_bridge_cli.py backups [list|restore ID|delete ID|prune] [--keep N] [--barcode-dir DIR] [--json]`.
   GUI: **Backups…** button in the header opens the same list with Restore,
   Delete, Prune old (keep 20) and Refresh.

Restore writes SQLite databases in place; close barcode-inventory before
restoring a WAL database. This local SQLite backup contract covers desktop
`copos-bridge` imports into SQLite/CoPOS `items` databases and files. Web
`/co-pos/` imports write Cloudflare D1 and remain activity-logged; they are
not SQLite snapshots and are documented in `spoilage-tracker/web/README.md`.

## 6. Synthetic fixture packs

`fixtures/` contains two deterministic, synthetic packs (no personal/store
data, no CoPOS templates):

| Pack | Contents | Purpose |
| --- | --- | --- |
| `fixtures/pack-basic/` | `ITMCAT.TXT`, `ITEMS001.TXT` (3 valid GTINs), `IPTMP001.TXT`, `SA012026.TXT`, `IN202612.TXT`, `MOVEMENT-REPORT.TXT`, `LOCATION.TXT`, `CATALOG.TXT`, `tx121926.txt` | clean round-trip/classify/import smoke pack; every supported layout |
| `fixtures/pack-edge/` | PLU `.1001`, pack suffix `-2`, invalid check digit, blank cost/QOH, leading-apostrophe description, dirty taxable flags `Y1`/`Y2`/`Y3` | normalization/merge edge cases and non-destructive blank handling |

Each pack has `manifest.json` listing expected `detect_kind()` results, file
size + sha256, and edge cases. `samples/` remains the quick documentation
example set; fixtures are the regression/contract test input. Tests in
`test_copos_bridge.py` classify every fixture, import them into a scratch
staging store/DB, and round-trip through apply/backup/restore.

## 7. Related docs

- `copos-bridge/README.md`, `HANDOFF.md`
- `copos-bridge/samples/README.md`
- `copos-bridge/fixtures/README.md`
- `copos-sim/README.md` / `HANDOFF.md` (links to this contract; read-only App
  source mapping and simulator XLSX import)
- `spoilage-tracker/web/README.md` (web CoPOS area; links to this contract)
