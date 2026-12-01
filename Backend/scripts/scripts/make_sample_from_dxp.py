"""Make SAMPLE row data that uses a DXP's own table and column names.

Why: the Power BI model is built from the rows in source_data/<table>.csv. If those files use different column names
than the DXP (e.g. 'Temperature (C)' instead of 'Temperature (K)'), the Spotfire visuals that need those columns
cannot be built. This script reads every table and column (name + type) from the DXP and writes one CSV per table
with exactly those names.

The values are MADE UP (smooth, plausible curves) so the pipeline and the visuals can be exercised. They are not
the real data of the analysis: for a real check export the table from Spotfire (File > Export > Data) over these files.

Usage (from the Backend folder):
    python scripts/make_sample_from_dxp.py "C:\\path\\to\\file.dxp"            # only tables that have no file yet
    python scripts/make_sample_from_dxp.py "C:\\path\\to\\file.dxp" --force    # overwrite existing files
    python scripts/make_sample_from_dxp.py file.dxp --out some\\folder --rows 300
"""
from __future__ import annotations

import argparse
import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.powerbi.dxp_filters import _Doc  # noqa: E402


def read_tables(dxp: bytes) -> dict[str, list[tuple[str, str]]]:
    """{table name: [(column name, Spotfire data type), ...]} straight from AnalysisDocument.xml."""
    with zipfile.ZipFile(io.BytesIO(dxp)) as z:
        name = next(n for n in z.namelist() if n.lower() == "analysisdocument.xml")
        doc = _Doc(z.read(name).decode("utf-8-sig", "ignore"))
    out: dict[str, list[tuple[str, str]]] = {}
    for e in doc.root.iter("Object"):
        if doc.type_name(e) != "Spotfire.Dxp.Data.DataTable":
            continue
        v = doc.value(e, 8, set())
        if not isinstance(v, dict) or not v.get("Name"):
            continue
        cols = v.get("Columns") or {}
        nodes = (cols.get("Items") or {}).get("Nodes") if isinstance(cols.get("Items"), dict) else cols.get("Items")
        res = []
        for c in nodes or []:
            if isinstance(c, dict) and c.get("Name"):
                dt = c.get("DataType")
                res.append((str(c["Name"]), str(dt.get("name") if isinstance(dt, dict) else dt or "String")))
        if res:
            out[str(v["Name"])] = res
    return out


# Optional hints by column name: (depth km, value) anchor points, linearly interpolated.
_HINTS = {
    "temperature": ([0, 35, 410, 660, 2891, 5150, 6371], [288, 900, 1760, 1900, 3700, 5400, 5700]),
    "gravity": ([0, 35, 410, 660, 2891, 5150, 6371], [9.82, 9.85, 9.95, 10.0, 10.68, 4.4, 0.0]),
    "accel": ([0, 35, 410, 660, 2891, 5150, 6371], [9.82, 9.85, 9.95, 10.0, 10.68, 4.4, 0.0]),
}


def make_table(cols: list[tuple[str, str]], rows: int) -> pd.DataFrame:
    t = np.linspace(0, 1, rows)
    data: dict[str, object] = {}
    driver = None
    for i, (name, dtype) in enumerate(cols):
        d, low = dtype.lower(), name.lower()
        if d in ("integer", "longinteger", "real", "singlereal", "currency"):
            if driver is None:
                driver = np.linspace(0, 6370, rows)
                vals = driver
            else:
                hint = next((h for k, h in _HINTS.items() if k in low), None)
                vals = np.interp(driver, *hint) if hint else (100 + 400 * t ** 0.6 + 40 * np.sin(6 * t + i))
            data[name] = np.round(vals).astype(int) if d in ("integer", "longinteger") else np.round(vals, 3)
        elif d in ("date", "datetime"):
            data[name] = pd.date_range("2024-01-01", periods=rows, freq="D").strftime("%Y-%m-%d")
        elif d == "boolean":
            data[name] = (np.arange(rows) % 2 == 0)
        else:
            data[name] = [f"{name[:1].upper()}{k % 4 + 1}" for k in range(rows)]
    return pd.DataFrame(data)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dxp")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "source_data"))
    ap.add_argument("--rows", type=int, default=200)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    tables = read_tables(Path(a.dxp).read_bytes())
    if not tables:
        sys.exit("No tables found in the DXP.")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, cols in tables.items():
        target = out / f"{name}.csv"
        if target.exists() and not a.force:
            print(f"kept     {target.name}  (exists; use --force to replace)")
            continue
        make_table(cols, a.rows).to_csv(target, index=False)
        print(f"wrote    {target.name}  columns: " + ", ".join(c for c, _ in cols))
    print("\nThese values are made up. They only prove the pipeline runs.")


if __name__ == "__main__":
    main()
