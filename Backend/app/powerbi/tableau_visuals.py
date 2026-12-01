"""Tableau worksheets / dashboards -> the visual dicts the PBIP report builder draws.

Same output as dxp_visuals.resolve_visuals: id, title, spotfire_type (kept as the key name the builder reads;
holds the Tableau type here), status (CONVERTED | PARTIAL | NOT_CONVERTED), target (Power BI visualType),
table, bindings {role: [{column, agg} | {measure, table}]}, page, page_title, bounds {x, y, w, h} as 0..1,
filters [{column, kind: in|range, ...}], notes.

What is converted (nothing is invented; whatever cannot be converted is listed in the notes):
  * mark types: Bar (column / bar, stacked when a colour dimension is used), Line, Area, Pie, Circle / Shape /
    scatter (two measures), Text and Square cross-tabs (matrix), single-number sheets (card), Square with a size
    measure (treemap), Map, and dual-axis Bar + Line (combo chart)
  * calculated fields that were translated to measures are bound as MEASURES; a field that was not translated
    (table calculation, unsupported formula) is left out and named in the notes
  * colour dimension -> legend, worksheet filters (members / ranges) -> visual-level filters
  * dashboard: layout positions, quick filters -> slicers, text zones -> text boxes
Not copied: colours, sort order, axis settings, reference lines, tooltips (Power BI draws its own defaults).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Optional

import pandas as pd

from app.services.tableau_service import TableauExtractError, _read_twb

_INST = re.compile(r"\.\[([A-Za-z-]+):(.+?):([a-z]{2})\]")
# Tableau derivation code -> Power BI aggregation function id (0 Sum, 1 Average, 2 Count, 3 Min, 4 Max,
# 5 Distinct count, 6 Median)
_AGG = {"sum": 0, "avg": 1, "cnt": 2, "min": 3, "max": 4, "ctd": 5, "med": 6}
_DATE_DERIV = {"tmn", "tyr", "yr", "mn", "qr", "tqr", "dy", "tdy", "wk", "twk", "hr", "thr", "tmi", "tsc", "md", "wd"}
_NO_VISUAL = {"gantt bar": "Gantt", "gantt": "Gantt", "polygon": "Polygon", "multipolygon": "Polygon",
              "density": "Density"}
_GENERATED = {"latitude (generated)", "longitude (generated)", "number of records", "measure names",
              "measure values"}


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower() or "x"


def _fields(text: str) -> list[tuple[str, str]]:
    """[(derivation, name)] of every field instance in a shelf / encoding string."""
    return [(d.lower(), c) for d, c, _ in _INST.findall(text or "")]


def _have(df: pd.DataFrame, col: str) -> Optional[str]:
    return next((str(c) for c in df.columns if str(c).lower() == col.lower()), None)


def _pick_table(tables: dict[str, pd.DataFrame], cols: list[str]) -> Optional[str]:
    best, score = None, 0
    for t, df in tables.items():
        n = sum(1 for c in cols if _have(df, c))
        if n > score:
            best, score = t, n
    return best


def _is_numeric(df: pd.DataFrame, col: str) -> bool:
    return pd.api.types.is_numeric_dtype(df[col]) and not pd.api.types.is_bool_dtype(df[col])


# ------------------------------------------------------------------ workbook-level lookups
def _calc_fields(root: ET.Element) -> dict[str, dict]:
    """Calculated fields of the workbook: internal name (Calculation_123) -> {caption, role, formula}."""
    out: dict[str, dict] = {}
    for col in root.iter("column"):
        calc = col.find("calculation")
        if calc is None or calc.get("class") != "tableau":
            continue
        name = (col.get("name") or "").strip("[]")
        if name.lower().startswith("parameter") or not name:
            continue
        out[name] = {"caption": col.get("caption") or name, "role": col.get("role") or "measure",
                     "formula": calc.get("formula") or ""}
    return out


def _measure_lookup(measures: Optional[list[dict]]) -> dict[str, dict]:
    """Translated measures of the plan by the calculated field's caption (case-insensitive)."""
    return {str(m.get("itemName", "")).lower(): m for m in (measures or [])}


