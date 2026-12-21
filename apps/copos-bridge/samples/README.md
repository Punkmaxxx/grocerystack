# Sample CoPOS files (synthetic, generated)

These files are synthetic examples in each CoPOS layout this repo supports.
They were generated with `copos-bridge`'s own codecs (`copos_formats.py`) from
fake products — no CoPOS template files or store data are redistributed.

## Features at a glance

- **Synthetic only** — every file is generated from fake products; safe to import into a scratch/staging DB.
- **All supported bridge layouts** — categories, 74-column items, pricing, sale file, inventory counts, movement report, locations and TLOG.
- **Quick testing recipes** — `classify`, staging imports into `copos-bridge`, and feeding ITEMS/ITMCAT/IPTMP into the simulator are listed below.

| File | Kind | Layout |
| --- | --- | --- |
| `ITMCAT-example.txt` | categories | Category Code, Description, Food Item, Random Weight, Default Margin |
| `ITEMS-example.txt` | items | 74-column CoPOS Item Template (preamble + header + rows); includes a PLU (`.1001`) random-weight LBS item |
| `IPTMP-example.txt` | pricing | UPC/PLU, Description, Unit Cost, Unit SRP, Qty/Case, Case Cost, Case Retail |
| `SA-sample.txt` | sale_file | UPC/PLU, Vendor SKU, Description, Qty/Case, Start, End, Sale Cost, CS/EA, Sale Price |
| `IN202612-example.txt` | counts | Item Code, Quantity, Break Pack, Description, Brand, Location, Department, Category |
| `MOVEMENT-example.txt` | movement | 18-column movement report (CoPOS 6.8 / Item Movement template) |
| `LOCATION-example.txt` | location | Location Code, Description, Linear Feet |
| `tx121926-sample.txt` | tlog | TLOG: S H (104 fields), S L (36), R H (40), R L (22) |

## Try them

```bash
# classify every sample (content detection; filenames are not the canonical names)
python3 copos_bridge_cli.py classify samples/*.txt

# import into the staging store (no local DB writes)
python3 copos_bridge_cli.py import-tlog samples/tx121926-sample.txt
python3 copos_bridge_cli.py import-counts samples/IN202612-example.txt
python3 copos_bridge_cli.py import-items samples/ITEMS-example.txt samples/ITMCAT-example.txt

# feed item/category/pricing files to the simulator
python3 ../copos-sim/copos_sim_cli.py --db /tmp/sim.db init --demo
python3 ../copos-sim/copos_sim_cli.py --db /tmp/sim.db import \
  samples/ITMCAT-example.txt samples/ITEMS-example.txt samples/IPTMP-example.txt
```

Note: for real CoPOS, rename the files to CoPOS's expected names
(`ITMCAT.TXT`, `ITEMS###.TXT`, `IPTMP###.TXT`, `SA######.TXT`,
`INYYYYMM.TXT`, `txMMDDYY.txt`) before loading them.


For deterministic contract/regression fixture packs (clean + dirty edge cases) see [`../fixtures/README.md`](../fixtures/README.md) and the field mappings/backup contract in [`../docs/ADAPTER_CONTRACT.md`](../docs/ADAPTER_CONTRACT.md). `samples/` stays the quick demonstration set.
