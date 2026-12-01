"""Row data from the Spotfire source - the only input to the semantic model.

1. The uploaded DXP is stored at upload time (store_source_dxp), keyed by snapshot.
2. Embedded SBDF data parts inside the DXP are read with the `spotfire` package.
3. Fallback: ASSUREBI_SOURCE_DATA_DIR with <table>.csv / .xlsx / .sbdf / .parquet.

If neither yields rows for a table, that table is reported as missing. Nothing
is invented.
"""
from __future__ import annotations

import io
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from app.powerbi.config import Settings

SBDF_MAGIC = b"\xdf\x5b"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


@dataclass
class SourceData:
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    provenance: dict[str, str] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)


def _store_path(s: Settings, tenant_id: str, application_id: str, snapshot_id: str) -> Path:
    return s.store_dir / tenant_id / application_id / f"{snapshot_id}.dxp"


def store_source_dxp(s: Settings, file_bytes: bytes, tenant_id: str,
                     application_id: str, snapshot_id: str) -> Path:
    p = _store_path(s, tenant_id, application_id, snapshot_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(file_bytes)
    return p


def store_source_dxp_default(file_bytes: bytes, tenant_id: str, application_id: str,
                             snapshot_id: str) -> Path:
    """Store the uploaded DXP without needing Power BI credentials."""
    import os
    from app.powerbi.config import BACKEND_ROOT
    store_dir = Path(os.getenv("ASSUREBI_SOURCE_STORE") or str(BACKEND_ROOT / "source_store"))
    p = store_dir / tenant_id / application_id / f"{snapshot_id}.dxp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(file_bytes)
    return p


def _read_sbdf_bytes(data: bytes) -> pd.DataFrame:
    from spotfire import sbdf  # pip install spotfire
    with tempfile.NamedTemporaryFile(suffix=".sbdf", delete=False) as f:
        f.write(data)
        tmp = Path(f.name)
    try:
        return sbdf.import_data(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)


def _match_parts_by_columns(z: "zipfile.ZipFile", parts: list[str], remaining: list[str],
                            cache: dict) -> dict[str, tuple[str, float]]:
    """Pair embedded SBDF parts with tables by comparing column names. {table: (part, score)}.

    Needs the table/column links from AnalysisDocument.xml. A pair is accepted only when most of the part's
    columns belong to the table (>= 0.8) and no other candidate scores the same, so nothing is guessed."""
    try:
        from app.powerbi.dxp_columns import dxp_table_columns
        table_cols = dxp_table_columns(z.read("AnalysisDocument.xml"))
    except Exception:  # noqa: BLE001
        return {}
    want = {n: {_norm(c) for c in table_cols.get(n, [])} for n in remaining if table_cols.get(n)}
    if not want or not parts:
        return {}
    part_cols: dict[str, set] = {}
    for p in parts[:400]:
        try:
            cache[p] = _read_sbdf_bytes(z.read(p))
            part_cols[p] = {_norm(str(c)) for c in cache[p].columns}
        except Exception:  # noqa: BLE001
            continue
    cands = []
    for t, tc in want.items():
        for p, pc in part_cols.items():
            inter = len(tc & pc)
            if inter and pc:
                cands.append((inter / len(pc), inter / len(tc | pc), t, p))
    cands.sort(reverse=True)
    out: dict[str, tuple[str, float]] = {}
    used: set[str] = set()
    for score, jac, t, p in cands:
        if score < 0.8 or t in out or p in used:
            continue
        ties = [c for c in cands if c[0] == score and c[1] == jac and (c[2] == t or c[3] == p)]
        if len(ties) > 1:
            continue                                   # ambiguous (e.g. identical column sets): do not guess
        out[t] = (p, round(score, 2))
        used.add(p)
    return out


def _read_file(path: Path) -> pd.DataFrame:
    ext = path.suffix.lower()
    if ext == ".csv":
        return pd.read_csv(path)
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(path)
    if ext == ".parquet":
        return pd.read_parquet(path)
    if ext == ".sbdf":
        return _read_sbdf_bytes(path.read_bytes())
    raise ValueError(f"Unsupported source file type: {path}")


def load_source_tables(s: Settings, tenant_id: str, application_id: str,
                       snapshot_id: str, table_names: list[str]) -> SourceData:
    out = SourceData()
    remaining = list(table_names)

    # 1) explicit data directory
    if s.source_data_dir and s.source_data_dir.is_dir():
        files = {_norm(p.stem): p for p in s.source_data_dir.iterdir() if p.is_file()}
        for name in list(remaining):
            p = files.get(_norm(name))
            if p:
                out.tables[name] = _read_file(p)
                out.provenance[name] = f"file:{p.name}"
                remaining.remove(name)

    # 2a) embedded data in a stored Tableau workbook (.twbx / .twb)
    dxp = _store_path(s, tenant_id, application_id, snapshot_id)
    tab = next((p for p in (dxp.with_suffix('.twbx'), dxp.with_suffix('.twb')) if p.exists()), None)
    if tab is not None and not dxp.exists():
        from app.powerbi.tableau_data import TableauTables, load_tableau_tables
        out.tables = TableauTables(out.tables)
        if remaining:
            load_tableau_tables(tab, remaining, out)
        remaining = [n for n in remaining if n not in out.tables and n not in out.missing]

    # 2b) embedded data in the stored DXP
    dxp_part_names: list[str] | None = None      # None = no stored DXP; [] = DXP has no embedded data
    if remaining and dxp.exists():
        with zipfile.ZipFile(io.BytesIO(dxp.read_bytes())) as z:
            parts = []
            for info in z.infolist():
                if info.is_dir():
                    continue
                head = z.read(info.filename)[:2] if info.file_size >= 2 else b""
                if info.filename.lower().endswith(".sbdf") or head == SBDF_MAGIC:
                    parts.append(info.filename)
            dxp_part_names = list(parts)
            for name in list(remaining):
                hit = [p for p in parts if _norm(name) and _norm(name) in _norm(p)]
                if not hit and len(remaining) == 1 and len(parts) == 1:
                    hit = parts
                if len(hit) == 1:
                    try:
                        out.tables[name] = _read_sbdf_bytes(z.read(hit[0]))
                        out.provenance[name] = f"dxp:{hit[0]}"
                        remaining.remove(name)
                    except Exception as exc:  # noqa: BLE001
                        out.missing[name] = f"SBDF part '{hit[0]}' could not be read: {exc}"
                        remaining.remove(name)
            # names told us nothing for the rest: pair parts with tables by their column names
            if remaining:
                cache: dict = {}
                for name, (part, score) in _match_parts_by_columns(z, parts, remaining, cache).items():
                    out.tables[name] = cache[part]
                    out.provenance[name] = f"dxp:{part} (matched by columns, {score})"
                    remaining.remove(name)
    elif remaining and not dxp.exists():
        for name in remaining:
            out.missing[name] = ("The source DXP was not stored for this snapshot. Re-upload "
                                 "the DXP after installing the upload hook.")
        remaining = []

    if remaining:
        reason = _no_data_reason(s, dxp_part_names)
        for name in remaining:
            out.missing[name] = reason
    return out


def _no_data_reason(s: Settings, part_names: list[str] | None) -> str:
    """One precise sentence about why no rows were found (the same text is stored for every table)."""
    folder = str(s.source_data_dir) if s.source_data_dir else "not set"
    fallback = (f"Alternatively put one file per table, named like the table (<table>.csv, .xlsx, .sbdf or "
                f".parquet), in ASSUREBI_SOURCE_DATA_DIR (currently: {folder}).")
    if part_names is None:
        return "No stored source file was found for this snapshot and no data files matched. " + fallback
    if not part_names:
        return ("The DXP contains no embedded data: its tables are linked to external sources (information "
                "links, databases or files), so there are no rows to read from the file itself. Save the "
                "analysis with the data embedded in Spotfire, then upload it again. " + fallback)
    shown = ", ".join(part_names[:6]) + (" ..." if len(part_names) > 6 else "")
    return (f"The DXP has {len(part_names)} embedded data part(s) ({shown}) but none could be matched to a "
            "table by name or by columns, so no rows were read. " + fallback)
