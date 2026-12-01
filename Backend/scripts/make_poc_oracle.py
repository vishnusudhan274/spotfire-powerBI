"""POC ONLY: write an oracle file from the Spotfire-side evaluation of a run.

The oracle is normally an independently approved set of business values. For
the demo this writes the source-side values and labels them POC_SELF_APPROVED so
the three-way comparison can run end to end. Replace the file with real approved
values later; nothing else changes.

Usage (from Backend/, after Build):
  python scripts/make_poc_oracle.py <tenant_id> <application_id> <run_id> <snapshot_id> oracle_poc.json
"""
import json
import sys

from app.desktop.results import _source_rows
from app.desktop.settings import load_settings
from app.desktop.stages import load_meta
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import build_column_index

tenant, app_id, run_id, snap, out = sys.argv[1:6]
settings = load_settings()
meta = load_meta(tenant, app_id, run_id)
if not meta:
    sys.exit("No Desktop model for this run - run Build first.")
src = load_source_tables(settings, tenant, app_id, snap, list(meta["rowCounts"]))
idx = build_column_index(src.tables)
by_item = {m["itemId"]: m for m in meta["plan"]["measures"]}
oracle = {"_meta": {"approval_ref": "POC_SELF_APPROVED", "version": 1}}
for q in meta["plan"]["queries"]:
    oracle[q["name"]] = _source_rows(q, by_item, src.tables, idx)
json.dump(oracle, open(out, "w"), indent=2)
print(f"Wrote {len(oracle) - 1} oracle queries to {out}")
