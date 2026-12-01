"""Query plan + journey plan for Desktop mode. Pure functions (no DB, no network).

The plan is stored as JSON next to the package and is the single source of truth
for what the agent must run and what the comparison must expect.
"""
from __future__ import annotations

import dataclasses
import os
import re
from typing import Any, Iterable, Optional

import pandas as pd

from app.desktop import filters as FL
from app.powerbi.config import Settings
from app.powerbi.model_builder import MeasureDef
from app.powerbi.queries import measure_queries, slice_columns, table_query
from app.powerbi.source_data import SourceData
from app.powerbi.translator import (
    Unsupported, build_column_index, dax_col, dax_measure_ref, evaluate_source, translate,
)

MAX_JOURNEY_MEASURES = 8
JOURNEY_FILTERS = 4        # filters applied one after another in each journey (cumulative)
AUTO_MEASURE_COLUMNS = 2   # numeric columns turned into measures when a table has none


def model_name(application_id: str, run_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", f"AssureBI-{application_id}-{run_id[-8:]}")[:80]


def dax_str(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _auto_measures_enabled() -> bool:
    return (os.getenv("ASSUREBI_AUTO_MEASURES") or "1").strip().lower() not in ("0", "false", "no")


def build_plan(settings: Settings, items: Iterable[Any], src: SourceData,
               defined_journeys: Optional[list[dict]] = None) -> tuple[dict, list[MeasureDef]]:
    """items: objects with .id .name .type .expressionOrCode (table | calculation).

    Mirrors what Approach B's Build stage plans, minus any Power BI service call.
    """
    items = [i for i in items if i.type in ("table", "calculation")]
    if not src.tables:
        reasons = list(dict.fromkeys(src.missing.values()))      # one line per distinct reason, not one per table
        raise RuntimeError(f"No source row data could be read for any of the {len(src.missing)} table(s). "
                           + " ".join(reasons))
    table_items = {i.name.lower(): i for i in items if i.type == "table"}
    index = build_column_index(src.tables)
    measures: list[MeasureDef] = []
    plan_measures: list[dict] = []
    blocked: list[dict] = []
    queries: list[dict] = []
    used: set[str] = set()

    for tname in src.tables:
        it = table_items[tname.lower()]
        queries.append(table_query(it.id, it.name, tname).as_dict())
    for tname, reason in src.missing.items():
        it = table_items[tname.lower()]
        blocked.append({"itemId": it.id, "itemName": it.name, "kind": "table", "reason": reason})

    for it in (i for i in items if i.type == "calculation"):
        try:
            tr = translate(it.expressionOrCode or "", src.tables, index)
        except Unsupported as exc:
            blocked.append({"itemId": it.id, "itemName": it.name, "kind": "calculation",
                            "reason": str(exc), "expression": it.expressionOrCode})
            continue
        name, n = it.name.strip(), 2
        cols = {c.lower() for c in src.tables[tr.table].columns}
        while name.lower() in used or name.lower() in cols:
            name = f"{it.name.strip()} ({n})"
            n += 1
        used.add(name.lower())
        measures.append(MeasureDef(name, tr.table, tr.dax))
        plan_measures.append({"itemId": it.id, "itemName": it.name, "measure": name,
                              "table": tr.table, "dax": tr.dax, "expression": it.expressionOrCode,
                              "tier": tr.tier, "notes": list(tr.notes)})
        queries.extend(q.as_dict() for q in
                       measure_queries(settings, it.id, it.name, tr.table, name, src.tables[tr.table]))

    # Generic fallback: a table with no translatable Spotfire calculation still gets journeys,
    # using measures derived from its own numeric columns. Nothing is named or hard-coded.
    # Turn off with ASSUREBI_AUTO_MEASURES=0.
    if _auto_measures_enabled():
        covered = {m["table"] for m in plan_measures}
        for tname, df in src.tables.items():
            if tname in covered:
                continue
            numeric = [c for c in df.columns
                       if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
                       and df[c].notna().any()
                       and not re.search(r"(^|[^a-z])id($|[^a-z])", str(c).lower())]
            for c in numeric[:AUTO_MEASURE_COLUMNS]:
                for fn, label in (("Avg", "Average"), ("Sum", "Total")):
                    expr = f"{fn}([{c}])"
                    try:
                        tr = translate(expr, src.tables, index)
                    except Unsupported:
                        continue
                    name = f"{label} {c}"
                    if name.lower() in used or name in df.columns:
                        name = f"{name} (auto)"
                    used.add(name.lower())
                    measures.append(MeasureDef(name, tr.table, tr.dax))
                    item_id = "auto-" + re.sub(r"[^A-Za-z0-9]+", "-", f"{tname}-{fn}-{c}").strip("-")
                    plan_measures.append({
                        "itemId": item_id, "itemName": name, "measure": name, "table": tr.table,
                        "dax": tr.dax, "expression": expr, "tier": "auto",
                        "notes": ["Derived from a numeric column: the table had no translatable calculation."]})
                    queries.extend(q.as_dict() for q in measure_queries(
                        settings, item_id, name, tr.table, name, src.tables[tr.table]))

    plan = {
        "measures": plan_measures, "blocked": blocked, "queries": queries,
        "rowCounts": {t: int(len(d)) for t, d in src.tables.items()},
        "provenance": dict(src.provenance),
    }
    built_defined = None
    if defined_journeys:
        try:
            built_defined = build_defined_journeys(defined_journeys, src.tables, plan_measures)
        except (RuntimeError, ValueError) as exc:   # stale definitions must never block Build
            import logging
            logging.getLogger(__name__).warning("Saved journey definitions do not fit this source; "
                                                "using automatic journeys instead: %s", exc)
            plan["journeyDefinitionsIgnored"] = [d.get("name") for d in defined_journeys]
    if built_defined:
        plan["journeys"] = built_defined
        plan["journeySource"] = "defined"
    else:
        plan["journeys"] = build_journeys(settings, src.tables, plan_measures)
        plan["journeySource"] = "auto"
    return plan, measures


# ------------------------------------------------------------------ journeys
def _calc(measure: str, filters: list[dict]) -> str:
    ref = dax_measure_ref(measure)
    if not filters:
        return ref
    flt = ", ".join(FL.dax_arg(f) for f in filters)
    return f"CALCULATE({ref}, {flt})"


def step_dax(measures: list[dict], filters: list[dict]) -> str:
    cols = ", ".join(f'{dax_str(m["measure"])}, {_calc(m["measure"], filters)}' for m in measures)
    return f"EVALUATE ROW({cols})"


def build_journeys(settings: Settings, tables: dict[str, pd.DataFrame], plan_measures: list[dict]) -> list[dict]:
    """One journey per table that has translated measures:
    open report -> filter 1 -> add filter 2 -> add filter 3 -> add filter 4 -> clear filters.
    (up to JOURNEY_FILTERS filters, as many as the table has usable filter columns)

    Each step is a DAX query under that filter context. Filters are chosen from
    the data (most frequent value) so no step is empty by construction.
    """
    journeys: list[dict] = []
    by_table: dict[str, list[dict]] = {}
    for m in plan_measures:
        by_table.setdefault(m["table"], []).append(m)
    for tname, ms in by_table.items():
        df = tables[tname]
        ms = ms[:MAX_JOURNEY_MEASURES]
        jm = [{"metric_id": f"m{i:02d}", "itemId": m["itemId"], "measure": m["measure"],
               "expression": m["expression"]} for i, m in enumerate(ms)]
        sl = slice_columns(dataclasses.replace(settings, slices_per_table=JOURNEY_FILTERS), df)
        filters_per_step: list[tuple[str, list[dict]]] = [("Open the report (no filters)", [])]
        cur = df
        applied: list[dict] = []
        for col in sl[:JOURNEY_FILTERS]:
            vc = cur[col].value_counts()
            if vc.empty:
                break
            val = str(vc.index[0])
            applied = applied + [FL.make(tname, col, FL.EQ, value=val)]
            label = f"Filter {col} = {val}" if len(applied) == 1 else f"Also filter {col} = {val}"
            filters_per_step.append((label, list(applied)))
            cur = cur[cur[col].astype(str) == val]
        if applied:
            filters_per_step.append(("Clear all filters", []))
        steps = []
        for n, (label, flt) in enumerate(filters_per_step, start=1):
            steps.append({"step_number": n, "action_type": "filter" if flt else "navigate",
                          "requested_action": label, "filters": flt,
                          "measures": jm, "dax": step_dax(jm, flt)})
        journeys.append({"id": f"journey-{re.sub(r'[^A-Za-z0-9]+', '-', tname).strip('-')}",
                         "name": f"{tname}: filter and clear", "table": tname, "steps": steps})
    return journeys


def source_step_values(journey: dict, step: dict, tables: dict[str, pd.DataFrame], index) -> dict[str, Optional[str]]:
    """Spotfire-side expected value for each metric of a step (same expression on the filtered rows)."""
    df = tables[journey["table"]]
    for f in step["filters"]:
        df = df[FL.mask(df, f)]
    out: dict[str, Optional[str]] = {}
    for m in step["measures"]:
        v = evaluate_source(m["expression"], df, journey["table"], index) if len(df) else None
        out[m["metric_id"]] = None if v is None else str(v)
    return out


def _defined_filter(name: str, n: int, tname: str, df: pd.DataFrame, col: Any, f: dict) -> dict:
    """One definition filter -> plan filter, checked against the data so a step is never silently empty by typo."""
    series, numeric, op = df[col], FL.is_numeric(df[col]), f.get("op") or FL.EQ
    where = f"Journey '{name}', step {n}"
    if op == FL.BETWEEN:
        if not numeric:
            raise RuntimeError(f"{where}: a range needs a numeric column, and {tname}.{col} is not numeric.")
        try:
            return FL.make(tname, str(col), FL.BETWEEN, lo=f["min"], hi=f["max"])
        except ValueError as exc:
            raise RuntimeError(f"{where}: {exc}") from exc
    values = f["values"] if op == FL.IN else [f["value"]]
    for v in values:
        if numeric:
            ok = (pd.to_numeric(series, errors="coerce") == float(v)).any() if _is_number(v) else False
        else:
            ok = str(v) in set(series.astype(str))
        if not ok:
            raise RuntimeError(f"{where}: '{v}' is not a value of {tname}.{col}.")
    if op == FL.IN:
        return FL.make(tname, str(col), FL.IN, numeric=numeric, values=values)
    return FL.make(tname, str(col), FL.EQ, numeric=numeric, value=values[0])


def _is_new(applied_filter: dict, step_filters: list[dict]) -> bool:
    """True for the filters this step itself adds (not the ones carried over from earlier steps)."""
    return any(str(applied_filter["col"]).lower() == str(f["field"]).lower() for f in step_filters)


def _is_number(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def build_defined_journeys(defs: list[dict], tables: dict[str, pd.DataFrame], plan_measures: list[dict]) -> list[dict]:
    """Journeys written by the business (see journey_def.py) -> the plan format every later stage uses.

    Filters are cumulative: each step keeps the earlier filters unless it clears them first.
    Every problem is reported in plain words so the person can fix the definition.
    """
    by_table: dict[str, list[dict]] = {}
    for m in plan_measures:
        by_table.setdefault(m["table"], []).append(m)
    out: list[dict] = []
    for d in defs:
        name, tname = d["name"], d["table"]
        if tname not in by_table:
            raise RuntimeError(f"Journey '{name}': table '{tname}' has no calculations that can be read. "
                               f"Tables available: {', '.join(by_table) or 'none'}.")
        df = tables[tname]
        measures = by_table[tname]
        ids = {m["measure"].lower(): (i, m) for i, m in enumerate(measures)}
        applied: list[dict] = []
        steps = []
        for n, st in enumerate(d["steps"], start=1):
            if st["clear"]:
                applied = []
            for f in st["filters"]:
                col = next((c for c in df.columns if str(c).lower() == f["field"].lower()), None)
                if col is None:
                    raise RuntimeError(f"Journey '{name}', step {n}: column '{f['field']}' does not exist in {tname}.")
                applied = [a for a in applied if a["col"] != str(col)] + [_defined_filter(name, n, tname, df, col, f)]
            chosen = st["metrics"] or [m["measure"] for m in measures]
            jm = []
            for mname in chosen:
                hit = ids.get(mname.lower())
                if hit is None:
                    raise RuntimeError(f"Journey '{name}', step {n}: there is no calculation '{mname}' on {tname}.")
                i, m = hit
                jm.append({"metric_id": f"m{i:02d}", "itemId": m["itemId"], "measure": m["measure"],
                           "expression": m["expression"]})
            label = st["label"] or ("Clear all filters" if st["clear"] and not st["filters"] else
                                    ("Filter " + ", ".join(FL.describe(a) for a in applied if _is_new(a, st["filters"]))
                                     if st["filters"] else "Open the report (no filters)"))
            steps.append({"step_number": n, "action_type": "filter" if applied else "navigate",
                          "requested_action": label, "filters": [dict(a) for a in applied],
                          "measures": jm, "dax": step_dax(jm, applied),
                          "rows": int(len(FL.apply(df, applied)))})      # source rows left under these filters
        out.append({"id": d["journey_id"], "name": f"{name} ({d['role_case']})", "table": tname,
                    "role_case": d["role_case"], "persona": d.get("persona", ""), "steps": steps})
    return out