# ------------------------------------------------------------------ one worksheet
class _Sheet:
    """Everything the converter needs from one <worksheet>."""

    def __init__(self, ws: ET.Element, calcs: dict[str, dict]):
        self.ws, self.calcs = ws, calcs
        self.name = ws.get("name", "Sheet")
        self.rows = _fields(ws.findtext("./table/rows"))
        self.cols = _fields(ws.findtext("./table/cols"))
        self.enc: dict[str, list[tuple[str, str]]] = {}
        self.panes: list[dict[str, Any]] = []
        for pane in ws.iterfind("./table/panes/pane"):
            mark = next((m.get("class") for m in pane.iter("mark") if m.get("class")), None)
            for e in pane.iterfind("./encodings/*"):
                self.enc.setdefault(e.tag, []).extend(_fields(e.get("column", "")))
            axis = _fields(pane.get("y-axis-name") or "")
            self.panes.append({"mark": mark, "axis": axis[0] if axis else None})
        self.mark = next((p["mark"] for p in self.panes if p["mark"]), None) or \
            next((m.get("class") for m in ws.iter("mark") if m.get("class")), "Automatic")

    # ---- field classification
    def is_calc(self, f: tuple[str, str]) -> bool:
        return f[1] in self.calcs

    def is_measure(self, f: tuple[str, str]) -> bool:
        d, c = f
        if d == "usr":
            return self.calcs.get(c, {}).get("role") == "measure"
        return d in _AGG

    def everything(self) -> list[tuple[str, str]]:
        return self.rows + self.cols + [f for v in self.enc.values() for f in v]


def _filters_of(ws: ET.Element) -> list[dict]:
    """Worksheet filters Power BI can express: member lists and quantitative ranges."""
    out = []
    for f in ws.iterfind("./table/view/filter"):
        cols = _fields(f.get("column", ""))
        if not cols:
            continue
        d, c = cols[0]
        if f.get("class") == "categorical":
            members: list[str] = []
            exclude = False
            for g in f.iter("groupfilter"):
                fn = g.get("function")
                if fn == "member" and g.get("member") is not None:
                    members.append(g.get("member").strip('"'))
                elif fn == "except":
                    exclude = True
            if members and not exclude:
                out.append({"column": c, "kind": "in", "values": members})
            else:
                out.append({"column": c, "kind": "unsupported",
                            "why": "an exclusion or computed filter (not copied)" if exclude else
                                   "a filter that is not a plain list of members (not copied)"})
        elif f.get("class") == "quantitative":
            lo, hi = (f.findtext("min") or "").strip(), (f.findtext("max") or "").strip()
            if lo or hi:
                out.append({"column": c, "kind": "range", "min": lo or None, "max": hi or None})
    return out


