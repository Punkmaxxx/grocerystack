# GrocerStack — unified monorepo (sanitized snapshot)

This repository is a **generated, sanitized snapshot** of the four Grocery Suite
apps so they can be packaged, tested and later wrapped in an installer as one
product. It is isolated from the individual repositories and contains **no
databases, no store inventory data and no personal identifiers**.

| Path | Source repo | What it is |
|---|---|---|
| `apps/barcode-inventory/` | `barcode-inventory` | Inventory scanner: PySide6 (Qt 6) GUI by default (`inventory_qt/`; legacy Tk via `--legacy-tk` / `GROCERY_UI=tk`) + CLI, SQLite aisle databases, cloud sync + workflow client |
| `apps/spoilage-tracker/` | `spoilage-tracker` | Expiry-date tracker: PySide6 (Qt 6) GUI by default (`spoilage_qt/`; legacy Tk escape hatch) + CLI, email reports, daily-data backup |
| `apps/spoilage-tracker/web/` | `spoilage-tracker` (`web/`) | Cloudflare Worker + D1 + PWA web apps (`/`, `/spoilage/`, `/inventory/`, `/co-pos/`) |
| `apps/copos-sim/` | `copos-sim` | Clean-room CoPOS terminal simulator (PySide6 GUI default, legacy Tk escape hatch) + CLI |
| `apps/copos-bridge/` | `copos-bridge` | CoPOS ↔ inventory translation/import/export tool (PySide6 GUI default, legacy Tk escape hatch) + CLI |

Each desktop app ships a vendored, byte-identical `suiteqt/` PySide6 framework
(theme, models, widgets, scanner filter, dialogs, workers, shared workflow UI,
upstream repo resolver) with `suiteqt/tests/` (framework 36, workflow UI 14,
cross-app integration 4). Upstream data/logic modules stay untouched; the
`*_qt/` packages only replace the Tk UI layer, and the legacy Tk UI stays
reachable for one release via `--legacy-tk` or `GROCERY_UI=tk`.

The four app directories sit side by side exactly as they did as separate
checkouts, so the apps' existing sibling lookups (for example a spoilage
tracker finding `../barcode-inventory/databases`) keep working unchanged.

Support files:

- `scripts/sync_rules.json` — single place for the sync configuration: upstream
  map, exclusions, redaction rules, file overrides and audit patterns.
- `scripts/sync_from_upstream.py` — one-way sync from the individual repos into
  `apps/` (see below).
- `scripts/audit_clean.py` — offline cleanliness audit (also run automatically
  by the sync).
- `templates/wrangler.toml` — sanitized Cloudflare Worker template that
  replaces the upstream `wrangler.toml` (placeholder D1 ids, `workers_dev = true`,
  routes commented out).
- `upstream.lock.json` — commit hash / branch / dirty state of each upstream
  repo at the time of the last sync (counts only, no identifiers).
- `.sync-manifest.json` — files owned by the sync (used to remove stale files).

## Analytics Dashboard (2027-01-01 — latest)

Read-only `analytics-v1` dashboard across inventory snapshot + spoilage lots + staged daily movement + aliases: `GET /api/analytics`, pure `public/co-pos/lib/business_metrics.js`, web CoPOS Bridge **Analytics** tab (KPI cards, period compare, daily charts, category/aisle/vendor rollups, top sellers, spoilage/expiring lots, health/insights, JSON + Daily/Top CSV), desktop analytics engine + Qt/Tk Analytics tabs + CLI `analytics`; optional price-sync/replenishment health. No migration; SELECT-only. Tests web **203/203**, copos-bridge **95/95** + integration **1/1** + Qt **52/52**, staging exit 0; shell **`spoilage-tracker-shell-v99`**; live health 200, unauth analytics 401, parity fixture exact; CoPOS Bridge blank-on-stale-cache fix (guarded Analytics DOM bindings), daily-movement reapply stable Default marker source, analytics PLU candidate-key parity, desktop sell-by raw-lot normalization parity, global `--store` analytics CLI fix. Ad-block-safe bridge hardening: module renamed `business_metrics.js`, default-visible login, `/co-pos/boot-guard.js` error fallback, `/api/report-summary` alias (legacy `/api/analytics` kept); all 51 public assets load with uBlock Origin.

## Full repo code audit (2027-01-01)

