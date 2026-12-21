# GrocerStack cloud app — Cloudflare Worker + D1 + PWA

One Cloudflare Worker with two D1 databases serves the web edition of the
suite, sharing one login session and the inventory catalog:

- `/` — landing page with links to the apps below
- `/spoilage/` — expiration tracker web UI (scan, expiry popup, status table, report)
- `/inventory/` — barcode inventory web UI (labeled databases, lookup queue, audit, sync, data quality, workflow, price batches, category changes)
- `/co-pos/` — portal to the web CoPOS simulator (`/co-pos/sim/`) and the
  inventory ↔ CoPOS bridge (`/co-pos/bridge/`)

> This is the clean short README for the monorepo. The upstream repo keeps a
> long deployment diary that is intentionally not copied here (it contained the
> original deployment's identifiers).

## Contents

| Path | Purpose |
|---|---|
| `src/` | Worker API (ES modules; `index.js` router, `users.js` auth, `spoilage.js`, `inventory*.js`, `sync.js`, `copos_sim.js`, `copos_bridge.js`, `workflow.js`, `price_batches.js`, `category_changes.js`, `daily_email.js`, …) |
| `public/` | Static PWA front-ends (HTML/CSS/JS), service worker `sw.js`, vendored barcode scanner libs |
| `migrations/0001…0016_*.sql` | D1 schema, applied in order |
| `tests/` | Node test suite (`node --test tests/*.test.mjs`) |
| `package.json` / `package-lock.json` | Pins the `wrangler` CLI; no bundler or runtime deps |
| `wrangler.toml` | Generated from `templates/wrangler.toml`: placeholder D1 ids, `workers_dev = true` |
| `scripts/` | Utility scripts (initial inventory push, Brevo sender-domain DNS setup) — parameterise before use |

## Deploying your own copy

This copy has placeholder values; it cannot be deployed as-is.

1. Install Node 20+ and run `npm ci` here.
2. `npx wrangler login` (or set `CLOUDFLARE_API_TOKEN`).
3. Create the two databases and paste their ids into `wrangler.toml`:
   `npx wrangler d1 create spoilage-tracker-db` and
   `npx wrangler d1 create copos-tracker-db`
   (bindings `DB` and `COPOS_DB`; replace the `REPLACE_WITH_…` placeholders).
4. Apply the migrations in order to both databases, e.g.
   `npx wrangler d1 execute spoilage-tracker-db --remote --file migrations/0001_init.sql`
   for `0001`…`0016` (see `migrations/` listing; the CoPOS migrations only
   target the `copos-tracker-db` database where noted).
5. Create the first admin account (see `src/users.js` for the password hash
   format) or set the legacy `APP_PASSWORD` secret, and install the Worker
   secrets: `APP_PASSWORD`, `SESSION_SECRET`, `SYNC_TOKEN`, `CRON_SECRET`,
   `DAILY_EMAIL_TO` (plus `BREVO_API_KEY` for the daily email sender).
6. Seed an empty database / store constants, then `npm run deploy`.
7. Optional custom domain: set `workers_dev = false`, uncomment the route in
   `wrangler.toml` with your own host, redeploy.

## Tests

```bash
node --test tests/*.test.mjs
```