def _worksheet(ws: ET.Element, tables: dict[str, pd.DataFrame], calcs: dict[str, dict],
               measures: dict[str, dict]) -> dict[str, Any]:
    sh = _Sheet(ws, calcs)
    rec: dict[str, Any] = {"title": sh.name, "spotfire_type": f"Tableau {sh.mark}", "target": None, "table": None,
                           "bindings": {}, "status": "NOT_CONVERTED", "text": None, "notes": [], "filters": []}
    mark = (sh.mark or "Automatic").lower()
    if mark in _NO_VISUAL:
        rec["notes"].append(f"{_NO_VISUAL[mark]} charts have no Power BI equivalent.")
        return rec

    allf = sh.everything()
    real = [f for f in allf if f[1].lower() not in _GENERATED]
    wanted = [c for d, c in real if not sh.is_calc((d, c))]
    t = _pick_table(tables, wanted)
    if t is None:
        rec["notes"].append("None of the worksheet's fields is a column of a loaded table: "
                            + (", ".join(sorted(set(c for _, c in real))) or "no fields") + ".")
        return rec
    df, miss = tables[t], []

    def one(f: tuple[str, str]) -> Optional[dict]:
        """A bindable item for one field instance, or None (and a note in `miss`)."""
        d, c = f
        if c.lower() in _GENERATED:
            if c.lower() == "number of records":
                miss.append("Number of Records (use a COUNT measure)")
            return None
        if sh.is_calc(f):
            cap = calcs[c]["caption"]
            m = measures.get(cap.lower())
            if m is not None and sh.is_measure(f):
                return {"measure": m["measure"], "table": m["table"]}
            miss.append(f"{cap} (calculated field: "
                        + ("not translated to a measure" if sh.is_measure(f) else "calculated dimension") + ")")
            return None
        col = _have(df, c)
        if col is None:
            miss.append(c)
            return None
        if d in _AGG:
            if not _is_numeric(df, col) and _AGG[d] not in (2, 5):
                miss.append(f"{col} (not numeric)")
                return None
            return {"column": col, "agg": _AGG[d]}
        return {"column": col, "agg": None}

    def many(fs: list[tuple[str, str]]) -> list[dict]:
        out, seen = [], set()
        for f in fs:
            it = one(f)
            if it is None:
                continue
            key = (it.get("measure") or it.get("column"), it.get("agg"))
            if key not in seen:
                seen.add(key)
                out.append(it)
        return out

    dims = [f for f in real if not sh.is_measure(f)]
    meas = [f for f in real if sh.is_measure(f)]
    row_dims = [f for f in sh.rows if not sh.is_measure(f) and f[1].lower() not in _GENERATED]
    col_dims = [f for f in sh.cols if not sh.is_measure(f) and f[1].lower() not in _GENERATED]
    row_meas = [f for f in sh.rows if sh.is_measure(f)]
    col_meas = [f for f in sh.cols if sh.is_measure(f)]
    color_dims = [f for f in sh.enc.get("color", []) if not sh.is_measure(f)]
    size_meas = [f for f in sh.enc.get("size", []) + sh.enc.get("wedge-size", []) if sh.is_measure(f)]
    color_meas = [f for f in sh.enc.get("color", []) if sh.is_measure(f)]
    horizontal = bool(col_meas) and not row_meas
    has_date = any(d in _DATE_DERIV for d, _ in dims)
    latlon = any(c.lower() in ("latitude (generated)", "longitude (generated)") for _, c in allf)

    # ---- decide the Power BI visual
    uniq_meas = list(dict.fromkeys(meas + size_meas + color_meas))
    target: Optional[str] = None
    b: dict[str, list[dict]] = {}

    if mark == "map" or latlon:
        target = "map"
        b["Category"] = many(dims[:1])
        sz = many((size_meas or meas)[:1])
        if sz:
            b["Size"] = sz
        rec["notes"].append("Map: set the location column's data category (Country, State, City) in Power BI "
                            "so it can be geocoded; the base map and styling are Power BI's own.")
    elif mark == "pie":
        target = "pieChart"
        b["Category"] = many((color_dims or dims)[:1])
        b["Y"] = many((size_meas or meas)[:1])
    elif mark in ("circle", "shape") and col_meas and row_meas:
        target = "scatterChart"
        b["X"] = many(col_meas[:1])
        b["Y"] = many(row_meas[:1])
        if dims:
            b["Details"] = many(dims[:1])
        if color_dims and (not dims or color_dims[0] != dims[0]):
            b["Series"] = many(color_dims[:1])
        if size_meas:
            b["Size"] = many(size_meas[:1])
    elif mark == "square" and dims and not (row_dims and col_dims) and (size_meas or color_meas):
        target = "treemap"
        b["Group"] = many(dims[:1])
        b["Values"] = many((size_meas or color_meas or meas)[:1])
    elif mark in ("text", "square", "automatic") and (row_dims or col_dims) and (meas or size_meas or color_meas) \
            and (mark != "automatic" or (row_dims and col_dims)):
        target = "pivotTable"
        if row_dims:
            b["Rows"] = many(row_dims)
        if col_dims:
            b["Columns"] = many(col_dims)
        b["Values"] = many(uniq_meas)
        if mark == "square":
            rec["notes"].append("Heat-map colouring is not copied; add conditional formatting in Power BI.")
    elif not dims and len(uniq_meas) >= 1 and mark in ("text", "automatic", "square"):
        target = "card"
        b["Values"] = many(uniq_meas[:1])
        if len(uniq_meas) > 1:
            rec["notes"].append("A card shows one value; the other measures of the sheet are left out.")
    elif mark in ("bar", "line", "area", "automatic") and dims and meas:
        pane_marks = [p["mark"].lower() for p in sh.panes if p["mark"]]
        combo = len(set(pane_marks)) > 1 and {"bar", "line"} <= set(pane_marks)
        cat_src = [d for d in dims if d not in color_dims] or dims
        cat = many(cat_src[:1])
        legend = many(color_dims[:1]) if color_dims and len(uniq_meas) == 1 else []
        if combo:
            target = "lineClusteredColumnComboChart"
            bar_axis = {p["axis"] for p in sh.panes if p["mark"] and p["mark"].lower() == "bar" and p["axis"]}
            ys_bar = [f for f in meas if f in bar_axis]
            ys_line = [f for f in meas if f not in bar_axis]
            if not ys_bar or not ys_line:                         # panes did not say which axis is which
                ys_bar, ys_line = meas[:1], meas[1:]
            b["Y"], b["Y2"] = many(ys_bar), many(ys_line)
            rec["notes"].append("Dual-axis Bar + Line is drawn as a combo chart (secondary axis).")
        elif mark == "area":
            target = "stackedAreaChart" if legend else "areaChart"
            b["Y"] = many(meas)
        elif mark == "line" or (mark == "automatic" and has_date):
            target = "lineChart"
            b["Y"] = many(meas)
        else:
            if legend:
                target = "stackedBarChart" if horizontal else "stackedColumnChart"
            else:
                target = "clusteredBarChart" if horizontal else "clusteredColumnChart"
            b["Y"] = many(meas)
        b["Category"] = cat
        if legend and target != "lineClusteredColumnComboChart":
            b["Series"] = legend
        if len(cat_src) > 1 and not legend:
            rec["notes"].append("Only the first dimension is used as the category; extra dimensions are left out.")
    else:
        rec["notes"].append(f"Mark type '{sh.mark}' with these fields has no mapped Power BI visual.")
        return rec

    # ---- completeness
    need = {"pieChart": ("Category", "Y"), "scatterChart": ("X", "Y"), "treemap": ("Group", "Values"),
            "pivotTable": ("Values",), "card": ("Values",), "map": ("Category",)}.get(
        target, ("Category", "Y"))
    b = {k: v for k, v in b.items() if v}
    if any(k not in b for k in need):
        rec["notes"].append("Could not build it: " + ", ".join(k for k in need if k not in b) +
                            " has no usable field" + (f" (not drawn: {', '.join(sorted(set(miss)))})." if miss else "."))
        return rec
    if target == "pivotTable" and "Rows" not in b and "Columns" not in b:
        rec["notes"].append("A table needs at least one dimension and one measure.")
        return rec

    rec.update(target=target, table=t, bindings=b, status="PARTIAL" if miss or target == "map" else "CONVERTED")
    if miss:
        rec["notes"].append("Fields not drawn: " + "; ".join(sorted(set(miss))) + ".")
    # ---- worksheet filters
    for f in _filters_of(ws):
        col = _have(df, f["column"])
        if col is None:
            rec["notes"].append(f"Filter on [{f['column']}] was not copied (not a column of the loaded data).")
            rec["status"] = "PARTIAL"
        elif f["kind"] == "unsupported":
            rec["notes"].append(f"Filter on [{col}]: {f['why']}.")
            rec["status"] = "PARTIAL"
        else:
            rec["filters"].append({**f, "column": col})
    rec["notes"].append("Power BI draws its own default styling; colours, sort and axis settings are not copied.")
    return rec