All suites were re-run after the Replenishment/Scenario waves and audit fixes: web **200/200**, copos-bridge **93/93** + integration **1/1**, bridge Qt **51/51**, barcode inventory **185/185** Tk / **199/199** Qt / **55/55** suiteqt, spoilage **74/74** Tk / **59/59** Qt / **54/54** suiteqt, copos-sim **47/47** Tk / **40/40** Qt / **54/54** suiteqt; staging `pyside6-conversion` `run_tests.sh` exit 0 (389 tests per README); this monorepo audit OK + sync UP TO DATE. Audit fixes: Python `jsnum.py` JS-compatible half-up rounding parity across scenario/replenishment/sell-by/price-sync/count-reconcile/daily-close, normalized spoilage-lot remaining handling, canonical recent movement keys, and public-doc/example-config redaction of leaked deployment IDs/emails. Live `/api/health` 200, shell **`spoilage-tracker-shell-v99`**, unauth new APIs 401, D1 tables/columns for migrations 0025–0028 verified present, no production rows changed. Second independent audit pass: hardened ops-ledger sync/record and DQ dismiss/restore permissions, aisle-restricted filtering on shared catalog/new read APIs, mapping-registry validation/non-destructive replace, CSV formula guards, scenario UI guards, LIKE escaping and DQ sync race handling; aligned desktop/web PLU matching, inactive-item filtering, null-quantity lot handling, zero-price fallback, margin formula, strict UTC dates and count-export rounding; regression assertions added.

## Keeping this repo in sync while developing the individual repos

**Yes — keep developing in the four individual repos as you do today.** They
remain the source of truth. After you pull/commit/change anything there (even
uncommitted edits), run:

```bash
cd grocerystack
python3 scripts/sync_from_upstream.py          # sync tracked files + audit
python3 scripts/sync_from_upstream.py --check  # CI/drift check, writes nothing
```

The sync reads the *tracked* files of each repo at its **committed HEAD**
(`git ls-files`, content via `git show HEAD:<file>`), so local runtime artefacts
(databases, backups, configs, node_modules) and uncommitted work-in-progress
are never picked up — commit work in the individual repos first, then sync.
(`--worktree` opts in to uncommitted edits if you deliberately want them.)
It copies files into `apps/<name>/`, applies the rules below, deletes files
that were previously synced but no longer exist upstream, refreshes
`upstream.lock.json` and `.sync-manifest.json`, then runs the audit.

By default the upstream repos are expected as siblings of this repo
(`../barcode-inventory`, `../spoilage-tracker`, `../copos-sim`,
`../copos-bridge`). On another machine (or in CI with fresh clones) point at
them with `--source-root <dir-containing-the-four-repos>`.

**Rule to avoid lost work:** never make a real app-code change *only* inside
`apps/…`, because the next sync will overwrite it with the upstream version.
Make app changes in the individual repos and let the sync pull them in. Things
that belong only to the monorepo (the future `suite/` hub, installer/build
files, docs) live **outside** `apps/` and are never touched by the sync.
Hand-added files inside `apps/` that are not in `.sync-manifest.json` survive
the sync (e.g. `apps/spoilage-tracker/web/README.md`), unless upstream
introduces a file at the same path (upstream wins).

## What gets stripped on every sync

- **Excluded paths:** internal dev logs (`HANDOFF.md`), the upstream cloud
  deployment diary (`web/README.md` — replaced here by a short clean README),
  `node_modules`, `backups/`, `databases/`, `seed.sql`, databases/spreadsheets
  (`*.db*`, `*.sqlite*`, `*.xlsx` except the synthetic test fixture), and every
  real config/secret file (`.env`, `.brevo-api-key`, `.cloudflare-dns-token`,
  `cloud-sync.json`, `spoilage-mail.json`, `spoilage-sync.json`,
  `workflow-session.json`, `copos-mapping.json`). The `*.example.json`
  templates are kept.
- **Redactions** (see `scripts/sync_rules.json`): the author's email, username,
  personal domain and GitHub handle become placeholders; deployment UUIDs
  become `REDACTED-DEPLOYMENT-ID`; the old project/brand name and store-specific
  aisle name become generic names; service/cache names are renamed to
  `spoilage-tracker*`.
- **Placeholder hosts use `.invalid` (RFC 2606)** so they can never resolve.
  The default cloud/workflow URLs in `cloud_sync.py` and `workflow_client.py`
  now point to `https://store.example.invalid` instead of a live server, so a
  local-only install with no config will never call anyone's deployment.
