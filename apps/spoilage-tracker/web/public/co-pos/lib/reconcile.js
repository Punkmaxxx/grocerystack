// Clean-room App inventory <-> CoPOS catalog reconciliation helpers.
// Mirrors copos-sim/copos_reconcile.py. Pure functions; used by the web
// simulator report and Node tests.
import { canonicalCode, parseNumber, pluCrossCheckCandidates } from "./format.js";

function clean(v) { return String(v ?? "").trim(); }
function num(v) { return parseNumber(v); }
function candidateKeys(code) {
  const raw = clean(code).replace(/^'/, "");
  const keys = [];
  const add = (v) => { if (v && !keys.includes(v)) keys.push(v); };
  add(canonicalCode(raw));
  for (const cand of pluCrossCheckCandidates(raw)) add(canonicalCode(cand));
  return keys;
}

export function reconcileCatalogs(appItems, coposItems, limit = 40) {
  const coposByKey = new Map();
  for (const row of coposItems || []) {
    if (String(row.active || "Y").toUpperCase().startsWith("N")) continue;
    for (const key of candidateKeys(row.code)) {
      if (!coposByKey.has(key)) coposByKey.set(key, row);
    }
    if (clean(row.alt_code)) {
      for (const key of candidateKeys(row.alt_code)) {
        if (!coposByKey.has(key)) coposByKey.set(key, row);
      }
    }
  }
  const matchedKeys = new Set();
  const appOnly = [], costMismatch = [], srpMismatch = [], descMismatch = [];
  let matched = 0, pluMatches = 0;
  for (const row of appItems || []) {
    const code = clean(row.code || row.upc);
    const keys = candidateKeys(code);
    const exactKey = canonicalCode(clean(code).replace(/^'/, ""));
    let copos = null, exactHit = false;
    for (const key of keys) {
      if (coposByKey.has(key)) {
        copos = coposByKey.get(key);
        exactHit = key === exactKey;
        break;
      }
    }
    if (!copos) {
      appOnly.push({
        category: "app_only", code,
        description: clean(row.description || row.title),
        detail: "Not in CoPOS active items (use Export to CoPOS / bridge export)",
      });
      continue;
    }
    matched += 1;
    const coposCode = clean(copos.code);
    const ckeys = candidateKeys(coposCode);
    if (!exactHit) pluMatches += 1;
    ckeys.forEach((k) => matchedKeys.add(k));
    const descApp = clean(row.description || row.title);
    const descCopos = clean(copos.description);
    if (descApp && descCopos && descApp.toLowerCase() !== descCopos.toLowerCase()) {
      descMismatch.push({
        category: "description_mismatch", code, description: descApp,
        detail: `App '${descApp.slice(0, 48)}' vs CoPOS '${descCopos.slice(0, 48)}' (match ${coposCode})`,
      });
    }
    const appCost = num(row.unit_cost !== undefined && row.unit_cost !== null ? row.unit_cost : row.cost);
    const coposCost = num(copos.unit_cost);
    if (appCost !== null && coposCost !== null && Math.abs(appCost - coposCost) > 0.005) {
      costMismatch.push({
        category: "cost_mismatch", code, description: descApp,
        detail: `App ${appCost.toFixed(2)} vs CoPOS ${coposCost.toFixed(2)} (match ${coposCode})`,
      });
    }
    const appSrp = num(row.unit_srp !== undefined && row.unit_srp !== null ? row.unit_srp : row.price);
    const coposSrp = num(copos.unit_srp);
    if (appSrp !== null && coposSrp !== null && Math.abs(appSrp - coposSrp) > 0.005) {
      srpMismatch.push({
        category: "srp_mismatch", code, description: descApp,
        detail: `App ${appSrp.toFixed(2)} vs CoPOS ${coposSrp.toFixed(2)} (match ${coposCode})`,
      });
    }
  }
  const coposOnly = [], movers = [];
  let activeCopos = 0;
  for (const row of coposItems || []) {
    if (String(row.active || "Y").toUpperCase().startsWith("N")) continue;
    activeCopos += 1;
    const code = clean(row.code);
    if (candidateKeys(code).some((k) => matchedKeys.has(k))) continue;
    if (clean(row.alt_code) && candidateKeys(row.alt_code).some((k) => matchedKeys.has(k))) continue;
    const rec = {
      category: "copos_only", code, description: clean(row.description),
      detail: "CoPOS active item missing from app (bridge Import / Default staging)",
    };
    coposOnly.push(rec);
    const s6 = Number(row.sales_6mo) || 0;
    if (s6 > 0) {
      movers.push({ ...rec, detail: `CoPOS mover: 6-mo sales ${s6} — import into app / Default` });
    }
  }
  const take = (rows) => rows.slice(0, Math.max(0, Number(limit) || 0));
  const summary = {
    app_items: (appItems || []).length,
    copos_items: activeCopos,
    matched,
    plu_matches: pluMatches,
    app_only: appOnly.length,
    copos_only: coposOnly.length,
    copos_movers_only: movers.length,
    cost_mismatch: costMismatch.length,
    srp_mismatch: srpMismatch.length,
    description_mismatch: descMismatch.length,
  };
  return {
    summary,
    rows: [...take(appOnly), ...take(coposOnly), ...take(costMismatch), ...take(srpMismatch)],
    app_only: appOnly, copos_only: coposOnly, movers,
    cost_mismatches: costMismatch, srp_mismatches: srpMismatch,
    description_mismatches: descMismatch,
  };
}

export function reconcileText(result) {
  const s = result.summary || {};
  const lines = [
    "CLEAN-ROOM APP INVENTORY <-> CoPOS CATALOG AUDIT",
    `App items: ${s.app_items || 0} · CoPOS active items: ${s.copos_items || 0} · matched: ${s.matched || 0} (PLU-alias matches ${s.plu_matches || 0})`,
    `Missing from CoPOS: ${s.app_only || 0}  (use Export → CoPOS / bridge export to add)`,
    `CoPOS-only active items: ${s.copos_only || 0}  (movers with 6-mo sales: ${s.copos_movers_only || 0}; use bridge Import / Default staging)`,
    `Value mismatches: cost ${s.cost_mismatch || 0} · SRP ${s.srp_mismatch || 0} · description ${s.description_mismatch || 0}  (use bridge Import overwrite or Populate from CoPOS)`,
    "",
  ];
  const section = (title, rows, max = 12) => {
    if (!rows?.length) return;
    lines.push(title);
    for (const r of rows.slice(0, max)) {
      lines.push(`  ${String(r.code || "").padEnd(16)} ${String(r.description || "").slice(0, 34).padEnd(34)} ${r.detail || ""}`);
    }
    if (rows.length > max) lines.push(`  … ${rows.length - max} more`);
    lines.push("");
  };
  section("APP ITEMS MISSING FROM CoPOS", result.app_only);
  section("CoPOS MOVERS MISSING FROM APP", result.movers);
  section("CoPOS-ONLY ACTIVE ITEMS", result.copos_only);
  section("COST MISMATCHES", result.cost_mismatches);
  section("SRP MISMATCHES", result.srp_mismatches);
  section("DESCRIPTION MISMATCHES", result.description_mismatches);
  if (lines.length <= 6) lines.push("No differences found in the compared catalogs.");
  return lines.join("\n") + "\n";
}
