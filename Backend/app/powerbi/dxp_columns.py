"""Which columns belong to which data table in a DXP (read from AnalysisDocument.xml).

Used to match embedded SBDF data parts to tables by their column names when the part file names say nothing
about the table. Uses the same XML helpers as the inventory upload, so both see the DXP the same way.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from app.services import upload_service as U


def dxp_table_columns(analysis_xml: bytes) -> dict[str, list[str]]:
    """{table name: [column names]}. Empty when the XML has no readable tables/columns."""
    root = ET.fromstring(analysis_xml)
    type_map = U._build_type_map(root)
    object_map = U._build_object_map(root)

    tables: dict[str, str] = {}                                  # object id -> table name
    columns: dict[str, tuple[str, list[str]]] = {}               # object id -> (name, referenced ids)
    refs_of: dict[str, list[str]] = {}
    for oid, obj in object_map.items():
        ftype = U._resolve_type(obj, type_map)
        if not ftype or "collection" in ftype.lower():
            continue
        fields = U._collect_fields(obj)
        if U._is_type(ftype, "Spotfire.Dxp.Data.DataTable"):
            tables[oid] = U._extract_name(fields) or f"DataTable_{oid}"
            refs_of[oid] = U._extract_reference_ids(obj, object_map)
        elif U._is_type(ftype, "Spotfire.Dxp.Data.DataColumn"):
            name = U._extract_name(fields)
            if name:
                columns[oid] = (name, U._extract_reference_ids(obj, object_map))

    out: dict[str, list[str]] = {name: [] for name in tables.values()}

    def add(table_id: str, col: str) -> None:
        bucket = out[tables[table_id]]
        if col not in bucket:
            bucket.append(col)

    # a column that points at its table
    for cid, (cname, refs) in columns.items():
        owner = next((r for r in refs if r in tables), None)
        if owner:
            add(owner, cname)
    # a table that points at its columns (directly or through a collection, up to 3 hops)
    for tid, refs in refs_of.items():
        seen, frontier = {tid}, list(refs)
        for _ in range(3):
            nxt: list[str] = []
            for r in frontier:
                if r in seen:
                    continue
                seen.add(r)
                if r in columns:
                    add(tid, columns[r][0])
                elif r in object_map and r not in tables:
                    nxt.extend(U._extract_reference_ids(object_map[r], object_map))
            frontier = nxt
    return {t: c for t, c in out.items() if c}
