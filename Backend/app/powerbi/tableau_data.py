"""Row data for Tableau tables, read from the stored .twbx (embedded CSV / Excel files).

Nothing is invented: a table whose data cannot be read is reported as missing with the reason.
A .twb (no embedded data) and Hyper extracts (.hyper) cannot be read here; for those, put
<table>.csv / .xlsx in ASSUREBI_SOURCE_DATA_DIR (that folder is always checked first).
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pandas as pd


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_DATA_EXTS = (".csv", ".txt", ".xlsx", ".xls")


def _read_member(z: zipfile.ZipFile, member: str) -> pd.DataFrame:
    data = z.read(member)
    low = member.lower()
    if low.endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(data))
    return pd.read_csv(io.BytesIO(data), sep=None, engine="python")


class TableauTables(dict):
    """The tables of a Tableau snapshot. The marker lets the translator know which formula language applies."""
    platform = "tableau"


def load_tableau_tables(path: Path, names: list[str], out) -> None:
    """Fill out.tables / out.provenance / out.missing for every name in `names`."""
    if path.suffix.lower() != ".twbx":
        for n in names:
            out.missing[n] = ("The workbook was uploaded as .twb, which has no embedded data. Upload the "
                              ".twbx, or put the table as a CSV/Excel file in ASSUREBI_SOURCE_DATA_DIR.")
        return
    try:
        z = zipfile.ZipFile(io.BytesIO(path.read_bytes()))
    except zipfile.BadZipFile:
        for n in names:
            out.missing[n] = "The stored .twbx is not a valid zip package."
        return
    with z:
        members = [i.filename for i in z.infolist() if not i.is_dir()]
        data_files = [m for m in members if m.lower().endswith(_DATA_EXTS)]
        hyper = [m for m in members if m.lower().endswith(".hyper")]
        for name in names:
            hit = [m for m in data_files if _norm(name) and _norm(name) == _norm(Path(m).stem)]
            if not hit:
                hit = [m for m in data_files if _norm(name) and _norm(name) in _norm(Path(m).stem)]
            if not hit and len(names) == 1 and len(data_files) == 1:
                hit = data_files
            if len(hit) == 1:
                try:
                    out.tables[name] = _read_member(z, hit[0])
                    out.provenance[name] = f"twbx:{hit[0]}"
                except Exception as exc:  # noqa: BLE001
                    out.missing[name] = f"Data file '{hit[0]}' could not be read: {exc}"
            elif len(hit) > 1:
                out.missing[name] = f"Several embedded files match table '{name}': {', '.join(hit)}."
            elif hyper:
                df, why = _read_hyper(z, hyper, name, len(names))
                if df is not None:
                    out.tables[name] = df
                    out.provenance[name] = f"twbx:{hyper[0]} (Hyper)"
                else:
                    out.missing[name] = why
            else:
                out.missing[name] = (f"No embedded CSV/Excel file matches table '{name}'. Embedded data "
                                     f"files: {', '.join(data_files) or 'none'}.")


def _read_hyper(z: zipfile.ZipFile, hypers: list[str], table: str, n_wanted: int):
    """Rows of one table from a Hyper extract inside the .twbx -> (DataFrame, None) or (None, reason).
    Needs the optional 'tableauhyperapi' package (not installed by default; NOT tested in the offline suite)."""
    try:
        from tableauhyperapi import Connection, HyperProcess, Telemetry
    except Exception:  # noqa: BLE001
        return None, ("The workbook stores its data in a Hyper extract (.hyper). Install the 'tableauhyperapi' "
                      "package on the server so it can be read, or export the table to CSV/Excel and put it in "
                      "ASSUREBI_SOURCE_DATA_DIR.")
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as tmp:
            found: list[tuple[str, str, object]] = []          # (hyper file, table label, TableName)
            paths = {}
            for h in hypers:
                path = Path(tmp) / Path(h).name
                path.write_bytes(z.read(h))
                paths[h] = path
            with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU) as hp:
                for h, path in paths.items():
                    with Connection(hp.endpoint, str(path)) as cn:
                        for schema in cn.catalog.get_schema_names():
                            for tn in cn.catalog.get_table_names(schema):
                                found.append((h, str(tn.name).strip('"'), tn))
                hit = [f for f in found if _norm(f[1]) == _norm(table)] or \
                      [f for f in found if _norm(table) and _norm(table) in _norm(f[1])]
                if not hit and n_wanted == 1 and len(found) == 1:
                    hit = found                                   # single-table extract ("Extract"."Extract")
                if len(hit) != 1:
                    return None, (f"No single Hyper table matches '{table}'. Tables in the extract: "
                                  f"{', '.join(f[1] for f in found) or 'none'}.")
                h, _, tn = hit[0]
                with Connection(hp.endpoint, str(paths[h])) as cn:
                    cols = [str(c.name).strip('"') for c in cn.catalog.get_table_definition(tn).columns]
                    rows = cn.execute_list_query(f"SELECT * FROM {tn}")
                return pd.DataFrame(rows, columns=cols), None
    except Exception as exc:  # noqa: BLE001
        return None, f"The Hyper extract could not be read: {exc}"


def stored_tableau_path(settings, tenant_id: str, application_id: str, snapshot_id: str):
    """Path of the stored Tableau workbook of a snapshot, or None when the snapshot is not a Tableau upload."""
    from app.powerbi.source_data import _store_path
    base = _store_path(settings, tenant_id, application_id, snapshot_id)
    if base.exists():                       # a Spotfire DXP is stored under this snapshot
        return None
    return next((p for p in (base.with_suffix(".twbx"), base.with_suffix(".twb")) if p.exists()), None)
