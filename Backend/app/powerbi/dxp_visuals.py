"""Read the visuals of a Spotfire analysis from the DXP and decide which ones can be built in Power BI.

parse_visuals(dxp_bytes)      -> what the DXP says: type, title, table, columns, axes, text of every visual
resolve_visuals(parsed, tables) -> what AssureBI will build, checked against the data really loaded into the model

Converted: Table, Text area, Bar, Line, Combination (as columns), Scatter, Pie, Treemap, Cross table, and
visualization Mods named like a bar / line / scatter / pie chart (axes "X-axis" / "Y-axis").
Everything else (details-on-demand, maps, KPI charts, other Mods ...) is listed as NOT_CONVERTED with the reason,
never dropped silently. Each visual also carries the page it sits on and its position on that page (read from the
Spotfire layout, see parse_pages), so the Power BI report can follow the Spotfire dashboard. A visual whose columns are not in the loaded data is NOT_CONVERTED (or PARTIAL when only some
columns are missing). When the axes of a visual cannot be understood, the note lists the axes that WERE found, so
the rule can be added. Pure functions: no database, no network.
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import zipfile
from typing import Any, Optional

import pandas as pd

VISUAL_TYPE = "Spotfire.Dxp.Application.Visual"
_COL = re.compile(r"\[([^\[\]]+)\]")


def _items(node: Any) -> list:
    """The elements of a Spotfire collection however it was serialised."""
    if isinstance(node, list):
        return node
    if isinstance(node, dict):
        for k in ("Items", "Nodes", "Elements"):
            if k in node:
                return _items(node[k])
    return []


def _columns_in(expr: Any) -> list[str]:
    return [c.strip() for c in _COL.findall(str(expr or ""))]


def _embedded_mods(zf: zipfile.ZipFile) -> list[dict]:
    """[{id, version, name}] from AnalysisMetadata.json (Spotfire.EmbeddedMod = 'id;version;name;sha')."""
    try:
        meta = json.loads(zf.read("AnalysisMetadata.json").decode("utf-8-sig"))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for p in meta.get("Properties", []):
        if p.get("Key") == "Spotfire.EmbeddedMod":
            for v in p.get("Value", []):
                parts = str(v).split(";")
                if len(parts) >= 3:
                    out.append({"id": parts[0], "version": parts[1], "name": parts[2]})
    return out


def _strip_html(text: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text or "")
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\r", "")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", t)).strip()


_SKIP_KEYS = {"Data", "Legend", "LegendTitleItem", "LegendDescriptionItem", "RuleLegendItem", "HorizontalLegend",
              "Rules", "StyleOverridesJson", "StyleOverrides", "DescriptionExpression", "Coloring", "Metadata",
              "DocumentNodeId", "TypeId", "Details", "Properties"}
_AGG_RE = re.compile(r"\b(sum|avg|average|count|countdistinct|uniquecount|min|max)\s*\(", re.I)


def _expr_text(node: Any) -> Optional[str]:
    """The expression text of an axis-like node, however it was serialised."""
    if not isinstance(node, dict):
        return None
    for path in (("ExpressionTexts", "Expression"), ("Expression",), ("Expression", "Expression")):
        cur: Any = node
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if isinstance(cur, str) and cur.strip():
            return cur.strip()
    return None


def collect_axes(ic: dict) -> dict[str, str]:
    """{label: expression} of every axis-like node of a visual (built-in charts: the field name, e.g. XAxis;
    Mods: the axis Name, e.g. 'X-axis'). Works for any visual type without knowing it in advance."""
    found: dict[str, str] = {}

    def walk(v: Any, label: str) -> None:
        if isinstance(v, dict):
            ex = _expr_text(v)
            if ex and ("Axis" in label or v.get("Name")) and "<" not in ex[:1]:
                found.setdefault(str(v.get("Name") or label), ex)
            for k, x in v.items():
                if k not in _SKIP_KEYS:
                    walk(x, k if k not in ("value", "Items", "Nodes") else label)
        elif isinstance(v, list):
            for x in v:
                walk(x, label)

    walk(ic, "")
    return found


def _role_of(label: str) -> Optional[str]:
    k = re.sub(r"[^a-z]", "", label.lower())
    for role, keys in (("x", ("xaxis", "categoryaxis", "category", "horizontal")), ("y", ("yaxis", "valueaxis", "value", "vertical")),
                       ("color", ("coloraxis", "colorby", "color")), ("size", ("sizeaxis", "sizeby", "size")),
                       ("rows", ("rowaxis", "rows", "row")), ("columns", ("columnaxis", "columnsaxis", "columns", "column")),
                       ("cell", ("cellvalues", "cellaxis", "cell"))):
        if k in keys or any(k.startswith(x) for x in keys if len(x) > 3):
            return role
    return None


def _int(v: Any) -> Optional[int]:
    try:
        return int(float(str(v)))
    except (TypeError, ValueError):
        return None


def parse_pages(doc: Any) -> list[dict]:
    """Pages of the analysis in order, each with where Spotfire put its visuals.

    [{"title": str, "panels": [{"node_id": <visual DocumentNodeId>, "x", "y", "w", "h"}]}]  (x/y/w/h as 0..1 of the page)
    Spotfire stores every VisualPanel's RelativeBounds on a 0..100000 grid of the visual area.
    """
    pages: list[dict] = []
    for e in doc.root.iter("Object"):
        if not doc.type_name(e).endswith("Application.Page"):
            continue
        v = doc.value(e, 10, set())
        if not isinstance(v, dict):
            continue
        te = v.get("TitleExpression")
        title = str(te.get("Expression") if isinstance(te, dict) else (v.get("Title") or "")).strip()
        panels = []
        for vp in _items(v.get("VisualPanels")):
            if not isinstance(vp, dict):
                continue
            b, vis = vp.get("RelativeBounds"), vp.get("Visual")
            if not isinstance(b, dict) or not isinstance(vis, dict) or not vis.get("DocumentNodeId"):
                continue
            x, y, w, h = (_int(b.get(k)) for k in ("x", "y", "width", "height"))
            if None in (x, y, w, h) or w <= 0 or h <= 0:
                continue
            panels.append({"node_id": vis["DocumentNodeId"], "x": x / 100000, "y": y / 100000,
                           "w": w / 100000, "h": h / 100000})
        pages.append({"title": title, "panels": panels})
    return pages


def parse_visuals(dxp_bytes: bytes) -> dict:
    """{"visuals": [...], "notes": [...]}. Never raises: a file that cannot be read gives no visuals and a note."""
    from app.powerbi.dxp_filters import _Doc          # same XML reader the filter parser uses
    try:
        with zipfile.ZipFile(io.BytesIO(dxp_bytes)) as z:
            name = next((n for n in z.namelist() if n.lower() == "analysisdocument.xml"), None)
            if name is None:
                return {"visuals": [], "notes": ["AnalysisDocument.xml not found in the DXP."]}
            doc = _Doc(z.read(name).decode("utf-8-sig", "ignore"))
            mods = _embedded_mods(z)
    except Exception as exc:  # noqa: BLE001
        return {"visuals": [], "pages": [], "notes": [f"The DXP could not be read for visuals: {exc}"]}

    try:
        pages = parse_pages(doc)
    except Exception:  # noqa: BLE001   a layout that cannot be read only costs the positions, not the visuals
        pages = []
    where = {pn["node_id"]: (i, pn) for i, pg in enumerate(pages) for pn in pg["panels"]}

    out: list[dict] = []
    for e in doc.root.iter("Object"):
        if doc.type_name(e) != VISUAL_TYPE:
            continue
        v = doc.value(e, 14, set())
        if not isinstance(v, dict) or not isinstance(v.get("InternalContent"), dict):
            continue
        ic = v["InternalContent"]
        kind = str(ic.get("_t") or "")
        te = v.get("TitleExpression")
        title = str(te.get("Expression") if isinstance(te, dict) else (v.get("Title") or "")).strip()
        data = ic.get("Data") if isinstance(ic.get("Data"), dict) else {}
        dt = data.get("DataTable") if isinstance(data.get("DataTable"), dict) else {}
        node_id = v.get("DocumentNodeId")
        pg_i, pn = where.get(node_id, (None, None))
        rec: dict[str, Any] = {"node_id": node_id, "page": pg_i,
                               "bounds": ({k: pn[k] for k in ("x", "y", "w", "h")} if pn else None),
                               "spotfire_type": (ic.get("TypeId") or {}).get("DisplayName") or kind,
                               "type_name": (ic.get("TypeId") or {}).get("Name") or "",
                               "spotfire_kind": kind, "title": title, "table": dt.get("Name"),
                               "columns": [], "axes": {}, "text": None, "mod": None}
        if kind == "TablePlot":
            rec["columns"] = [str(c.get("Name")) for c in _items((ic.get("TableColumns") or {})) if isinstance(c, dict) and c.get("Name")]
        elif kind == "ModVisualization":
            for ax in _items(ic.get("Axes")):
                ax = ax.get("value") if isinstance(ax, dict) and "value" in ax else ax
                if isinstance(ax, dict) and ax.get("Name"):
                    ex = (ax.get("ExpressionTexts") or {}).get("Expression")
                    rec["axes"][str(ax["Name"])] = _columns_in(ex)
                    rec.setdefault("axis_expressions", {})[str(ax["Name"])] = str(ex or "")
            rec["mod"] = mods[0] if len(mods) == 1 else None
        elif kind == "HtmlTextArea":
            rec["text"] = _strip_html(str(ic.get("HtmlContent") or ""))
        elif kind != "DetailsOnDemandTablePlot":
            rec["axes"] = {lab: _columns_in(ex) for lab, ex in collect_axes(ic).items()}
            rec["axis_expressions"] = collect_axes(ic)
        out.append(rec)
    notes = [] if out else ["The DXP defines no visuals."]
    for i, r in enumerate(out):
        r["id"] = f"vis{i:02d}"
        if not r["title"] or r["title"] == "${AutoTitle}":
            r["title"] = (r["mod"] or {}).get("name") or r["spotfire_type"]
    return {"visuals": out, "pages": [{"title": pg["title"]} for pg in pages], "notes": notes}


def _find(tables: dict[str, pd.DataFrame], name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    low = {t.lower().strip(): t for t in tables}
    return low.get(str(name).lower().strip())


def _cols(df: pd.DataFrame, wanted: list[str]) -> tuple[list[str], list[str]]:
    have = {str(c).lower(): str(c) for c in df.columns}
    ok = [have[w.lower()] for w in wanted if w.lower() in have]
    return ok, [w for w in wanted if w.lower() not in have]


# Power BI visual -> {Power BI role: (Spotfire roles to take it from, is it a measure role?)}
_TARGETS: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
    "clusteredColumnChart": {"Category": (("x",), False), "Y": (("y",), True)},
    "lineChart": {"Category": (("x",), False), "Y": (("y",), True)},
    "scatterChart": {"X": (("x",), False), "Y": (("y",), False)},     # one point per row: no aggregation
    "pieChart": {"Category": (("color", "x"), False), "Y": (("size", "y"), True)},
    "treemap": {"Group": (("color", "x"), False), "Values": (("size", "y"), True)},
    "pivotTable": {"Rows": (("rows",), False), "Columns": (("columns",), False), "Values": (("cell", "y"), True)},
}
# built-in Spotfire visual (matched on the kind / TypeId name) -> Power BI visual
_BUILTIN = (("crosstable", "pivotTable"), ("combination", "clusteredColumnChart"), ("barchart", "clusteredColumnChart"),
            ("linechart", "lineChart"), ("scatter", "scatterChart"), ("piechart", "pieChart"),
            ("treemap", "treemap"))
# visualization Mods are matched on their name
_MOD_NAMES = (("line", "lineChart"), ("scatter", "scatterChart"), ("pie", "pieChart"), ("treemap", "treemap"),
              ("bar", "clusteredColumnChart"), ("column", "clusteredColumnChart"))
_AGG_CODE = {"sum": 0, "avg": 1, "average": 1, "count": 2, "min": 3, "max": 4, "countdistinct": 5, "uniquecount": 5}


def _target_for(rec: dict) -> Optional[str]:
    name = re.sub(r"[^a-z]", "", (rec["spotfire_kind"] + (rec.get("type_name") or "")).lower())
    for key, tgt in _BUILTIN:
        if key in name:
            return tgt
    if rec["spotfire_kind"] == "ModVisualization":
        low = ((rec.get("mod") or {}).get("name") or "").lower()
        for key, tgt in _MOD_NAMES:
            if key in low:
                return tgt
    return None


def _agg_of(expr: str, default: int) -> int:
    m = _AGG_RE.search(expr or "")
    return _AGG_CODE[m.group(1).lower()] if m else default


def _bind(rec: dict, target: str, df: pd.DataFrame) -> tuple[dict, list[str], list[str]]:
    """Fill the Power BI roles of `target` from the visual's axes. -> (bindings, missing columns, problems)."""
    by_role: dict[str, tuple[list[str], str]] = {}
    for label, cols in rec["axes"].items():
        role = _role_of(label)
        if role and cols and role not in by_role:
            by_role[role] = (cols, (rec.get("axis_expressions") or {}).get(label, ""))
    if "vertical" in ((rec.get("mod") or {}).get("name") or "").lower() and "x" in by_role and "y" in by_role:
        by_role["x"], by_role["y"] = by_role["y"], by_role["x"]       # a vertical chart has its category on the Y-axis
    bindings: dict[str, list[dict]] = {}
    missing: list[str] = []
    problems: list[str] = []
    default_agg = 1 if (rec["spotfire_kind"] == "ModVisualization" and target == "lineChart") else 0
    for prole, (sources, is_measure) in _TARGETS[target].items():
        src = next((by_role[r] for r in sources if r in by_role), None)
        if src is None:
            problems.append(f"no {'/'.join(sources)} axis")
            continue
        wanted = src[0] if (is_measure or prole in ("Columns", "Rows", "X", "Y")) else src[0][:1]
        ok, miss = _cols(df, wanted)
        missing += miss
        items = []
        for c in ok:
            if is_measure:
                numeric = pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
                fn = _agg_of(src[1], default_agg)
                if not numeric and fn not in (2, 5):
                    missing.append(f"{c} (not numeric)")
                    continue
                items.append({"column": c, "agg": fn})
            else:
                items.append({"column": c, "agg": None})
        if items:
            bindings[prole] = items
        else:
            problems.append(f"no usable column for {prole}")
    return bindings, missing, problems


