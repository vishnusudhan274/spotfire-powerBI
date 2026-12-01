"""Read the filters a Spotfire analysis defines (Filter panel) straight from the DXP.

AnalysisDocument.xml is Spotfire's object-graph serialisation: <Object Id="n"> elements that point
at each other with <ObjectRef Value="n"/>. A Filter panel is  TableGroup (-> DataTable) -> FilterHandle
-> Filter -> FilterBase (RangeFilter, ...) -> DataColumn.

What this reads, per filter:  table, column, data type, filter kind, and - when the saved state is a
narrowed numeric range - its low / high.  When the saved state is the default (the whole range) or
the filter kind is not understood, no value is invented: state is reported as "default" / "unknown"
and the journey builder picks a test value from the data instead (and says so).
"""
from __future__ import annotations

import io
import re
import zipfile
from typing import Any, Optional
import xml.etree.ElementTree as ET

MAX_DEPTH = 5
_SCALARS = {"Int", "Bool", "Double", "Long", "Byte", "Float", "DateTime", "Short", "Decimal", "Char"}


class _Doc:
    def __init__(self, xml_text: str):
        xml_text = re.sub(r'\sxmlns="[^"]+"', "", xml_text, count=1)
        self.root = ET.fromstring(xml_text)
        self.objs = {e.get("Id"): e for e in self.root.iter()
                     if e.get("Id") and e.tag in ("Object", "Array", "Struct", "String")}
        self.types = {e.get("Id"): re.split(r"[,\[]", e.get("FullTypeName") or "")[0]
                      for e in self.root.iter("TypeObject")}
        self.parent = {c: p for p in self.root.iter() for c in p}

    def type_name(self, o: ET.Element) -> str:
        ty = o.find("Type")
        if ty is None or not len(ty):
            return ""
        c = ty[0]
        if c.tag == "TypeRef":
            return self.types.get(c.get("Value"), "")
        return re.split(r"[,\[]", c.get("FullTypeName") or "")[0]

    def field(self, o: ET.Element, name: str, depth: int = MAX_DEPTH, seen: Optional[set] = None) -> Any:
        fs = o.find("Fields")
        if fs is None:
            return None
        for f in fs:
            if f.get("Name") == name and len(f):
                return self.value(f[0], depth, seen or set())
        return None

    def value(self, e: ET.Element, depth: int, seen: set) -> Any:
        """A Python view of a node: scalars as text, objects as dicts (depth-limited, cycle-safe)."""
        if e.tag == "ObjectRef":
            ref = e.get("Value")
            tgt = self.objs.get(ref)
            if tgt is None or ref in seen:
                return None
            return self.value(tgt, depth, seen | {ref})
        if e.tag == "String" or e.tag in _SCALARS:
            return e.get("Value")
        if depth <= 0:
            return None
        if e.tag in ("Object", "Struct"):
            d = {"_t": self.type_name(e).split(".")[-1]}
            fs = e.find("Fields")
            for f in (fs if fs is not None else []):
                if len(f):
                    d[f.get("Name")] = self.value(f[0], depth - 1, seen)
            return d
        if e.tag == "Array":
            els = e.find("Elements")
            return [self.value(k, depth - 1, seen) for k in (els if els is not None else [])]
        return None


def _endpoint_value(ep: Any) -> Optional[str]:
    """A numeric endpoint carries a Value; a bare enum (value__) means 'unrestricted'."""
    if isinstance(ep, dict):
        for k in ("Value", "value", "Number", "Date"):
            if ep.get(k) not in (None, ""):
                return str(ep[k])
    return None


def _kind(type_name: str) -> str:
    t = type_name.lower()
    if "range" in t:
        return "range"
    if any(w in t for w in ("item", "listbox", "checkbox", "radio", "column")):
        return "item"
    return "other"


def _table_of(doc: _Doc, handle: ET.Element) -> Optional[str]:
    node = doc.parent.get(handle)
    while node is not None:
        if node.tag == "Object" and doc.type_name(node).endswith("TableGroup"):
            fs = node.find("Fields")
            for f in (fs if fs is not None else []):
                if f.get("Name") == "DataTable" and len(f):
                    ref = f[0]
                    tgt = doc.objs.get(ref.get("Value")) if ref.tag == "ObjectRef" else None
                    if tgt is not None:
                        return doc.field(tgt, "Name", 1)
        node = doc.parent.get(node)
    return None


def parse_filters(dxp_bytes: bytes) -> dict:
    """{"filters": [ {table, column, datatype, kind, filterType, state, low, high} ], "notes": [..]}"""
    notes: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(dxp_bytes)) as z:
            name = next((n for n in z.namelist() if n.lower() == "analysisdocument.xml"), None)
            if name is None:
                return {"filters": [], "notes": ["AnalysisDocument.xml not found in the DXP."]}
            doc = _Doc(z.read(name).decode("utf-8-sig", "ignore"))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        return {"filters": [], "notes": [f"The DXP could not be read for filters: {exc}"]}

    out: list[dict] = []
    seen_keys: set = set()
    for o in doc.root.iter("Object"):
        if not doc.type_name(o).endswith("Filters.FilterHandle"):
            continue
        fs = o.find("Fields")
        flt_el = None
        for f in (fs if fs is not None else []):
            if f.get("Name") == "Filter" and len(f) and f[0].tag == "ObjectRef":
                flt_el = doc.objs.get(f[0].get("Value"))
        if flt_el is None:
            continue
        base_el = None
        ffs = flt_el.find("Fields")
        for f in (ffs if ffs is not None else []):
            if f.get("Name") == "FilterBase" and len(f):
                base_el = f[0] if f[0].tag == "Object" else doc.objs.get(f[0].get("Value"))
        if base_el is None:
            continue
        ftype = doc.type_name(base_el).split(".")[-1]
        col = doc.field(base_el, "DataColumn", 3)
        col = col.get("Value") if isinstance(col, dict) else None
        cname = col.get("Name") if isinstance(col, dict) else None
        if not cname:
            notes.append(f"A {ftype} filter has no readable column; skipped.")
            continue
        dtype = ((col.get("DataType") or {}).get("name")) if isinstance(col.get("DataType"), dict) else None
        table = _table_of(doc, o)
        kind = _kind(ftype)
        state, low, high = "unknown", None, None
        if kind == "range":
            rng = doc.field(base_el, "ValueRangeImpl", 3) or {}
            low, high = _endpoint_value(rng.get("Low")), _endpoint_value(rng.get("High"))
            state = "set" if (low is not None and high is not None) else "default"
        key = (table, cname)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        out.append({"table": table, "column": cname, "datatype": dtype, "kind": kind,
                    "filterType": ftype, "state": state, "low": low, "high": high})
    if not out:
        notes.append("The DXP defines no readable filters.")
    return {"filters": out, "notes": notes}
