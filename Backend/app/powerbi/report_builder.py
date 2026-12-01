"""PBIR report parts (cards bound to the generated measures) and the Playwright
journey config / expected files built from the real comparison values.

Best effort: Fabric's report-import is strict about PBIR content. If it rejects
the parts, Build records the error and Replay stays BLOCKED until you set
POWERBI_REPORT_ID to a report built in the Power BI UI over the generated model.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from app.powerbi.config import Settings

SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition"
TITLE = "AssureBI Validation Report"
MAX_CARDS = 12
VALUE_REGEX = r"(-?[0-9][0-9,]*(?:\.[0-9]+)?)\s*$"


def _j(o: Any) -> str:
    return json.dumps(o, indent=2)


def _col_ref(table: str, col: str) -> dict:
    return {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": col}}


def _lit(text: str) -> dict:
    """A string literal in the report's expression language ('...' with ' doubled)."""
    return {"expr": {"Literal": {"Value": "'" + str(text).replace("'", "''") + "'"}}}


def _num(v: str) -> dict:
    return {"expr": {"Literal": {"Value": v}}}


def _container(name: str, pos: dict, visual: dict, title: str = "") -> str:
    if title:
        visual["visualContainerObjects"] = {"title": [{"properties": {
            "show": _num("true"), "text": _lit(title), "fontSize": _num("12D"), "bold": _num("true")}}]}
    return _j({"$schema": f"{SCHEMA}/visualContainer/1.0.0/schema.json", "name": name,
               "position": pos, "visual": visual})


# ------------------------------------------------------------------ page geometry
PAGE_W, PAGE_H = 1280, 720
MARGIN, GAP = 10, 6
STRIP_H = 84                     # height of the KPI-card strip when ASSUREBI_DESKTOP_KPI_CARDS=strip


def _rect(b: dict, area: tuple[int, int, int, int], z: int) -> dict:
    """Spotfire's 0..1 panel rectangle -> Power BI pixels inside `area` (x, y, width, height), leaving a small gap."""
    ax, ay, aw, ah = area
    x, y = ax + b["x"] * aw, ay + b["y"] * ah
    w, h = b["w"] * aw, b["h"] * ah
    return {"x": int(round(x + GAP / 2)), "y": int(round(y + GAP / 2)), "z": z,
            "width": max(60, int(round(w - GAP))), "height": max(60, int(round(h - GAP)))}


