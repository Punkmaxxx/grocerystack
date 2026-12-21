# Synthetic CoPOS fixture packs

Two small deterministic fixture packs for contract/regression tests. Every
file is generated from fake products with `copos-bridge`'s own codecs — no
CoPOS binaries, templates, or store data are redistributed.

| Pack | Files | What it exercises |
| --- | --- | --- |
| `pack-basic/` | `ITMCAT.TXT`, `ITEMS001.TXT`, `IPTMP001.TXT`, `SA012026.TXT`, `IN202612.TXT`, `MOVEMENT-REPORT.TXT`, `LOCATION.TXT`, `CATALOG.TXT`, `tx121926.txt` | clean synthetic items/categories/pricing/sale/counts/movement/locations/catalog/TLOG; valid GTINs |
| `pack-edge/` | `ITMCAT.TXT`, `ITEMS001.TXT`, `IN202701.TXT`, `IPTMP002.TXT` | PLU `.1001`, pack suffix `-2`, invalid check digit, blank QOH/cost, leading-apostrophe description, dirty `Y1`/`Y2`/`Y3` taxable flags |

Each `manifest.json` records expected `detect_kind()` values, file sizes,
sha256 hashes and edge-case notes.

```bash
cd copos-bridge
python3 copos_bridge_cli.py classify fixtures/pack-basic/* fixtures/pack-edge/*
python3 copos_bridge_cli.py import-items fixtures/pack-basic/ITEMS001.TXT fixtures/pack-basic/ITMCAT.TXT
python3 -m unittest test_copos_bridge
```

See `docs/ADAPTER_CONTRACT.md` for the full field-mapping and backup contract.