# ------------------------------------------------------------------ dashboards and the whole workbook
def _zone_text(z: ET.Element) -> str:
    return "".join((r.text or "") for r in z.iter("run")).strip()


def tableau_visuals(file_bytes: bytes, filename: str, tables: dict[str, pd.DataFrame],
                    measures: Optional[list[dict]] = None) -> list[dict]:
    """measures: plan["measures"], so calculated fields that were translated are bound as Power BI measures."""
    try:
        xml_bytes, _ = _read_twb(file_bytes, filename)
        root = ET.fromstring(xml_bytes)
    except (TableauExtractError, ET.ParseError):
        return []
    calcs, mlook = _calc_fields(root), _measure_lookup(measures)
    sheets = {ws.get("name", "Sheet"): _worksheet(ws, tables, calcs, mlook)
              for ws in root.findall("./worksheets/worksheet")}
    out: list[dict] = []
    placed: set[str] = set()
    dashboards = root.findall("./dashboards/dashboard")

    def pos(z: ET.Element) -> dict:
        try:
            x, y, w, h = (float(z.get(k, 0)) / 100000.0 for k in ("x", "y", "w", "h"))
        except ValueError:
            x = y = 0.0
            w = h = 0.5
        return {"x": x, "y": y, "w": w, "h": h}

    for pi, db in enumerate(dashboards):
        n, title = 0, db.get("name", f"Dashboard {pi + 1}")
        for z in db.iter("zone"):
            nm, kind = z.get("name"), z.get("type-v2") or ""
            base = {"page": pi, "page_title": title, "bounds": pos(z), "filters": []}
            n += 1
            if kind == "filter" and z.get("param"):
                cols = _fields(z.get("param"))
                col = cols[0][1] if cols else None
                tname = _pick_table(tables, [col]) if col else None
                real = _have(tables[tname], col) if tname else None
                if real is None:
                    continue
                out.append({**base, "id": f"tbl_{_slug(title)}_slicer_{n}", "title": real,
                            "spotfire_type": "Tableau quick filter", "target": "slicer", "table": tname,
                            "text": None, "bindings": {"Values": [{"column": real, "agg": None}]},
                            "status": "CONVERTED",
                            "notes": ["Quick filter -> slicer (the selection state is not copied)."]})
            elif kind == "text":
                txt = _zone_text(z)
                if txt:
                    out.append({**base, "id": f"tbl_{_slug(title)}_text_{n}", "title": "",
                                "spotfire_type": "Tableau text", "target": "textbox", "table": None,
                                "bindings": {}, "text": txt, "status": "CONVERTED", "notes": []})
            elif kind == "title":
                out.append({**base, "id": f"tbl_{_slug(title)}_title_{n}", "title": title,
                            "spotfire_type": "Tableau title", "target": "textbox", "table": None,
                            "bindings": {}, "text": "", "status": "CONVERTED", "notes": []})
            elif kind == "paramctrl":
                out.append({**base, "id": f"tbl_{_slug(title)}_param_{n}", "title": "Parameter control",
                            "spotfire_type": "Tableau parameter control", "target": None, "table": None,
                            "bindings": {}, "text": None, "status": "NOT_CONVERTED",
                            "notes": ["Parameter control: the parameter's current value was inlined into the "
                                      "measures; build a What-If parameter in Power BI to make it selectable."]})
            elif nm and nm in sheets:
                v = dict(sheets[nm])
                v.update(id=f"tbl_{_slug(title)}_{_slug(nm)}_{n}", **base)
                v["notes"] = list(sheets[nm]["notes"])
                v["filters"] = list(sheets[nm]["filters"])
                out.append(v)
                placed.add(nm)
            elif kind in ("bitmap", "web"):
                out.append({**base, "id": f"tbl_{_slug(title)}_{kind}_{n}", "title": kind.title() + " object",
                            "spotfire_type": f"Tableau {kind}", "target": None, "table": None, "bindings": {},
                            "text": None, "status": "NOT_CONVERTED",
                            "notes": [f"A {kind} object on the dashboard is not converted."]})
    loose_page = len(dashboards)
    for nm, rec in sheets.items():
        if nm in placed:
            continue
        v = dict(rec, notes=list(rec["notes"]), filters=list(rec["filters"]))
        v.update(id=f"tbl_sheet_{_slug(nm)}", page=loose_page, page_title="Worksheets", bounds=None)
        out.append(v)
    return out


def conversion_report(visuals: list[dict]) -> str:
    lines = ["Tableau worksheets -> Power BI report", ""]
    if not visuals:
        return "\n".join(lines + ["The workbook has no worksheets."]) + "\n"
    for v in visuals:
        where = f"page '{v.get('page_title')}'" if v.get("page_title") else "not on a dashboard"
        lines.append(f"[{v['status']}] {v.get('title')} ({v.get('spotfire_type')}) - {where}"
                     + (f" -> Power BI {v['target']}" if v.get("target") else ""))
        for n in v.get("notes") or []:
            lines.append(f"    - {n}")
    return "\n".join(lines) + "\n"