def resolve_visuals(parsed: dict, tables: dict[str, pd.DataFrame]) -> list[dict]:
    """What to build, checked against the loaded data.

    Each result: id, title, spotfire_type, status (CONVERTED | PARTIAL | NOT_CONVERTED), target (the Power BI
    visualType or None), table, bindings ({Power BI role: [{column, agg}]}), text, notes.
    """
    res: list[dict] = []
    pages = parsed.get("pages") or []
    for r in parsed.get("visuals", []):
        base = {"id": r["id"], "title": r["title"], "spotfire_type": r["spotfire_type"], "target": None,
                "page": r.get("page"), "bounds": r.get("bounds"),
                "page_title": (pages[r["page"]].get("title") if r.get("page") is not None and r["page"] < len(pages)
                               else None),
                "status": "NOT_CONVERTED", "table": None, "bindings": {}, "text": None, "notes": []}
        kind = r["spotfire_kind"]
        if kind == "HtmlTextArea":
            if r["text"]:
                base.update(target="textbox", status="CONVERTED", text=r["text"])
            else:
                base["notes"].append("The text area is empty.")
            res.append(base)
            continue
        if kind == "DetailsOnDemandTablePlot":
            base["notes"].append("Details-on-demand has no direct Power BI visual (use a tooltip page or drill-through).")
            res.append(base)
            continue
        t = _find(tables, r["table"])
        if t is None:
            base["notes"].append(f"The data table '{r['table']}' is not among the tables loaded into the model.")
            res.append(base)
            continue
        base["table"] = t
        if kind == "TablePlot":
            ok, miss = _cols(tables[t], r["columns"])
            if not ok:
                base["notes"].append("None of the table's columns exist in the loaded data: " + ", ".join(miss) + ".")
            else:
                base.update(target="tableEx", status="PARTIAL" if miss else "CONVERTED",
                            bindings={"Values": [{"column": c, "agg": None} for c in ok]})
                if miss:
                    base["notes"].append("Columns not in the loaded data, left out: " + ", ".join(miss) + ".")
            res.append(base)
            continue
        target = _target_for(r)
        if target is None:
            what = (r.get("mod") or {}).get("name") or r["spotfire_type"]
            base["notes"].append(f"'{what}' is not converted yet (no Power BI equivalent is mapped for it).")
            if r["axes"]:
                base["notes"].append("Axes found: " + "; ".join(f"{k} = {', '.join(v) or '-'}" for k, v in r["axes"].items()) + ".")
            res.append(base)
            continue
        bindings, miss, problems = _bind(r, target, tables[t])
        need = set(_TARGETS[target])
        # a chart needs every role except optional ones; a pivot table needs Values plus Rows or Columns
        ok_roles = ("Values" in bindings and ("Rows" in bindings or "Columns" in bindings)) if target == "pivotTable" \
            else need <= set(bindings)
        if ok_roles:
            base.update(target=target, bindings=bindings, status="PARTIAL" if miss else "CONVERTED")
            if miss:
                base["notes"].append("Columns not in the loaded data, left out: " + ", ".join(miss) + ".")
            if kind == "ModVisualization":
                base["notes"].append("Power BI draws its own orientation and default styling (a vertical Spotfire chart "
                                     "becomes a normal one). Values use the aggregation named in the Spotfire axis; "
                                     "Average when none is given for a line Mod, Sum otherwise.")
            ys = bindings.get("Y") or []
            if (target in ("lineChart", "clusteredColumnChart") and len(ys) > 1
                    and (os.getenv("ASSUREBI_DESKTOP_SPLIT_SERIES") or "1").strip().lower() not in ("0", "false", "no")):
                mags = []
                for it in ys:
                    col = pd.to_numeric(tables[t][it["column"]], errors="coerce").abs().dropna()
                    mags.append(float(col.mean()) if len(col) else 0.0)
                if min(mags) > 0 and max(mags) / min(mags) > 20:
                    base["split_series"] = True
                    base["notes"].append("The series differ more than 20x in size, so each is drawn as its own chart "
                                         "(on one axis the small one would be a flat line).")
            if "combination" in (kind + r.get("type_name", "")).lower():
                base["notes"].append("Spotfire combination chart is drawn as columns only.")
        else:
            base["notes"].append("Could not build it: " + "; ".join(problems + (["missing: " + ", ".join(miss)] if miss else [])) + ".")
            if r["axes"]:
                base["notes"].append("Axes found: " + "; ".join(f"{k} = {', '.join(v) or '-'}" for k, v in r["axes"].items()) + ".")
        res.append(base)
    return res


def conversion_report(visuals: list[dict]) -> str:
    """Plain-text list of what was and was not built, for the package (assurebi/visual_conversion.txt) and the log.
    It is NOT drawn on the dashboard: the dashboard shows only the visuals."""
    lines = ["Spotfire visuals -> Power BI report", ""]
    if not visuals:
        return "\n".join(lines + ["The DXP has no visuals."]) + "\n"
    for v in visuals:
        where = f"page '{v.get('page_title')}'" if v.get("page_title") else "not on the page layout"
        lines.append(f"[{v['status']}] {v.get('title')} ({v.get('spotfire_type')}) - {where}"
                     + (f" -> Power BI {v['target']}" if v.get("target") else ""))
        for n in v.get("notes") or []:
            lines.append(f"    - {n}")
    return "\n".join(lines) + "\n"