- `wrangler.toml` is generated from `templates/wrangler.toml`: no custom
  domain routes, `workers_dev = true`, and D1 ids replaced by
  `REPLACE_WITH_MAIN_D1_DATABASE_ID` / `REPLACE_WITH_COPOS_D1_DATABASE_ID`.
- Some sanitized README sections still mention generic example products and
  barcodes from examples/tests; no real inventory rows remain anywhere.

Run the audit standalone any time:

```bash
python3 scripts/audit_clean.py     # exit 1 on any identifier, data file or secret
```

## Verification of this snapshot

Run from the repo root (legacy Tk tests need a display; use `xvfb-run -a`
headless). Qt suites need PySide6 6.12 (use a venv, e.g.
`python3 -m venv .venv && .venv/bin/pip install "PySide6==6.12.1"`):

```bash
# data layer + legacy Tk UI
(cd apps/barcode-inventory  && xvfb-run -a python3 -m unittest test_inventory)
(cd apps/spoilage-tracker   && xvfb-run -a python3 -m unittest test_spoilage)
(cd apps/copos-sim          && xvfb-run -a python3 -m unittest test_copos_sim)
(cd apps/copos-bridge       && xvfb-run -a python3 -m unittest test_copos_bridge)
(cd apps/copos-bridge       && xvfb-run -a python3 -m unittest test_integration_copos_sim)

# PySide6 desktop UI + shared suiteqt (offscreen)
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/barcode-inventory/inventory_qt/tests
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/spoilage-tracker/spoilage_qt/tests
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/copos-sim/copos_sim_qt/tests
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/copos-bridge/copos_bridge_qt/tests
# suiteqt tests are vendored in each app: framework 36 + workflow UI 14 + integration 4 = 54
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/barcode-inventory/suiteqt/tests

# web apps
(cd apps/spoilage-tracker/web && node --test tests/*.test.mjs)
```

