// Data-quality work inbox: pure finding builder combining CoPOS catalog audit,
// Barcode Inventory data quality, Spoilage Tracker lots, sell-by risk and the
// shared mapping registry. Findings map to idempotent workflow task source keys.
import { cleanText, parseNumber, canonicalCode } from "./format.js";
import { reconcileCatalogs } from "./reconcile.js";
import { scoreSellByRisk, canonicalKey } from "./sell_by.js";

const clean = (v, max = 200) => cleanText(v).slice(0, max);
const num = (v, fallback = 0) => {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
};
const day = (v) => clean(v, 10);
const todayIso = () => new Date().toISOString().slice(0, 10);
const UNKNOWN_EXPIRY = "9999-12-31";

function priorityFor(severity) {
  if (severity === "urgent") return "urgent";
  if (severity === "high") return "high";
  if (severity === "low") return "low";
  return "normal";
}

function makeFinding({
  kind, severity = "medium", taskType = "custom", title, detail = "", suggestion = "",
  dbSlug = "", upc = "", itemCode = "", sourceSystem, sourceRef = "", extraKey = "",
}) {
  const slug = clean(dbSlug, 120).toLowerCase();
  const code = clean(itemCode || upc, 80).replace(/^'/, "");
  const key = `dq:v1:${kind}:${slug || "_"}:${code || clean(extraKey || title, 120)}`;
  return {
    key, kind, severity, priority: priorityFor(severity), task_type: taskType,
    title: clean(title, 220), detail: clean(detail, 1600), suggestion: clean(suggestion, 300),
    db_slug: slug, upc: clean(upc, 80), item_code: clean(itemCode, 80),
    source_system: sourceSystem, source_ref: clean(sourceRef || kind, 120),
    dismissible: true,
  };
}

function productQty(p) {
  const q = p.quantity_on_hand !== undefined && p.quantity_on_hand !== null
    ? num(p.quantity_on_hand)
    : num(p.shelf_stock) + num(p.back_stock);
  return Math.trunc(q);
}

export function buildDataQualityFindings({
  products = [], coposItems = [], spoilageRows = [], databases = [],
  registry = null, today = "", limit = 500,
} = {}) {
  const todayVal = day(today) || todayIso();
  const cap = Math.max(1, Math.trunc(Number(limit) || 500));
  const findings = [];
  const dbLabel = {};
  for (const d of databases || []) dbLabel[clean(d.slug || d.db_slug)] = clean(d.label || d.db_label || d.slug);
  const byUpcRaw = new Map();
  const byCanonical = new Map();
  for (const p of products || []) {
    const upc = clean(p.upc);
    if (!upc) continue;
    if (!byUpcRaw.has(upc)) byUpcRaw.set(upc, p);
    const ck = canonicalKey(upc);
    if (ck && !byCanonical.has(ck)) byCanonical.set(ck, p);
  }
  const labelOf = (p) => clean(p.title || p.description || p.upc);
  const dbOf = (p) => clean(p.db_slug || p.source_slug || "");
  const dbName = (slug) => dbLabel[clean(slug).toLowerCase()] || slug;

  // 1) App <-> CoPOS catalog audit (10.10)
  try {
    const appItems = (products || []).map((p) => ({
      code: clean(p.upc), description: labelOf(p),
      unit_cost: p.cost, unit_srp: p.srp !== undefined && p.srp !== null ? p.srp : p.price,
    }));
    const audit = reconcileCatalogs(appItems, coposItems || [], 200);
    for (const r of (audit.app_only || []).slice(0, 150)) {
      const code = clean(r.code);
      const local = byUpcRaw.get(code) || byCanonical.get(canonicalKey(code));
      const slug = local ? dbOf(local) : "";
      findings.push(makeFinding({
        kind: "copos_missing_item", severity: "medium", taskType: "custom",
        title: `Add to CoPOS export: ${clean(r.description || code, 90)}`,
        detail: `${r.detail || "Missing from active CoPOS items"} · aisle ${dbName(slug) || "unknown"} · code ${code}`,
        suggestion: "Use Export → CoPOS / generate ITEMS###.TXT, or review the item mapping.",
        dbSlug: slug, upc: local ? clean(local.upc) : code, itemCode: code,
        sourceSystem: "CoPOS catalog audit", sourceRef: "10.10-app-copos",
      }));
    }
    for (const r of (audit.copos_only || []).slice(0, 100)) {
      const s6 = num((coposItems || []).find((x) => clean(x.code) === clean(r.code))?.sales_6mo, 0);
      findings.push(makeFinding({
        kind: s6 > 0 ? "copos_mover_unmapped" : "copos_only_item",
        severity: s6 > 0 ? "high" : "low", taskType: s6 > 0 ? "counts" : "custom",
        title: s6 > 0
          ? `Map CoPOS mover into Barcode Inventory: ${clean(r.description || r.code, 80)}`
          : `Review CoPOS-only item: ${clean(r.description || r.code, 90)}`,
        detail: `${s6 > 0 ? `6-mo sales ${s6}` : "Active in CoPOS, not found in any inventory aisle"} · code ${clean(r.code)}`,
        suggestion: s6 > 0 ? "Import via Bridge Import ← CoPOS / Default staging and assign an aisle."
          : "Confirm whether this item is carried; import or deactivate/skip as appropriate.",
        dbSlug: "", itemCode: clean(r.code),
        sourceSystem: "CoPOS catalog audit", sourceRef: "10.10-app-copos",
      }));
    }
    const drift = [
      ...(audit.cost_mismatches || []).map((r) => ({ ...r, kind: "cost_mismatch" })),
      ...(audit.srp_mismatches || []).map((r) => ({ ...r, kind: "srp_mismatch" })),
      ...(audit.description_mismatches || []).map((r) => ({ ...r, kind: "description_drift" })),
    ];
    for (const r of drift.slice(0, 250)) {
      const local = byUpcRaw.get(clean(r.code)) || byCanonical.get(canonicalKey(r.code));
      const slug = local ? dbOf(local) : "";
      const label = r.kind === "cost_mismatch" ? "cost" : (r.kind === "srp_mismatch" ? "SRP" : "description");
      findings.push(makeFinding({
        kind: r.kind, severity: r.kind === "description_drift" ? "low" : "medium",
        taskType: r.kind === "description_drift" ? "custom" : "markdowns",
        title: `Review ${label} drift: ${clean(r.description || r.code, 90)}`,
        detail: r.detail || "",
        suggestion: r.kind === "description_drift"
          ? "Confirm canonical description; update CoPOS export or Barcode Inventory."
          : "Use Price Sync (draft price batch / IPTMP) or Import overwrite after checking source.",
        dbSlug: slug, upc: local ? clean(local.upc) : clean(r.code), itemCode: clean(r.code),
        sourceSystem: "CoPOS catalog audit", sourceRef: "10.10-app-copos",
      }));
    }
  } catch (_) { /* keep other data-quality findings if audit fails */ }

  // 2) Barcode Inventory data-quality findings
  for (const p of products || []) {
    const upc = clean(p.upc);
    const slug = dbOf(p);
    if (!upc) continue;
    const qty = productQty(p);
    const shelf = p.shelf_stock === undefined || p.shelf_stock === null ? null : num(p.shelf_stock);
    const back = p.back_stock === undefined || p.back_stock === null ? null : num(p.back_stock);
    if (qty < 0 || (shelf !== null && shelf < 0) || (back !== null && back < 0)) {
      findings.push(makeFinding({
        kind: "negative_stock", severity: "high", taskType: "counts",
        title: `Fix negative stock: ${labelOf(p)}`,
        detail: `Aisle ${dbName(slug) || slug} · total ${qty}` +
          (shelf !== null ? ` · shelf ${shelf} · back ${back}` : "") + ` · UPC ${upc}`,
        suggestion: "Run a physical count / Count Reconciliation with reason; check recent movement and spoilage deductions.",
        dbSlug: slug, upc, sourceSystem: "Barcode Inventory", sourceRef: "inventory-stock",
      }));
    }
    const missing = [];
    if (!clean(p.vendor)) missing.push("vendor");
    if (p.cost === null || p.cost === undefined || clean(p.cost) === "") missing.push("cost");
    if (!clean(p.category)) missing.push("category");
    if (!clean(p.title || p.description)) missing.push("title");
    if (!clean(p.brand)) missing.push("brand");
    if (!clean(p.size)) missing.push("size");
    if ((p.srp === null || p.srp === undefined || clean(p.srp) === "") &&
        (p.price === null || p.price === undefined || clean(p.price) === "")) missing.push("SRP");
    if (missing.length && upc) {
      findings.push(makeFinding({
        kind: "missing_metadata", severity: missing.includes("title") ? "medium" : "low",
        taskType: "custom", title: `Complete metadata: ${labelOf(p)}`,
        detail: `Aisle ${dbName(slug) || slug} · missing ${missing.join(", ")} · UPC ${upc}`,
        suggestion: "Use Barcode Inventory Data quality enrichment (external lookup or cross-aisle fill) or Populate from CoPOS.",
        dbSlug: slug, upc, sourceSystem: "Barcode Inventory", sourceRef: "data-quality",
      }));
    }
    const key = canonicalKey(upc);
    if (key) {
      const group = byCanonical.get(key);
      if (group && group !== p && clean(group.db_slug) !== slug && clean(group.upc) !== upc) {
        // handled once below by duplicate groups
      }
    }
  }

  // Duplicate UPCs across aisles
  const dupGroups = new Map();
  for (const p of products || []) {
    const upc = clean(p.upc);
    if (!upc) continue;
    const ck = canonicalKey(upc) || upc;
    if (!dupGroups.has(ck)) dupGroups.set(ck, []);
    dupGroups.get(ck).push(p);
  }
  for (const group of dupGroups.values()) {
    const slugs = [...new Set(group.map((p) => clean(p.db_slug || p.source_slug)).filter(Boolean))];
    if (slugs.length < 2) continue;
    const sorted = group.slice().sort((a, b) => {
      const score = (r) => [
        clean(r.db_slug).toLowerCase() === "default" ? 0 : 1,
        productQty(r) > 0 ? 1 : 0,
        clean(r.title || r.description) ? 1 : 0,
        productQty(r),
      ];
      const sa = score(a), sb = score(b);
      for (let i = 0; i < sa.length; i += 1) if (sa[i] !== sb[i]) return sb[i] - sa[i];
      return clean(a.db_slug).localeCompare(clean(b.db_slug));
    });
    const upc = clean(sorted[0].upc);
    findings.push(makeFinding({
      kind: "duplicate_product", severity: "medium", taskType: "counts",
      title: `Resolve duplicate product: ${labelOf(sorted[0])} (${upc})`,
      detail: `Found in aisles: ${slugs.map(dbName).join(", ")} · suggested keeper ${dbName(clean(sorted[0].db_slug))}.` +
        ` Totals: ${sorted.map((r) => `${dbName(clean(r.db_slug))}=${productQty(r)}`).join(", ")}`,
      suggestion: "Review Barcode Inventory duplicates (multi-select delete) and keep correct aisle/keeper.",
      dbSlug: clean(sorted[0].db_slug), upc, sourceSystem: "Barcode Inventory", sourceRef: "duplicates",
    }));
  }

  // 3) Spoilage lots: parity, expired lots, orphans
  const lotsByKey = new Map();
  for (const r of spoilageRows || []) {
    if (String(r.entry_mode || "").toLowerCase() === "spoilage") continue;
    if (Number(r.deleted || 0) !== 0) continue;
    const rem = Math.max(0, Math.trunc(num(r.quantity) - num(r.thrown_away)));
    if (rem <= 0) continue;
    const upc = clean(r.upc);
    if (!upc) continue;
    const ck = canonicalKey(upc) || canonicalCode(upc) || upc;
    if (!lotsByKey.has(ck)) lotsByKey.set(ck, []);
    lotsByKey.get(ck).push({
      upc, remaining: rem, location: clean(r.location).toLowerCase() === "shelf" ? "shelf" : "backstock",
      expiration_date: day(r.expiration_date), expiration_date_raw: clean(r.expiration_date),
    });
  }
  for (const [ck, lots] of lotsByKey.entries()) {
    const remTotal = lots.reduce((s, l) => s + l.remaining, 0);
    const product = byCanonical.get(ck) || byUpcRaw.get(lots[0].upc);
    if (product) {
      const qty = productQty(product);
      if (qty !== remTotal) {
        findings.push(makeFinding({
          kind: "spoilage_parity", severity: "high", taskType: "counts",
          title: `Stock parity mismatch: ${labelOf(product)}`,
          detail: `Inventory total ${qty} vs Spoilage Tracker active lots ${remTotal} (${lots.length} lot(s))` +
            ` · aisle ${dbName(dbOf(product)) || "unknown"} · UPC ${clean(product.upc)}`,
          suggestion: "Run Audit inventory / Spoilage check or a reason-gated count reconciliation so both systems match.",
          dbSlug: dbOf(product), upc: clean(product.upc),
          sourceSystem: "Spoilage Tracker / Barcode Inventory", sourceRef: "stock-parity",
        }));
      }
    } else {
      findings.push(makeFinding({
        kind: "spoilage_orphan", severity: "medium", taskType: "counts",
        title: `Spoilage lot has no inventory product: ${lots[0].upc}`,
        detail: `Active lot remaining ${remTotal} (${lots.filter((l) => l.location === "shelf").length} shelf / ` +
          `${lots.filter((l) => l.location !== "shelf").length} backstock lot(s)) with no matching Barcode Inventory row.`,
        suggestion: "Find the product in Barcode Inventory, map/alias the UPC, or clear the orphan lot through spoilage check.",
        dbSlug: "", upc: lots[0].upc, sourceSystem: "Spoilage Tracker", sourceRef: "orphan-lot",
      }));
    }
    const expired = lots.filter((l) => l.expiration_date && l.expiration_date !== UNKNOWN_EXPIRY && l.expiration_date < todayVal);
    if (expired.length) {
      const expiredQty = expired.reduce((s, l) => s + l.remaining, 0);
      const earliest = expired.map((l) => l.expiration_date).sort()[0];
      findings.push(makeFinding({
        kind: "expired_lot", severity: "high", taskType: "markdowns",
        title: `Expired lot: ${product ? labelOf(product) : lots[0].upc} (${expiredQty} unit(s))`,
        detail: `Expired on ${earliest} · remaining ${expiredQty} · aisle ${product ? dbName(dbOf(product)) : "unknown"} · UPC ${lots[0].upc}`,
        suggestion: "Remove/markdown expired stock and check/throw away the lot in Spoilage Tracker.",
        dbSlug: product ? dbOf(product) : "", upc: clean(product ? product.upc : lots[0].upc),
        sourceSystem: "Spoilage Tracker", sourceRef: "expiry",
      }));
    }
  }

  // 4) Sell-by risk (high non-expired): markdown/rotation tasks
  try {
    const risk = scoreSellByRisk({
      products: products || [], coposItems: coposItems || [], spoilageRows: spoilageRows || [],
      recentSales: {}, today: todayVal, windowDays: 14, limit: 300, registry,
    });
    for (const r of risk.rows || []) {
      if (r.risk !== "high" || r.expired || r.spoilage_remaining <= 0) continue;
      findings.push(makeFinding({
        kind: "sell_by_risk", severity: "medium", taskType: "markdowns",
        title: `Markdown/rotate before expiry: ${clean(r.description || r.upc, 90)}`,
        detail: `Earliest expiry ${r.earliest_expiry} (${r.days_left}d left) · lot remaining ${r.spoilage_remaining} ` +
          `· at-risk units ${r.risk_units} · sales/day ${r.daily_rate} (${r.sales_basis}) · aisle ${r.db || "unknown"}`,
        suggestion: "Markdown, rotate, or plan a sale; see Sell-By Risk tab for details.",
        dbSlug: r.db, upc: r.upc,
        sourceSystem: "Sell-By Risk", sourceRef: "sell-by-risk",
      }));
    }
  } catch (_) { /* risk recompute is best-effort */ }

  // 5) CoPOS sale windows expired
  for (const item of coposItems || []) {
    const salePrice = num(item.sale_price, 0);
    const ends = day(item.sale_ends);
    if (!(salePrice > 0 && ends && ends < todayVal)) continue;
    const code = clean(item.code);
    const local = byUpcRaw.get(code) || byCanonical.get(canonicalKey(code));
    findings.push(makeFinding({
      kind: "expired_sale_window", severity: "high", taskType: "markdowns",
      title: `Clear expired CoPOS sale: ${clean(item.description || code, 90)}`,
      detail: `Sale price ${salePrice.toFixed(2)} ended ${ends} · CoPOS code ${code}` +
        (local ? ` · aisle ${dbName(dbOf(local))}` : ""),
      suggestion: "Verify/clear the expired sale window in CoPOS pricing/sale file or amend.",
      dbSlug: local ? dbOf(local) : "", upc: local ? clean(local.upc) : code, itemCode: code,
      sourceSystem: "CoPOS", sourceRef: "sale-window",
    }));
  }

  // 6) Mapping registry gaps
  if (registry) {
    const locs = registry.locations || {};
    const activeLocs = new Set(Object.values(locs).filter((x) => Number(x.active ?? 1) !== 0).map((x) => clean(x.db_slug).toLowerCase()));
    for (const d of databases || []) {
      const slug = clean(d.slug || d.db_slug).toLowerCase();
      if (slug && !activeLocs.has(slug)) {
        findings.push(makeFinding({
          kind: "missing_location_map", severity: "low", taskType: "custom",
          title: `Map aisle "${clean(d.label || d.db_label || slug)}" to a CoPOS location`,
          detail: `Aisle db_slug ${slug} has no active shared-registry location entry; exported CoPOS item Location is blank.`,
          suggestion: "Open Registry tab → Aisle/location map and add the CoPOS department/location.",
          dbSlug: slug, sourceSystem: "Mapping Registry", sourceRef: "location-map",
          extraKey: slug,
        }));
      }
    }
    const cats = registry.categories || {};
    const activeCats = new Set(Object.values(cats).filter((x) => Number(x.active ?? 1) !== 0).map((x) => clean(x.name).toLowerCase()));
    const seenCats = new Set();
    for (const p of products || []) {
      const cat = clean(p.category);
      if (!cat || seenCats.has(cat.toLowerCase()) || activeCats.has(cat.toLowerCase())) continue;
      seenCats.add(cat.toLowerCase());
      findings.push(makeFinding({
        kind: "missing_category_map", severity: "low", taskType: "custom",
        title: `Map category "${cat}" in shared mapping registry`,
        detail: "Products use this category but no active registry category mapping exists yet (auto-generated code fallback is used on export).",
        suggestion: "Open Export tab mapping or Registry tab; confirm/save the CoPOS category code and flags.",
        sourceSystem: "Mapping Registry", sourceRef: "category-map",
        extraKey: cat,
      }));
    }
  }

  findings.sort((a, b) => {
    const rank = { urgent: 0, high: 1, medium: 2, low: 3 };
    const d = (rank[a.severity] ?? 9) - (rank[b.severity] ?? 9);
    if (d) return d;
    return (a.kind + a.title).localeCompare(b.kind + b.title);
  });
  const dedup = new Map();
  for (const f of findings) if (!dedup.has(f.key)) dedup.set(f.key, f);
  const final = [...dedup.values()].slice(0, cap);
  const byKind = {}, bySeverity = {}, byTaskType = {};
  for (const f of final) {
    byKind[f.kind] = (byKind[f.kind] || 0) + 1;
    bySeverity[f.severity] = (bySeverity[f.severity] || 0) + 1;
    byTaskType[f.task_type] = (byTaskType[f.task_type] || 0) + 1;
  }
  return {
    generated_at: new Date().toISOString(),
    today: todayVal,
    findings: final,
    summary: {
      total: final.length,
      total_before_limit: dedup.size,
      truncated: dedup.size > final.length,
      by_kind: byKind,
      by_severity: bySeverity,
      by_task_type: byTaskType,
    },
  };
}

export function findingSummaryText(result, maxRows = 40) {
  const s = result.summary || {};
  const lines = [
    "DATA-QUALITY WORK INBOX",
    `Generated ${result.generated_at || ""} · ${s.total || 0} finding(s)` +
      (s.truncated ? ` (truncated from ${s.total_before_limit})` : "") +
      ` · severity: urgent ${s.by_severity?.urgent || 0} high ${s.by_severity?.high || 0} ` +
      `medium ${s.by_severity?.medium || 0} low ${s.by_severity?.low || 0}`,
  ];
  if (!(result.findings || []).length) {
    lines.push("No data-quality issues found.");
    return lines.join("\n") + "\n";
  }
  for (const f of result.findings.slice(0, maxRows)) {
    lines.push(`  [${f.severity.toUpperCase().padEnd(6)}] ${f.kind.padEnd(20)} ${f.db_slug || "—"} ${f.upc || f.item_code || ""} — ${f.title}`);
    if (f.detail) lines.push(`      ${f.detail}`);
  }
  if (result.findings.length > maxRows) lines.push(`  … ${result.findings.length - maxRows} more`);
  return lines.join("\n") + "\n";
}
