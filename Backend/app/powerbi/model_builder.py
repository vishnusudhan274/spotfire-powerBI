"""model.bim (TMSL) for a Fabric semantic model, built from the source rows.

Import-mode tables. Rows are embedded in each table's M query (deflate+base64
JSON), so the model needs no external data source or credentials.
"""
from __future__ import annotations

import base64
import json
import zlib
from dataclasses import dataclass

import pandas as pd

from app.powerbi.config import Settings


class ModelTooLarge(RuntimeError):
    pass


@dataclass
class MeasureDef:
    name: str
    table: str
    dax: str


def _col_type(s: pd.Series) -> tuple[str, str]:
    if pd.api.types.is_bool_dtype(s):
        return "boolean", "type logical"
    if pd.api.types.is_integer_dtype(s):
        return "int64", "Int64.Type"
    if pd.api.types.is_float_dtype(s):
        return "double", "type number"
    if pd.api.types.is_datetime64_any_dtype(s):
        return "dateTime", "type datetime"
    return "string", "type text"


def _cell(v, kind: str):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    if kind == "dateTime":
        return pd.Timestamp(v).isoformat()
    if kind == "string":
        return str(v)
    if kind == "boolean":
        return bool(v)
    if kind == "int64":
        return int(v)
    return float(v)


def _m_expression(df: pd.DataFrame, kinds: list[tuple[str, str]]) -> list[str]:
    rows = [[_cell(v, k[0]) for v, k in zip(r, kinds)] for r in df.itertuples(index=False, name=None)]
    raw = json.dumps(rows, separators=(",", ":"), allow_nan=False).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = base64.b64encode(co.compress(raw) + co.flush()).decode("ascii")
    chunks = [packed[i:i + 3000] for i in range(0, len(packed), 3000)] or [""]
    names = ", ".join(json.dumps(str(c)) for c in df.columns)
    types = ", ".join(f'{{{json.dumps(str(c))}, {k[1]}}}' for c, k in zip(df.columns, kinds))
    lines = ["let", "  Packed ="]
    for i, ch in enumerate(chunks):
        lines.append(f'    "{ch}"' + (" &" if i < len(chunks) - 1 else ","))
    lines += [
        "  Rows = Json.Document(Binary.Decompress(Binary.FromText(Packed, BinaryEncoding.Base64), Compression.Deflate)),",
        f"  Tbl = Table.FromRows(Rows, {{{names}}}),",
        f'  Typed = Table.TransformColumnTypes(Tbl, {{{types}}}, "en-US")',
        "in", "  Typed"]
    return lines


def build_model_bim(s: Settings, model_name: str, tables: dict[str, pd.DataFrame],
                    measures: list[MeasureDef]) -> dict:
    out_tables = []
    for tname, df in tables.items():
        if len(df) > s.max_embed_rows:
            raise ModelTooLarge(
                f"Table '{tname}' has {len(df)} rows; limit for embedded loading is "
                f"{s.max_embed_rows} (ASSUREBI_MAX_EMBED_ROWS).")
        kinds = [_col_type(df[c]) for c in df.columns]
        out_tables.append({
            "name": tname,
            "columns": [{"name": str(c), "dataType": k[0], "sourceColumn": str(c),
                         "summarizeBy": "none"} for c, k in zip(df.columns, kinds)],
            "partitions": [{"name": tname, "mode": "import",
                            "source": {"type": "m", "expression": _m_expression(df, kinds)}}],
            "measures": [{"name": m.name, "expression": m.dax}
                         for m in measures if m.table == tname],
        })
    return {
        "name": model_name,
        "compatibilityLevel": 1567,
        "model": {"culture": "en-US", "defaultPowerBIDataSourceVersion": "powerBI_V3",
                  "discourageImplicitMeasures": True, "tables": out_tables},
    }
