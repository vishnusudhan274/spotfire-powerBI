"""Journey definitions: the business actions a role performs, written by the business (form or JSON).

Stored per application (journey_def_store/<tenant>/<application>.json) and used by the next Build of
that application instead of the automatically proposed journeys.

Native form (what the Stage 6 form edits):
  {"journey_id": "...", "name": "...", "role_case": "analyst", "persona": "...", "table": "Sales",
   "steps": [{"label": "...", "clear": false,
              "filters": [{"field": "Region", "value": "APAC"},                        # equals (op may be omitted)
                          {"field": "Region", "op": "in", "values": ["APAC", "EMEA"]},   # one of several values
                          {"field": "Depth (km)", "op": "between", "min": "10", "max": "50"}],  # numeric range, both ends included
              "metrics": ["Net Revenue"]}]}                          # empty list = every measure of the table

Filters are cumulative: a later filter on the SAME column replaces the earlier one.
Import/export form follows the guide's technology-neutral journey (flat list of business operations):
  open_application, select_filter, navigate(clear_filters), assert_metric.
  select_filter: "values": ["APAC"] (one value = equals, several = in-list) or "range": {"min": 10, "max": 50}.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from app.comparator import to_decimal
from app.desktop import filters as FL
from app.powerbi.config import BACKEND_ROOT

SUPPORTED_OPS = ("open_application", "select_filter", "navigate", "assert_metric")
MAX_VALUES = 200


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _path(tenant_id: str, application_id: str) -> Path:
    base = Path(os.getenv("ASSUREBI_JOURNEY_DEF_STORE") or str(BACKEND_ROOT / "journey_def_store"))
    return base / _safe(tenant_id) / f"{_safe(application_id)}.json"


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower() or "journey"


# ------------------------------------------------------------------ validation
def _norm_filter(name: str, k: int, f: Any) -> dict:
    """One filter of a step: equals, in-list or numeric range."""
    where = f"Journey '{name}', step {k}"
    if not isinstance(f, dict):
        raise ValueError(f"{where}: a filter is not valid.")
    field = str(f.get("field") or "").strip()
    op = str(f.get("op") or FL.EQ).strip().lower()
    if not field:
        raise ValueError(f"{where}: every filter needs a column.")
    if op not in FL.OPS:
        raise ValueError(f"{where}: filter type '{op}' is not supported (use equals, in-list or between).")
    if op == FL.BETWEEN:
        lo, hi = str(f.get("min") if f.get("min") is not None else "").strip(), str(f.get("max") if f.get("max") is not None else "").strip()
        a, b = to_decimal(lo), to_decimal(hi)
        if a is None or b is None:
            raise ValueError(f"{where}: the range for {field} needs two plain numbers (from and to).")
        if a > b:
            raise ValueError(f"{where}: the range for {field} starts above where it ends ({lo} > {hi}).")
        return {"field": field, "op": FL.BETWEEN, "min": lo, "max": hi}
    if op == FL.IN:
        raw = f.get("values")
        if isinstance(raw, str):
            raw = [v for v in raw.split(",")]
        vals = list(dict.fromkeys(str(v).strip() for v in (raw or []) if str(v).strip() != ""))
        if not vals:
            raise ValueError(f"{where}: choose at least one value for {field}.")
        if len(vals) > MAX_VALUES:
            raise ValueError(f"{where}: too many values for {field} (maximum {MAX_VALUES}).")
        return {"field": field, "op": FL.IN, "values": vals}
    value = str(f.get("value") if f.get("value") is not None else "").strip()
    if value == "":
        raise ValueError(f"{where}: every filter needs a column and a value.")
    return {"field": field, "op": FL.EQ, "value": value}


def normalise(journeys: Any) -> list[dict]:
    if not isinstance(journeys, list) or not journeys:
        raise ValueError("Add at least one journey.")
    out: list[dict] = []
    seen: set[str] = set()
    for i, j in enumerate(journeys, 1):
        if not isinstance(j, dict):
            raise ValueError(f"Journey {i} is not valid.")
        name = str(j.get("name") or "").strip()
        if not name:
            raise ValueError(f"Journey {i} needs a name.")
        table = str(j.get("table") or "").strip()
        if not table:
            raise ValueError(f"Journey '{name}' needs a table.")
        steps_in = j.get("steps")
        if not isinstance(steps_in, list) or not steps_in:
            raise ValueError(f"Journey '{name}' needs at least one step.")
        jid = _slug(str(j.get("journey_id") or name))
        base, n = jid, 2
        while jid in seen:
            jid, n = f"{base}-{n}", n + 1
        seen.add(jid)
        steps = []
        for k, s in enumerate(steps_in, 1):
            if not isinstance(s, dict):
                raise ValueError(f"Journey '{name}', step {k} is not valid.")
            flt = [_norm_filter(name, k, f) for f in s.get("filters") or []]
            metrics = [str(m).strip() for m in (s.get("metrics") or []) if str(m).strip()]
            exp_in = s.get("expected") or {}
            if not isinstance(exp_in, dict):
                raise ValueError(f"Journey '{name}', step {k}: expected values are not valid.")
            expected: dict[str, str] = {}
            for mk, mv in exp_in.items():
                mk, mv = str(mk).strip(), ("" if mv is None else str(mv).strip())
                if not mk or mv == "":
                    continue
                if mk.lower() not in [m.lower() for m in metrics]:
                    raise ValueError(f"Journey '{name}', step {k}: tick '{mk}' under Read before giving it an expected value.")
                if to_decimal(mv) is None:
                    raise ValueError(f"Journey '{name}', step {k}: expected value '{mv}' for {mk} is not a plain number "
                                     "(no commas, currency symbols or units).")
                expected[mk] = mv
            tol = str(s.get("tolerance_pct") if s.get("tolerance_pct") is not None else "").strip()
            if tol and (to_decimal(tol) is None or to_decimal(tol) < 0):
                raise ValueError(f"Journey '{name}', step {k}: allowed variance must be a number of 0 or more.")
            steps.append({"label": str(s.get("label") or "").strip(), "clear": bool(s.get("clear")),
                          "filters": flt, "metrics": metrics, "expected": expected, "tolerance_pct": tol})
        out.append({"journey_id": jid, "name": name, "role_case": str(j.get("role_case") or "approved_viewer").strip(),
                    "persona": str(j.get("persona") or "").strip(), "table": table, "steps": steps})
    return out


# ------------------------------------------------------------------ store
def load(tenant_id: str, application_id: str) -> list[dict]:
    p = _path(tenant_id, application_id)
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8")).get("journeys", [])


def save(tenant_id: str, application_id: str, journeys: Any, saved_by: str) -> list[dict]:
    clean = normalise(journeys)
    p = _path(tenant_id, application_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"saved_by": saved_by, "saved_at": datetime.now(timezone.utc).isoformat(),
                             "journeys": clean}, indent=2), encoding="utf-8")
    return clean


def clear(tenant_id: str, application_id: str) -> bool:
    p = _path(tenant_id, application_id)
    if p.exists():
        p.unlink()
        return True
    return False


# ------------------------------------------------------------------ catalog for the form
def _num(v: Any) -> str:
    """Short plain number text for a range hint (no exponent, at most 6 significant digits)."""
    return format(float(f"{float(v):.6g}"), "f").rstrip("0").rstrip(".") or "0"


def catalog(tables: dict[str, pd.DataFrame], plan_measures: list[dict]) -> dict:
    """Per table: filterable columns with their values, and the measures that can be read."""
    out: dict[str, dict] = {}
    for m in plan_measures:
        t = m["table"]
        if t not in out:
            df = tables[t]
            cols: dict[str, list[str]] = {}
            numeric: dict[str, dict[str, str]] = {}
            for c in df.columns:
                s = df[c]
                if (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)) \
                        and s.isna().sum() == 0 and 1 <= s.nunique() <= MAX_VALUES:
                    cols[str(c)] = sorted(str(v) for v in s.unique())
                elif FL.is_numeric(s) and s.notna().any():
                    numeric[str(c)] = {"min": _num(s.min()), "max": _num(s.max()), "q1": _num(s.quantile(0.25)),
                                       "median": _num(s.median()), "q3": _num(s.quantile(0.75)),
                                       "distinct": int(s.nunique())}      # offered as range filters, with presets
            out[t] = {"columns": cols, "numeric": numeric, "measures": []}
        out[t]["measures"].append(m["measure"])
    return out


def from_plan_journeys(plan_journeys: list[dict]) -> list[dict]:
    """Automatic journeys -> native form, so the form can start from the proposed candidates."""
    res = []
    for j in plan_journeys:
        steps = []
        prev: list[dict] = []
        for s in j["steps"]:
            cur = [FL.to_definition(f) for f in s["filters"]]
            steps.append({"label": s["requested_action"], "clear": s["step_number"] > 1 and not s["filters"],
                          "filters": [f for f in cur if f not in prev],
                          "metrics": [], "expected": {}, "tolerance_pct": ""})
            prev = cur
        res.append({"journey_id": j["id"], "name": j["name"], "role_case": j.get("role_case") or "approved_viewer",
                    "persona": j.get("persona") or "", "table": j["table"], "steps": steps})
    return res


JOURNEY_FILTERS = 4      # filters stacked one after another in a proposed journey


def from_dxp_filters(dxp: dict, tables: dict[str, pd.DataFrame], plan_measures: list[dict]) -> tuple[list[dict], list[str]]:
    """Journeys proposed from the filters the Spotfire analysis really defines (Filter panel).

    One journey per table: open the report, apply each Spotfire filter in turn (stacking), clear.
    A range filter that is narrowed in the DXP uses that saved range; one left at its full range
    uses the middle half of the data (25th to 75th percentile). A list filter uses the most frequent
    value. These are TEST values chosen from the data, and the notes say so. Returns (journeys, notes).
    """
    notes: list[str] = []
    by_table: dict[str, list[dict]] = {}
    for m in plan_measures:
        by_table.setdefault(m["table"], []).append(m)
    lower = {t.lower(): t for t in by_table}
    per_table: dict[str, list[dict]] = {}
    for f in dxp.get("filters", []):
        t = lower.get(str(f.get("table") or "").lower())
        if t is None:                                 # the filter names no table we can match: use the column name
            hits = [x for x, df in tables.items() if x in by_table and any(str(c).lower() == str(f["column"]).lower() for c in df.columns)]
            t = hits[0] if len(hits) == 1 else None
        if t is None:
            notes.append(f"Spotfire filter on '{f.get('column')}' was skipped: no table with calculations has that column.")
            continue
        per_table.setdefault(t, []).append(f)
    journeys: list[dict] = []
    for t, flts in per_table.items():
        df = tables[t]
        steps = [{"label": "Open the report (no filters)", "clear": False, "filters": [], "metrics": [],
                  "expected": {}, "tolerance_pct": ""}]
        used = 0
        for f in flts:
            if used >= JOURNEY_FILTERS:
                break
            col = next((c for c in df.columns if str(c).lower() == str(f["column"]).lower()), None)
            if col is None:
                notes.append(f"Spotfire filter '{f['column']}' was skipped: the column is not in {t}.")
                continue
            ser = df[col]
            if FL.is_numeric(ser) and ser.notna().any():
                lo, hi = f.get("low"), f.get("high")
                if f.get("state") == "set" and to_decimal(lo) is not None and to_decimal(hi) is not None:
                    why = "range saved in the Spotfire analysis"
                else:
                    q1, q3 = float(ser.quantile(0.25)), float(ser.quantile(0.75))
                    if q1 == q3:
                        q1, q3 = float(ser.min()), float(ser.max())
                    lo, hi, why = f"{q1:.6g}", f"{q3:.6g}", "middle half of the data (the Spotfire filter is not narrowed)"
                flt = {"field": str(col), "op": FL.BETWEEN, "min": str(lo), "max": str(hi)}
                label = f"Filter {col} between {lo} and {hi}"
            elif ser.notna().any() and 1 <= ser.nunique() <= MAX_VALUES:
                val = str(ser.value_counts().index[0])
                why = "most frequent value"
                flt = {"field": str(col), "op": FL.EQ, "value": val}
                label = f"Filter {col} = {val}"
            else:
                notes.append(f"Spotfire filter '{f['column']}' was skipped: too many distinct values to pick a test value.")
                continue
            notes.append(f"{t}: {col} -> {why}.")
            steps.append({"label": label if used == 0 else "Also " + label[0].lower() + label[1:], "clear": False,
                          "filters": [flt], "metrics": [], "expected": {}, "tolerance_pct": ""})
            used += 1
        if used == 0:
            continue
        steps.append({"label": "Clear all filters", "clear": True, "filters": [], "metrics": [],
                      "expected": {}, "tolerance_pct": ""})
        journeys.append({"journey_id": "dxp-" + _slug(t), "name": f"{t}: Spotfire filters", "role_case": "analyst",
                         "persona": "", "table": t, "steps": steps})
    return journeys, notes


# ------------------------------------------------------------------ JSON import / export (guide format)
def to_ops(journey: dict, application_id: str) -> dict:
    ops: list[dict] = []
    for n, s in enumerate(journey["steps"]):
        if s["clear"]:
            ops.append({"op": "navigate", "target": "clear_filters"})
        elif n == 0 and not s["filters"]:
            ops.append({"op": "open_application"})
        for f in s["filters"]:
            kind = f.get("op") or FL.EQ
            if kind == FL.BETWEEN:
                ops.append({"op": "select_filter", "field_id": f["field"], "range": {"min": f["min"], "max": f["max"]}})
            elif kind == FL.IN:
                ops.append({"op": "select_filter", "field_id": f["field"], "values": list(f["values"])})
            else:
                ops.append({"op": "select_filter", "field_id": f["field"], "values": [f["value"]]})
        for m in (s["metrics"] or ["*"]):
            op: dict = {"op": "assert_metric", "id": m}
            if (s.get("expected") or {}).get(m) not in (None, ""):
                op["expected_value"] = s["expected"][m]
            if s.get("tolerance_pct") not in (None, ""):
                op["tolerance_pct"] = s["tolerance_pct"]
            ops.append(op)
    return {"journey_id": journey["journey_id"], "application_id": application_id, "name": journey["name"],
            "persona": journey.get("persona", ""), "role_case": journey["role_case"],
            "table": journey["table"], "steps": ops}


def export_json(journeys: list[dict], application_id: str) -> dict:
    return {"format": "assurebi.journeys/1", "journeys": [to_ops(j, application_id) for j in journeys]}


def from_ops(doc: Any) -> list[dict]:
    items = doc.get("journeys") if isinstance(doc, dict) and "journeys" in doc else doc
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        raise ValueError("The file has no journeys.")
    res = []
    for i, j in enumerate(items, 1):
        if not isinstance(j, dict) or not isinstance(j.get("steps"), list):
            raise ValueError(f"Journey {i} has no 'steps' list.")
        name = str(j.get("name") or j.get("journey_id") or f"Journey {i}")
        steps: list[dict] = []
        cur: Optional[dict] = None
        seen_assert = False

        def new_step() -> dict:
            return {"label": "", "clear": False, "filters": [], "metrics": [], "expected": {}, "tolerance_pct": ""}

        for k, op in enumerate(j["steps"], 1):
            kind = str((op or {}).get("op") or "").strip()
            if kind not in SUPPORTED_OPS:
                raise ValueError(
                    f"Journey '{name}', operation {k}: '{kind}' is not supported in Power BI Desktop mode yet. "
                    f"Supported: {', '.join(SUPPORTED_OPS)}.")
            if cur is None or (seen_assert and kind != "assert_metric"):
                if cur is not None:
                    steps.append(cur)
                cur, seen_assert = new_step(), False
            if kind == "assert_metric":
                mid = str(op.get("id") or op.get("metric") or "").strip()
                if mid and mid != "*":
                    cur["metrics"].append(mid)
                    ev = op.get("expected_value", op.get("expected"))
                    if ev not in (None, ""):
                        cur["expected"][mid] = str(ev)
                if op.get("tolerance_pct") not in (None, ""):
                    cur["tolerance_pct"] = str(op["tolerance_pct"])
                seen_assert = True
            elif kind == "select_filter":
                field = str(op.get("field_id") or op.get("field") or "").strip()
                rng = op.get("range")
                vals = op.get("values")
                vals = [vals] if isinstance(vals, str) else (vals or ([op["value"]] if "value" in op else []))
                if isinstance(rng, dict):
                    cur["filters"].append({"field": field, "op": FL.BETWEEN, "min": str(rng.get("min", "")),
                                           "max": str(rng.get("max", ""))})
                elif len(vals) == 1:
                    cur["filters"].append({"field": field, "op": FL.EQ, "value": str(vals[0])})
                elif len(vals) > 1:
                    cur["filters"].append({"field": field, "op": FL.IN, "values": [str(v) for v in vals]})
                else:
                    raise ValueError(f"Journey '{name}', operation {k}: the filter on '{field}' has no value or range.")
            elif kind == "navigate":
                if str(op.get("target") or "") != "clear_filters":
                    raise ValueError(f"Journey '{name}', operation {k}: only navigate/clear_filters is supported.")
                cur["clear"] = True
        if cur is not None:
            steps.append(cur)
        res.append({"journey_id": j.get("journey_id") or name, "name": name,
                    "role_case": j.get("role_case") or "approved_viewer", "persona": j.get("persona") or "",
                    "table": str(j.get("table") or ""), "steps": steps})
    return res

def usable_for_source(defs, tables) -> tuple[list[dict], list[dict]]:
    """Saved journey definitions are stored per application, but an application can be re-uploaded with a different
    workbook (another file, or the other platform). A definition whose table is not in the current source belongs to
    the old file: keep the ones that fit, return the rest as `dropped` so the caller can say so instead of failing
    the whole Build. Definitions that fit the source but contain a wrong column / value still fail loudly."""
    if not defs:
        return [], []
    have = {str(t) for t in tables}
    kept = [d for d in defs if d.get("table") in have]
    return kept, [d for d in defs if d.get("table") not in have]