Snapshot test results (2026-12-31): data/Tk — inventory 185/185, spoilage 74/74, copos-sim
47/47, copos-bridge 95/95 (9 skipped) + integration 1/1; PySide6 — inventory_qt 199/199
(slim 178/178), spoilage_qt 59/59 (slim 59/59), copos_sim_qt 40/40, copos_bridge_qt 52/52,
suiteqt 54/54 per app (barcode-inventory 55/55); web 200/200 (slim web 120/120)
(includes the web-only **Back-stocker** mode — scan → answer **How many did you stock on
the shelf?** → backstock drops by that amount, totals fixed, Barcode Inventory untouched —
daily movement taking sold units from shelf stock first via the current spoilage shelf/back
split then backstock, and movement matching preferring the proper aisle database over stale
Default duplicates so every aisle database can go negative; plus mode-toggle/single-Cancel
check-layout + FEFO back-stock move/undo API tests; `tests/ui-parity.test.mjs`: shared
light/dark/system theme, desktop-congruent compact headers + dropdown toolbars, quick
filters, spoilage dashboard cards, multi-select bulk actions; web shell bumped to
`spoilage-tracker-shell-v93`; duplicates UI gains multi-select delete with an aisle-first
keeper default, movement Default-new checks PLU aliases across every aisle database,
unknown-product scans open the Barcode Inventory quick-add handoff (choose database →
confirm → qty-0 placeholder + automatic lookup → land on chosen database, no item edit
dialog), and per-user permission toggles/overrides (migration 0024) are enforced across web
+ desktop; **CoPOS 4.4 fidelity (+2026-12-31):** local Qt/Tk and web simulators share the
same key commands (`F10` Help, `.v` Version, `.o` export filenames, `ON` signed-on/status,
`13`/`controller`/`Ctrl+Alt+F2` Controller, `.q` logout), 33 clean-room public reference
screens, **3.21 Daily Sales Movement** report/export (`DAILYMOVEMENT.TXT`, 43-column
movement layout consumed by `parse_daily_movement_report`), and **10.10 App↔CoPOS Catalog
Audit**; CoPOS Bridge fills `Default # Expiration Days` from Spoilage delivery lots with
mapping fallback; **Daily Close + Sell-By Risk (+2026-12-31):** the bridge desktop Qt/Tk and web
pulls cloud CoPOS simulator sales into the idempotent daily movement path with a Qty Spoiled
reconciliation table and serves a read-only sell-by risk report joining CoPOS velocity,
Barcode Inventory stock and Spoilage Tracker lots; **Count Reconciliation + Price Sync (+2026-12-31):**
the bridge desktop Qt/Tk, CLI and web reconcile CoPOS counts with inventory + Spoilage lots
(reason-gated apply with date-preserving lot parity, INYYYYMM export) and audit/sync SRP/Cost
between inventory and CoPOS (IPTMP export, backed-up pull, web staged price-batch drafts);
**architecture guardrail (2026-12-31):** CoPOS has no working inventory (sales/spoilage movement
only), Barcode Inventory owns real-world counts; CoPOS QOH is reference-only and Qty is unchecked
by default in web/Qt/Tk item imports, with Counts/Price wording aligned; **Shared Mapping Registry
(+2026-12-31):** D1 migration 0025 adds central category/location/PLU-alias/provenance tables,
web Registry tab + APIs, desktop Qt/Tk Registry tab + CLI, alias matching through Sell-By/Price
Sync/Counts, location export and provenance; **Replenishment & Par Suggestions (+2026-12-31):** read-only par-v1 suggestions (lead/safety/par days, fallback par/floor, category/vendor/aisle filters) combining inventory stock + spoilage lots/expiry + CoPOS movement/sales/prices + aliases; vendor rollup, statuses/priorities, JSON/CSV export, API `/api/replenishment`, web Replenish tab, desktop Qt/Tk Replenish preview/export + CLI `replenish`; **Scenario Lab (+2026-12-31):** D1 migration 0028 saved read-only scenario runs, linear-v1 what-if projections from inventory stock + spoilage lots/expiries + CoPOS velocity/prices + aliases, /api/scenario-lab preview/save/runs, web Scenario Lab tab (preview/save/load/delete/JSON/CSV), desktop Qt/Tk preview/export + CLI scenario; **Unified Operations Ledger (+2026-12-31):** D1 migration 0027 ops_ledger, real-time activity_log dual-write, idempotent backfill of price/daily movement/amend/provenance/workflow/category-change facts, /api/ops-ledger filters/pagination/summary/CSV + /sync + /record, web Ops Ledger tab, desktop Qt/Tk local audit preview + CLI ops-ledger; **Data-Quality Work Inbox (+2026-12-31):** D1 migration 0026 links findings to shared workflow tasks by idempotent source_key, web Work Inbox tab (push selected/all to workflow inbox, assignee, dismiss/restore, done respected), desktop Qt/Tk Work Inbox preview + JSON/CSV export, CLI data-quality; all desktop/bridge CoPOS changes are in the snapshot)
— all passing
after sanitization. Snapshot refreshed to upstream spoilage-tracker `42a7361`,
copos-bridge `c6d42a7`, barcode-inventory `fcc3099`, copos-sim `967760b`, and
pyside6-conversion `37f2a39` (CoPOS 4.4 reference/key-command/daily-movement/audit fidelity,
spoilage expiry-day export, quick-add handoff, granular permissions + migration 0024,
alphabetical dropdowns).

## License

This repository is free software under the **GNU Affero General Public License
v3.0 or later** (`AGPL-3.0-or-later`). The full text is in [`LICENSE`](LICENSE);
the same file is copied into each `apps/<name>/LICENSE` snapshot.

In plain terms:

- Free to use, copy, modify, self-host and redistribute — no fee, no permission
  needed, no restriction on commercial use (free as in freedom; charging for
  distribution is allowed but never required).
- If you distribute a modified version, or let other people use a modified
  version over a network (relevant to the cloud web apps), you must make the
  modified source available under the same license (AGPL §13). Improvements
  flow back to every co-op that uses the software.
- No warranty. Published releases stay under the AGPL — nobody who receives a
  copy can close it or relicense it.

Third-party assets bundled under `apps/spoilage-tracker/web/public/vendor/` are
MIT-licensed by their authors (see `LICENSE-barcode-detector.txt` and
`LICENSE-zxing-wasm.txt` there). Everything else in this repository (the four
apps and the `web/` Worker front-end) is original work covered by the AGPL.

If a POS-integration-free edition is published later from shared code, keep
the same license on it so the whole project stays open.

## Next steps

Phase 0 code work (not yet done — the apps are still unmodified upstream code):
introduce the relocatable data-root/config helper (`suite/`), wire its env
vars into the four apps, de-duplicate the four shared modules that are copied
byte-for-byte between `barcode-inventory` and `spoilage-tracker`, and add a
read-only-app-dir smoke test. Then Phase 1: PyInstaller + AppImage + `.deb`
build pipeline and the first-run wizard. See the packaging research notes kept
outside this repo (`../installer-research.md`).
