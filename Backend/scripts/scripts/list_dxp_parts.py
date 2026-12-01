"""Show what is inside a DXP (names/sizes only) and which parts look like SBDF data.

Usage:
  python scripts/list_dxp_parts.py path/to/file.dxp           # list the parts
  python scripts/list_dxp_parts.py path/to/file.dxp --match   # also show how parts pair with tables by columns
"""
import sys
import zipfile
from pathlib import Path

SBDF_MAGIC = b"\xdf\x5b"
path = sys.argv[1]
parts = []
with zipfile.ZipFile(path) as z:
    for i in z.infolist():
        if i.is_dir():
            continue
        head = z.read(i.filename)[:2] if i.file_size >= 2 else b""
        is_sbdf = i.filename.lower().endswith(".sbdf") or head == SBDF_MAGIC
        if is_sbdf:
            parts.append(i.filename)
        print(f"{i.file_size:>12}  {i.filename}{'  <-- SBDF data' if is_sbdf else ''}")

    if "--match" in sys.argv:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from app.powerbi.dxp_columns import dxp_table_columns
        from app.powerbi.source_data import _norm, _read_sbdf_bytes
        tables = dxp_table_columns(z.read("AnalysisDocument.xml"))
        print(f"\nTables with known columns in AnalysisDocument.xml: {len(tables)}")
        for t, cols in list(tables.items())[:40]:
            print(f"  {t}: {len(cols)} columns  ({', '.join(cols[:6])}{' ...' if len(cols) > 6 else ''})")
        print(f"\nEmbedded data parts: {len(parts)}")
        for p in parts[:60]:
            try:
                df = _read_sbdf_bytes(z.read(p))
            except Exception as exc:  # noqa: BLE001
                print(f"  {p}: could not be read ({exc})")
                continue
            pc = {_norm(str(c)) for c in df.columns}
            best = max(((len({_norm(c) for c in cols} & pc) / len(pc), t) for t, cols in tables.items()),
                       default=(0, "-"))
            print(f"  {p}: {len(df)} rows, {len(df.columns)} columns -> best table by columns: {best[1]} ({best[0]:.2f})")
