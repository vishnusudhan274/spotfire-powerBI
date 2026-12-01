"""Build a sample Desktop package from the CSVs in source_data/ without the database.

Use it to try the Desktop flow (open the .pbip, Refresh, run the agent) before wiring a real run.
  python scripts/make_sample_pbip.py [out.zip] [--server http://127.0.0.1:8000]
Every numeric column gets Sum/Count/Avg measures, so there is something to compare.
"""
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.desktop.pbip import build_package, zip_files  # noqa: E402
from app.desktop.plan import build_plan  # noqa: E402
from app.desktop.settings import load_settings  # noqa: E402
from app.powerbi.source_data import SourceData  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
server = sys.argv[sys.argv.index("--server") + 1] if "--server" in sys.argv else "http://127.0.0.1:8000"
out = Path(args[0] if args else "Sample_Desktop_Model_pbip.zip")
settings = load_settings()
csv = sorted((ROOT / "source_data").glob("*.csv"))[:1]
if not csv:
    sys.exit("No CSV found in source_data/.")
tname = csv[0].stem.replace(" ", "_")
df = pd.read_csv(csv[0])
items = [SimpleNamespace(id="t1", name=tname, type="table", expressionOrCode=None)]
for i, c in enumerate(c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])):
    for fn in ("Sum", "Count", "Avg"):
        items.append(SimpleNamespace(id=f"c{i}{fn}", name=f"{fn} of {c}", type="calculation",
                                     expressionOrCode=f"{fn}([{c}])"))
src = SourceData(tables={tname: df}, provenance={tname: f"file:{csv[0].name}"})
plan, measures = build_plan(settings, items, src)
files = build_package(settings, run_id="run-sample", name="AssureBI-Sample", tables=src.tables, measures=measures,
                      plan=plan, token=secrets.token_urlsafe(16), server_url=server, tenant_id="tenant-default")
out.write_bytes(zip_files(files))
print(f"Wrote {out} ({len(measures)} measures, {sum(len(j['steps']) for j in plan['journeys'])} journey steps)")
