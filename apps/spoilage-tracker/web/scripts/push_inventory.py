#!/usr/bin/env python3
"""Push local barcode-inventory databases into the cloud Worker (initial seed / backup)."""
import argparse
import json
import os
import pathlib
import sqlite3
import sys
import urllib.request

DATABASE_ORDER = ["produce", "chips", "dairy", "default"]
SYNC_PATH = "/api/sync/inventory"


def post_json(url, token, payload):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": "spoilage-cloud-sync/1.0",
        })
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def label_for(slug):
    return " ".join(w.capitalize() for w in slug.split("-")) or "Default"


def collect(databases_dir):
    d = pathlib.Path(databases_dir)
    files = sorted(d.glob("*.db"))
    slugs = [f.stem for f in files]
    ordered = [s for s in DATABASE_ORDER if s in slugs]
    ordered += [s for s in sorted(slugs) if s not in ordered]
    databases = []
    products = []
    for idx, slug in enumerate(ordered):
        path = d / (slug + ".db")
        conn = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM products").fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            conn.close()
        databases.append({
            "slug": slug,
            "label": label_for(slug),
            "sort_order": idx,
        })
        for row in rows:
            rec = dict(row)
            rec["db_slug"] = slug
            products.append(rec)
    return databases, products


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8787")
    parser.add_argument("--token", default=os.environ.get("SYNC_TOKEN", ""))
    parser.add_argument("--databases-dir", default="../barcode-inventory/databases")
    parser.add_argument("--batch-size", type=int, default=80)
    args = parser.parse_args()
    if not args.token:
        print("SYNC_TOKEN missing (pass --token or set env)", file=sys.stderr)
        return 2
    databases, products = collect(args.databases_dir)
    print("databases=%d products=%d -> %s" % (len(databases), len(products), args.url))
    base = args.url.rstrip("/")
    res = post_json(base + SYNC_PATH, args.token,
                    {"databases": databases, "categories": [], "products": []})
    print("metadata:", res)
    total = 0
    for i in range(0, len(products), args.batch_size):
        chunk = products[i:i + args.batch_size]
        res = post_json(base + "/api/sync/inventory", args.token, {"products": chunk})
        total += res.get("products", 0)
        print("  pushed %d/%d" % (total, len(products)))
    print("done: pushed %d products" % total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
