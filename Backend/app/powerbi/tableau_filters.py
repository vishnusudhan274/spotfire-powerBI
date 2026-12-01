"""Filters defined in a Tableau workbook, in the same format as dxp_filters.parse_filters:
{"filters": [ {table, column, datatype, kind, filterType, state, low, high} ], "notes": [..]}
kind: "range" (quantitative filter) | "item" (categorical / list). Used to propose journeys.
Worksheet filters and dashboard quick filters are both read.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from app.services.tableau_service import TableauExtractError, _read_twb

_INST = re.compile(r"\.\[([A-Za-z-]+):(.+?):([a-z]{2})\]\s*$")


def _column_of(ref: str) -> str | None:
    """'[federated.x].[none:Segment:nk]' -> 'Segment'."""
    m = _INST.search(ref or "")
    return m.group(2) if m else None


def parse_tableau_filters(file_bytes: bytes, filename: str) -> dict:
    notes: list[str] = []
    try:
        xml_bytes, _ = _read_twb(file_bytes, filename)
        root = ET.fromstring(xml_bytes)
    except (TableauExtractError, ET.ParseError) as exc:
        return {"filters": [], "notes": [f"The Tableau workbook could not be read for filters: {exc}"]}

    dtypes = {c.get("name", "").strip("[]"): c.get("datatype") for c in root.iter("column")}
    out: list[dict] = []
    seen: set[str] = set()

    def add(col: str | None, cls: str, low=None, high=None, where: str = "") -> None:
        if not col:
            notes.append(f"A {cls or 'unknown'} filter{where} has no readable column; skipped.")
            return
        if col.lower() in seen:
            return
        seen.add(col.lower())
        kind = "range" if cls == "quantitative" else "item" if cls == "categorical" else "other"
        state = "set" if (kind == "range" and low is not None and high is not None) else (
            "default" if kind == "range" else "unknown")
        out.append({"table": None, "column": col, "datatype": dtypes.get(col), "kind": kind,
                    "filterType": f"tableau-{cls or 'unknown'}", "state": state, "low": low, "high": high})

    for ws in root.findall("./worksheets/worksheet"):
        for f in ws.iter("filter"):
            cls = f.get("class") or ""
            low = (f.findtext("min") or "").strip() or None
            high = (f.findtext("max") or "").strip() or None
            add(_column_of(f.get("column", "")), cls, low, high, f" on worksheet '{ws.get('name')}'")
    for z in root.iter("zone"):
        if z.get("type-v2") == "filter" and z.get("param"):
            add(_column_of(z.get("param")), "categorical", where=" quick filter")
    if not out:
        notes.append("The workbook defines no readable filters.")
    return {"filters": out, "notes": notes}