def _grid_rects(n: int, area: tuple[int, int, int, int]) -> list[dict]:
    """Fallback when Spotfire gave no positions: a simple 1- or 2-column grid."""
    cols = 1 if n == 1 else 2
    rows = (n + cols - 1) // cols
    return [{"x": (i % cols) / cols, "y": (i // cols) / rows, "w": 1 / cols, "h": 1 / rows} for i in range(n)]


def _projection(table: str, role: str, it: dict) -> dict:
    if it.get("measure"):         # a model measure (a translated calculated field), possibly of another table
        t, m = it.get("table") or table, it["measure"]
        return {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": t}}, "Property": m}},
                "queryRef": f"{t}.{m}", "nativeQueryRef": m}
    col = it["column"]
    if it.get("agg") is None:
        p = {"field": _col_ref(table, col), "queryRef": f"{table}.{col}", "nativeQueryRef": col}
        if role in ("Category", "Group", "Rows", "Columns"):
            p["active"] = True
        return p
    fn = {0: "Sum", 1: "Average", 2: "Count", 3: "Min", 4: "Max", 5: "Distinct count"}.get(it["agg"], "Sum")
    return {"field": {"Aggregation": {"Expression": _col_ref(table, col), "Function": it["agg"]}},
            "queryRef": f"{fn}({table}.{col})", "nativeQueryRef": f"{fn} of {col}"}


def _table_style() -> dict:
    """Readable table: bigger text, bold header (Power BI's default is small and pale)."""
    return {"columnHeaders": [{"properties": {"fontSize": _num("12D"), "bold": _num("true")}}],
            "values": [{"properties": {"fontSize": _num("12D")}}]}


def _visual_file(v: dict, name: str, pos: dict, bindings: dict, title: str) -> str:
    kind, t = v["target"], v.get("table")
    state = {role: {"projections": [_projection(t, role, it) for it in items]} for role, items in bindings.items()}
    vis: dict[str, Any] = {"visualType": kind, "query": {"queryState": state}, "drillFilterOtherVisuals": True}
    if kind == "tableEx":
        vis["objects"] = _table_style()
    flt = _filter_config(t, v.get("filters") or [])
    out = json.loads(_container(name, pos, vis, title))
    if flt:
        out["filterConfig"] = flt
    return _j(out)


def _filter_config(table: str, filters: list[dict]) -> Optional[dict]:
    """Visual-level filters (Tableau worksheet filters): categorical member lists and numeric ranges."""
    items = []
    for i, f in enumerate(f for f in filters if f.get("kind") in ("in", "range")):
        col = f["column"]
        field = {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": col}}
        src = {"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": col}}
        frm = [{"Name": "t", "Entity": table, "Type": 0}]
        if f["kind"] == "in":
            cond = {"In": {"Expressions": [src], "Values": [[{"Literal": {"Value": _lit_text(v)}}] for v in f["values"]]}}
            items.append({"name": f"flt{i:02d}", "field": field, "type": "Categorical",
                          "filter": {"Version": 2, "From": frm, "Where": [{"Condition": cond}]}})
        else:
            conds = []
            if f.get("min") is not None:
                conds.append({"Condition": {"Comparison": {"ComparisonKind": 2, "Left": src,
                                                           "Right": {"Literal": {"Value": _lit_num(f["min"])}}}}})
            if f.get("max") is not None:
                conds.append({"Condition": {"Comparison": {"ComparisonKind": 4, "Left": src,
                                                           "Right": {"Literal": {"Value": _lit_num(f["max"])}}}}})
            items.append({"name": f"flt{i:02d}", "field": field, "type": "Advanced",
                          "filter": {"Version": 2, "From": frm, "Where": conds}})
    return {"filters": items} if items else None


def _lit_text(v: str) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _lit_num(v: str) -> str:
    try:
        return f"{float(v)}D" if "." in str(v) or "e" in str(v).lower() else f"{int(v)}L"
    except ValueError:
        return "0L"


def _text_file(v: dict, name: str, pos: dict) -> str:
    paras = []
    if v.get("title") and v["title"] != v.get("spotfire_type"):
        paras.append({"textRuns": [{"value": v["title"], "textStyle": {"fontWeight": "bold", "fontSize": "16px"}}]})
    for line in (v.get("text") or "").split("\n"):
        paras.append({"textRuns": [{"value": line, "textStyle": {"fontSize": "13px"}}]})
    vis = {"visualType": "textbox", "objects": {"general": [{"properties": {"paragraphs": paras}}]}}
    return _container(name, pos, vis)


def _split_series(v: dict, pos: dict) -> list[tuple[str, dict, dict, str]]:
    """One chart per measure side by side, for line / column charts whose series differ hugely in scale
    (on one axis the small one would be a flat line). -> [(name, pos, bindings, title)]"""
    ys = v["bindings"]["Y"]
    each = (pos["width"] - GAP * (len(ys) - 1)) // len(ys)
    out = []
    for i, y in enumerate(ys):
        p = dict(pos, x=pos["x"] + i * (each + GAP), width=each, z=pos["z"] + i)
        out.append((f"{v['id']}_{i}", p, {**v["bindings"], "Y": [y]}, y.get("column") or y.get("measure")))
    return out


def _card_file(name: str, pos: dict, m: dict) -> str:
    return _j({
        "$schema": f"{SCHEMA}/visualContainer/1.0.0/schema.json", "name": name, "position": pos,
        "visual": {"visualType": "card",
                   "query": {"queryState": {"Values": {"projections": [{
                       "field": {"Measure": {"Expression": {"SourceRef": {"Entity": m["table"]}},
                                             "Property": m["measure"]}},
                       "queryRef": f'{m["table"]}.{m["measure"]}', "nativeQueryRef": m["measure"]}]}}},
                   "objects": {"labels": [{"properties": {
                       "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                       "labelPrecision": {"expr": {"Literal": {"Value": "4L"}}}}}]}}})


def spotfire_page_files(page: str, display: str, vs: list[dict], area: tuple[int, int, int, int]) -> dict[str, str]:
    """One Power BI page for one Spotfire page: only the visuals, each where Spotfire had it.
    Nothing but the visuals is drawn (no notes): what could not be converted is listed in
    assurebi/visual_conversion.txt of the package."""
    base = f"definition/pages/{page}"
    files = {f"{base}/page.json": _j({"$schema": f"{SCHEMA}/page/1.0.0/schema.json", "name": page,
                                      "displayName": display, "displayOption": "FitToPage",
                                      "height": PAGE_H, "width": PAGE_W})}
    placed = [v for v in vs if v.get("bounds")]
    loose = [v for v in vs if not v.get("bounds")]
    rects = [_rect(v["bounds"], area, i + 1) for i, v in enumerate(placed)]
    rects += [_rect(b, area, len(placed) + i + 1) for i, b in enumerate(_grid_rects(len(loose), area))]
    z = 0
    for v, pos in zip(placed + loose, rects):
        if v["target"] == "textbox":
            z += 1
            files[f"{base}/visuals/{v['id']}/visual.json"] = _text_file(v, v["id"], dict(pos, z=z))
        elif v.get("split_series") and len(v["bindings"].get("Y", [])) > 1:
            for name, p, b, title in _split_series(v, pos):
                z += 1
                files[f"{base}/visuals/{name}/visual.json"] = _visual_file(v, name, dict(p, z=z), b, title)
        else:
            z += 1
            files[f"{base}/visuals/{v['id']}/visual.json"] = _visual_file(v, v["id"], dict(pos, z=z), v["bindings"],
                                                                          v.get("title") or "")
    return files


def _cards(base: str, measures: list[dict], x0: int, y0: int, width: int, per_row: int, height: int,
           limit: int) -> dict[str, str]:
    files = {}
    each = (width - GAP * (per_row - 1)) // per_row
    for i, m in enumerate(measures[:limit]):
        pos = {"x": x0 + (i % per_row) * (each + GAP), "y": y0 + (i // per_row) * (height + GAP),
               "z": i + 1, "width": each, "height": height}
        files[f"{base}/visuals/card{i:02d}/visual.json"] = _card_file(f"card{i:02d}", pos, m)
    return files


def build_report_files(model_id: str, measures: list[dict], visuals: list[dict] | None = None,
                       cards: str = "page") -> dict[str, str]:
    """The report. With Spotfire visuals: one page per Spotfire page (laid out as in Spotfire), then the
    validation cards on their own last page (cards="page"), in a strip on top of the first page
    (cards="strip") or not at all (cards="none"). Without them: the validation page only, as before.
    The comparison itself never reads the report (it runs DAX on the model), so none of this affects it."""
    todo = [v for v in (visuals or []) if v.get("status") in ("CONVERTED", "PARTIAL") and v.get("target")]
    cards = cards if cards in ("page", "strip", "none") else "page"
    if not todo:
        cards = "page"
    files = {
        "definition.pbir": _j({
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
            "version": "4.0",
            "datasetReference": {"byConnection": {"connectionString": f"semanticmodelid={model_id}"}},
        }),
        "definition/version.json": _j({"$schema": f"{SCHEMA}/versionMetadata/1.0.0/schema.json",
                                       "version": "2.0.0"}),
        "definition/report.json": _j({"$schema": f"{SCHEMA}/report/1.0.0/schema.json",
                                      "themeCollection": {}, "layoutOptimization": "None"}),
    }
    order: list[str] = []
    # ---- Spotfire pages
    groups: dict[Any, list[dict]] = {}
    for v in todo:
        groups.setdefault(v.get("page"), []).append(v)
    keys = sorted((k for k in groups if k is not None)) + ([None] if None in groups else [])
    strip = cards == "strip" and bool(measures) and bool(keys)
    for n, k in enumerate(keys):
        page = f"spotfire{n + 1:02d}"
        title = next((x.get("page_title") for x in groups[k] if x.get("page_title")), None) or (
            f"Page {n + 1}" if k is not None else "Spotfire visuals")
        top = MARGIN + (STRIP_H + GAP if (strip and n == 0) else 0)
        area = (MARGIN, top, PAGE_W - 2 * MARGIN, PAGE_H - top - MARGIN)
        files.update(spotfire_page_files(page, title, groups[k], area))
        if strip and n == 0:
            files.update(_cards(f"definition/pages/{page}", measures, MARGIN, MARGIN, PAGE_W - 2 * MARGIN,
                                min(6, len(measures)), STRIP_H, 6))
        order.append(page)
    # ---- validation page
    if cards == "page" or not order:
        page = "assurebi01"
        files[f"definition/pages/{page}/page.json"] = _j({
            "$schema": f"{SCHEMA}/page/1.0.0/schema.json", "name": page,
            "displayName": "Validation", "displayOption": "FitToPage", "height": PAGE_H, "width": PAGE_W})
        files[f"definition/pages/{page}/visuals/title01/visual.json"] = _j({
            "$schema": f"{SCHEMA}/visualContainer/1.0.0/schema.json", "name": "title01",
            "position": {"x": 20, "y": 10, "z": 0, "width": 1240, "height": 50},
            "visual": {"visualType": "textbox", "objects": {"general": [{"properties": {
                "paragraphs": [{"textRuns": [{"value": TITLE}]}]}}]}}})
        files.update(_cards(f"definition/pages/{page}", measures, 20, 80, 1240, 3, 120, MAX_CARDS))
        order.append(page)
    files["definition/pages/pages.json"] = _j({"$schema": f"{SCHEMA}/pagesMetadata/1.0.0/schema.json",
                                               "pageOrder": order, "activePageName": order[0]})
    return files


def report_url(s: Settings, report_id: str) -> str:
    return f"https://app.powerbi.com/groups/{s.workspace_id}/reports/{report_id}/ReportSection"


def build_journey_files(s: Settings, run_id: str, report_id: str, measures: list[dict],
                        source_totals: dict[str, Optional[str]], oracle: dict, oracle_meta: dict,
                        persona: str = "Migration Assurance Engine") -> tuple[dict, dict]:
    journey = {"id": f"journey-{run_id}", "name": "Generated report validation", "persona": persona}
    cfg_metrics, exp_metrics = [], []
    for i, m in enumerate(measures[:MAX_CARDS]):
        mid = f"m{i:02d}"
        cfg_metrics.append({"metric_id": mid, "value_regex": VALUE_REGEX,
                            "read": {"by": "css", "value": f'visual-container:has-text("{m["measure"]}")'}})
        exp = {"metric_id": mid, "metric_name": m["measure"], "category": "Calculation",
               "kind": "MEASURE", "unit": "", "filter_state": "All",
               "spotfire_value": source_totals.get(m["itemId"])}
        rows = oracle.get(f'total:{m["itemId"]}')
        if rows and oracle_meta.get("approval_ref"):
            val = next((v for k, v in rows[0].items() if k.startswith("[")), None)
            if val is not None:
                exp["oracle_value"] = str(val)
                exp["approval_ref"] = oracle_meta["approval_ref"]
                exp["oracle_version"] = oracle_meta.get("version", 1)
        if s.abs_tol is not None:
            exp["absolute_tolerance"] = s.abs_tol
        if s.rel_tol_pct is not None:
            exp["tolerance_pct"] = s.rel_tol_pct
        exp_metrics.append(exp)
    state = {"by": "css", "value": f'visual-container:has-text("{TITLE}")'}
    action = "Open the generated validation report"
    config = {"report_url": report_url(s, report_id), "settle_ms": 5000, "journey": journey,
              "steps": [{"step_number": 1, "action_type": "navigate", "requested_action": action,
                         "state_read": state, "metrics": cfg_metrics}]}
    expected = {"run_id": run_id, "journey_id": journey["id"], "name": journey["name"],
                "persona": persona,
                "steps": [{"step_number": 1, "action_type": "navigate", "requested_action": action,
                           "role": "approved_viewer", "expected_state": TITLE,
                           "metrics": exp_metrics}]}
    return config, expected
