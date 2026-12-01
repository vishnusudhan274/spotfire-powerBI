"""Turn the agent's powerbi_results.json into comparison records and a journey result.

Pure functions (pandas + the existing comparator); no DB, no network. The DB and
HTTP wiring lives in app/desktop/stages.py and app/routers/desktop.py.

Three-way comparison exactly as in Approach B:
    Spotfire value  = the same expression evaluated on the source rows
    Power BI value  = what Desktop's engine returned for the generated DAX
    Oracle value    = approved business value (optional; without it nothing can PASS)
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Optional

import pandas as pd

from app.comparator import to_decimal
from app.desktop import filters as FL
from app.desktop import run_oracle as RO
from app.desktop import verdict as V
from app.desktop.journey_oracle import entry_key
from app.desktop.plan import source_step_values
from app.journey_executor import compare_journey_steps, summarize_journey
from app.powerbi.compare_runs import compare_query
from app.powerbi.translator import Unsupported, evaluate_source

SCHEMA = "assurebi.desktop.results/1"


class ResultsError(ValueError):
    pass


# ------------------------------------------------------------------ validate
def validate_payload(payload: Any, run_id: str) -> None:
    if not isinstance(payload, dict):
        raise ResultsError("Results must be a JSON object.")
    if payload.get("schema") != SCHEMA:
        raise ResultsError(f"Unsupported results schema {payload.get('schema')!r}; expected {SCHEMA!r}.")
    if payload.get("run_id") != run_id:
        raise ResultsError(f"Results are for run {payload.get('run_id')!r}, not {run_id!r}.")
    if not isinstance(payload.get("queries"), list):
        raise ResultsError("Results have no 'queries' list.")
    for q in payload["queries"]:
        if not isinstance(q, dict) or "name" not in q or "status" not in q:
            raise ResultsError("Each query result needs 'name' and 'status'.")
    if not isinstance(payload.get("journeys", []), list):
        raise ResultsError("'journeys' must be a list.")


# ------------------------------------------------------------------ helpers
def _norm_rows(rows: list[dict]) -> list[dict]:
    return [{k.replace("'", ""): v for k, v in r.items()} for r in rows]


def _source_rows(q: dict, plan_by_item: dict, tables, index) -> list[dict]:
    df = tables[q["table"]]
    if q["kind"] == "table_rows":
        return [{"[Rows]": str(len(df))}]
    expr = plan_by_item[q["item_id"]]["expression"]
    key = f"[{q['measure']}]"
    if q["kind"] == "measure_total":
        v = evaluate_source(expr, df, q["table"], index)
        return [{key: None if v is None else str(v)}]
    out = []
    for gval, g in df.groupby(q["slice_col"], sort=True, dropna=False):
        v = evaluate_source(expr, g, q["table"], index)
        if v is not None:
            out.append({f"{q['table']}[{q['slice_col']}]": group_label(gval), key: str(v)})
    return out


BLANK_LABEL = "(blank)"


def group_label(value: Any) -> str:
    """Label of a slice group. Power BI returns a BLANK group for empty cells; pandas has NaN or ''.
    Both sides use the same label so an empty group is compared instead of failing as a missing row."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return BLANK_LABEL
    text = str(value)
    return text if text.strip() else BLANK_LABEL


def _blank_keys(rows: list[dict], key_col: str) -> list[dict]:
    return [{**r, key_col: group_label(r.get(key_col))} if key_col in r else r for r in rows]


def integrity_record(q: dict, s_rows: list[dict], t_rows: list[dict], context: str) -> dict:
    """Row count check. Needs no business oracle: the number of loaded rows must be identical
    (exact, no tolerance). This is a data-completeness check, not a KPI correctness check."""
    s = to_decimal(s_rows[0].get("[Rows]")) if s_rows else None
    t = to_decimal(t_rows[0].get("[Rows]")) if t_rows else None
    base = {"item": q["item_name"], "item_id": q["item_id"], "category": "Table",
            "name": f"{q['item_name']} parity", "context": context, "check": "INTEGRITY",
            "qkind": q["kind"], "mode": "INTEGRITY", "tol_source": "EXACT", "tolpct": "0",
            "oracle": None, "dax": q["dax"],
            "source": None if s is None else str(s), "target": None if t is None else str(t)}
    if s is None or t is None:
        return {**base, "status": "BLOCKED", "cls": "RESULT_MISSING",
                "reason": "A row count is missing on the source or the Power BI side."}
    if s == t:
        return {**base, "status": "PASS", "cls": "ROW_COUNT_MATCH",
                "reason": f"All {s} source rows are loaded in Power BI."}
    return {**base, "status": "FAIL", "cls": "ROW_COUNT_MISMATCH",
            "reason": f"The source has {s} rows but Power BI has {t}."}


def flag_compensating(records: list[dict]) -> None:
    """A total that does not fail while some of its slices do: the differences may cancel out."""
    by_item: dict[str, list[dict]] = {}
    for r in records:
        by_item.setdefault(r["item_id"], []).append(r)
    for recs in by_item.values():
        bad = [r for r in recs if r.get("qkind") == "measure_slice" and r["status"] == "FAIL"]
        if not bad:
            continue
        for r in recs:
            if r.get("qkind") == "measure_total" and r["status"] != "FAIL":
                r["compensating"] = True
                r["reason"] = (f"{r['reason']} Warning: {len(bad)} slice result(s) of this calculation fail, "
                               "so differences may be cancelling out inside this total.")


def _metric_name(q: dict, row: dict) -> str:
    base = f"{q['item_name']} parity"
    if q["kind"] == "measure_slice" and row.get("key"):
        base += " [" + ", ".join(f"{k}={v}" for k, v in row["key"].items()) + "]"
    return base


# ------------------------------------------------------------------ metrics
def compare_metrics(settings, plan: dict, tables: dict[str, pd.DataFrame], index, payload: dict,
                    oracle: Optional[dict], ometa: dict, ro: Optional["RO.Effective"] = None) -> list[dict]:
    """ro: the unified run oracle (run_oracle.load_effective). When given, verdicts come from
    verdict.adjudicate (evidence tags, legacy-defect decisions); when None the original three-way
    comparison runs exactly as before (ASSUREBI_ORACLE_FILE, parity-only)."""
    plan_by_item = {m["itemId"]: m for m in plan["measures"]}
    got = {q["name"]: q for q in payload["queries"]}
    tol = ({"abs": settings.abs_tol, "rel_pct": settings.rel_tol_pct}
           if settings.abs_tol is not None or settings.rel_tol_pct is not None else None)
    records: list[dict] = []
    oracle_v = (ro.version if ro is not None else (ometa.get("version") if oracle is not None else None))
    pbi_vals: dict[str, dict] = {}

    for b in plan["blocked"]:
        records.append({"item": b["itemName"], "item_id": b["itemId"],
                        "category": "Table" if b["kind"] == "table" else "Calculation",
                        "name": f"{b['itemName']} parity", "context": "Not executed",
                        "source": "Not measured", "target": "Not executed",
                        "status": "BLOCKED", "cls": "TARGET_LOGIC_MISSING", "reason": b["reason"],
                        "mode": None, "tol_source": None,
                        "check": "INTEGRITY" if b["kind"] == "table" else "KPI", "qkind": "blocked",
                        "oracle_v": None})

    for q in plan["queries"]:
        category = "Table" if q["kind"] == "table_rows" else "Calculation"
        context = {"table_rows": "Row count", "measure_total": "Total (all rows)"}.get(
            q["kind"], f"Slice by {q.get('slice_col')}")
        base = {"item": q["item_name"], "item_id": q["item_id"], "category": category,
                "name": f"{q['item_name']} parity", "context": context, "source": "Not measured",
                "status": "BLOCKED", "cls": "EXECUTION_ERROR", "mode": None, "tol_source": None,
                "check": "INTEGRITY" if q["kind"] == "table_rows" else "KPI", "qkind": q["kind"],
                "oracle_v": oracle_v}
        res = got.get(q["name"])
        if res is None:
            records.append({**base, "target": "Not executed",
                            "reason": "The Desktop agent did not return this query."})
            continue
        if res.get("status") != "OK":
            records.append({**base, "target": "Query failed",
                            "reason": str(res.get("error") or "Query failed in Power BI Desktop.")[:1000]})
            continue
        try:
            s_rows = _source_rows(q, plan_by_item, tables, index)
        except (Unsupported, KeyError) as exc:
            records.append({**base, "target": "Source not evaluated", "reason": str(exc)[:1000]})
            continue
        t_rows = _norm_rows(res.get("rows") or [])
        if q["kind"] == "measure_slice":
            key_col = f"{q['table']}[{q['slice_col']}]"
            t_rows = _blank_keys(t_rows, key_col)
        if ro is not None and q["kind"] != "table_rows":
            records.extend(_adjudicate_query(settings, q, base, s_rows, t_rows, plan_by_item, tables, index, ro,
                                             pbi_vals))
            continue
        o_rows = None if oracle is None else _norm_rows(oracle.get(q["name"], []) or [])
        if oracle is not None and q["name"] not in oracle:
            o_rows = None
        if q["kind"] == "table_rows" and o_rows is None:
            records.append({**integrity_record(q, s_rows, t_rows, context), "oracle_v": oracle_v})
            continue
        pct = (ometa.get("tolerance_by_query") or {}).get(q["name"])
        q_tol = {"abs": "0", "rel_pct": str(pct)} if pct not in (None, "") else tol
        query = {"name": q["name"], **({"tolerance": q_tol} if q_tol else {})}
        for r in compare_query(query, s_rows, t_rows, o_rows):
            records.append({"item": q["item_name"], "item_id": q["item_id"], "category": category,
                            "name": _metric_name(q, r), "context": context,
                            "source": r.get("source_value"), "target": r.get("target_value"),
                            "oracle": r.get("oracle_value"), "status": r["verdict"],
                            "cls": r["classification"], "reason": r["reason"],
                            "mode": r.get("mode"), "tol_source": r.get("tolerance_source"),
                            "tolpct": str(pct) if pct not in (None, "") else None,
                            "dax": q["dax"], "check": "INTEGRITY" if q["kind"] == "table_rows" else "KPI",
                            "qkind": q["kind"], "oracle_v": oracle_v})
    flag_compensating(records)
    if ro is not None:
        records.extend(_sum_rule_records(plan, plan_by_item, pbi_vals, oracle_v))
        for r in records:
            if r.get("check") != "INTEGRITY" and r.get("check") != "RULE":
                r.setdefault("evidence", V.NOT_VERIFIED)
                r.setdefault("evidence_label", V.EVIDENCE_LABEL[V.NOT_VERIFIED])
    return records


def _tolerance_for(settings, ref_tol: Optional[str]) -> dict:
    if ref_tol not in (None, ""):
        return {"abs": "0", "rel_pct": str(ref_tol)}
    return {"abs": settings.abs_tol, "rel_pct": settings.rel_tol_pct}


def _adjudicate_query(settings, q: dict, base: dict, s_rows: list[dict], t_rows: list[dict],
                      plan_by_item: dict, tables, index, ro, pbi_vals: dict) -> list[dict]:
    """One total, or one slice query, judged value by value with verdict.adjudicate."""
    item = plan_by_item[q["item_id"]]
    expr, table, key = item["expression"], q["table"], f"[{q['measure']}]"
    is_slice = q["kind"] == "measure_slice"
    key_col = f"{table}[{q['slice_col']}]" if is_slice else None

    def keyed(rows):
        d, dup = {}, set()
        for r in rows:
            k = r.get(key_col) if is_slice else ""
            if k in d:
                dup.add(k)
            d.setdefault(k, r.get(key))
        return d, dup

    s_map, s_dup = keyed(s_rows)
    t_map, t_dup = keyed(t_rows)
    groups = {}
    if is_slice:
        for gval, g in tables[table].groupby(q["slice_col"], sort=True, dropna=False):
            groups[group_label(gval)] = g
    out = []
    for k in sorted(set(s_map) | set(t_map), key=str):
        label = f"{q['slice_col']}={k}" if is_slice else "Total"
        context = base["context"] + (f" = {k}" if is_slice else "")
        rec = {**base, "context": context, "name": base["name"] + (f" [{q['slice_col']}={k}]" if is_slice else ""),
               "dax": q["dax"]}
        if k in s_dup or k in t_dup:
            out.append({**rec, "source": None, "target": None, "status": "BLOCKED", "cls": "GRAIN_VIOLATION",
                        "reason": "Duplicate key - grain violated, cannot safely compare."})
            continue
        if k not in s_map or k not in t_map:
            out.append({**rec, "source": s_map.get(k), "target": t_map.get(k), "status": "FAIL",
                        "cls": "ROW_MISSING",
                        "reason": "Row missing on source or target - missing and extra rows fail."})
            continue
        # a slice whose rows cannot be found must not fall back to the whole table (that would give a wrong
        # business-formula value); an empty frame makes resolve_reference use the baseline instead
        df = (groups.get(k) if groups.get(k) is not None else tables[table].iloc[0:0]) if is_slice else tables[table]
        ref = RO.resolve_reference(ro, q["item_id"], expression=expr, table=table, df=df, index=index, label=label)
        defect = ro.defects.get(q["item_id"]) or {}
        v = V.adjudicate(s_map[k], t_map[k], reference=ref.value, reference_evidence=ref.evidence,
                         tol=_tolerance_for(settings, ref.tol_pct), run_choice=ro.choice,
                         defect_decision=defect.get("decision"), corrected=ref.corrected,
                         kpi_defect_open=ro.open_defect_state(q["item_id"]), kpi_note=ref.note)
        slot = pbi_vals.setdefault(q["item_id"], {})
        if is_slice:
            slot.setdefault("measure_slice", {}).setdefault(q["slice_col"], {})[k] = t_map[k]
        else:
            slot["measure_total"] = {"": t_map[k]}
        out.append({**rec, "source": s_map[k], "target": t_map[k], "oracle": v["reference"], "status": v["status"],
                    "cls": v["cls"], "reason": v["reason"], "mode": ro.choice, "tol_source": "RUN_ORACLE",
                    "evidence": v["evidence"], "evidence_label": v["evidence_label"], "diff_text": v["diff_text"],
                    "defect": v["defect"], "defect_state": v["defect_state"],
                    "decision": defect.get("decision"), "exception": v.get("exception", False)})
    return out


_ADDITIVE = re.compile(r"^\s*(sum|count)\s*\(\s*\[[^\]]+\]\s*\)\s*$", re.I)


def _sum_rule_records(plan: dict, plan_by_item: dict, pbi_vals: dict, oracle_v) -> list[dict]:
    """Rule needing no values: for a Sum / Count KPI the slices of one column add up to the total
    (checked on the Power BI numbers). Skipped, never guessed, for ratios and other expressions."""
    from decimal import Decimal as D
    out = []
    for iid, vals in pbi_vals.items():
        item = plan_by_item.get(iid)
        total = (vals.get("measure_total") or {}).get("")
        if not item or total is None or not _ADDITIVE.match(item["expression"] or ""):
            continue
        t = to_decimal(total)
        for col, slices in (vals.get("measure_slice") or {}).items():
            parts = [to_decimal(v) for v in slices.values()]
            if t is None or not parts or any(p is None for p in parts):
                continue
            s = sum(parts, D(0))
            ok = abs(s - t) <= D("0.01")
            out.append({"item": item["itemName"], "item_id": iid, "category": "Calculation",
                        "name": f"{item['itemName']} rule", "context": f"Slices of {col} add up to the total",
                        "source": str(s), "target": str(t), "status": "PASS" if ok else "FAIL",
                        "cls": "RULE_SLICES_SUM" if ok else "RULE_SLICES_SUM_FAILED",
                        "reason": ("The slices add up to the total." if ok else
                                   f"The slices add up to {s} but the total is {t}."),
                        "check": "RULE", "qkind": "rule", "mode": None, "tol_source": None, "oracle_v": oracle_v})
    return out


def defects_from_records(records: list[dict]) -> list[dict]:
    """Legacy defects found in comparator records, in the shape run_oracle.note_defects takes."""
    return [{"item_id": r["item_id"], "name": r["item"], "scope": f"{r['name']} - {r['context']}",
             "spotfire": r.get("source"), "powerbi": r.get("target"), "reference": r.get("oracle")}
            for r in records if r.get("defect")]


# ------------------------------------------------------------------ journeys
def _expected_state(step: dict) -> str:
    return f"Filter context applied: {step['requested_action']}"


def replay_journeys(settings, run_id: str, plan: dict, tables: dict[str, pd.DataFrame], index,
                    payload: dict, oracle: Optional[dict], ometa: dict,
                    journey_oracle: Optional[dict] = None, jo_meta: Optional[dict] = None,
                    spotfire_sheet: Optional[dict] = None, require_results: bool = False,
                    ro: Optional["RO.Effective"] = None) -> dict:
    """Build the same journey_result.json shape the Playwright runner writes.

    Each journey is compared on its own (a failure only stops that journey), then the
    steps are renumbered into one list so the existing persistence stores them unchanged.
    """
    got: dict[tuple[str, int], dict] = {}
    for j in payload.get("journeys", []):
        for s in j.get("steps", []):
            got[(j["journey_id"], s["step_number"])] = s

    all_steps: list[dict] = []
    totals = {"results": 0, "computed": 0, "missing": 0}      # where the Spotfire values came from
    step_prov: dict[int, dict[str, int]] = {}
    for journey in plan.get("journeys", []):
        exp_steps, act_steps = [], []
        role = journey.get("role_case") or "approved_viewer"
        for step in journey["steps"]:
            vals = source_step_values(journey, step, tables, index)
            from_sheet = spotfire_sheet is not None or require_results
            if from_sheet:
                # Spotfire value comes from the results file; blank = missing (never guessed)
                sheet_vals = (spotfire_sheet or {}).get("values", {})
                vals = {m["metric_id"]: sheet_vals.get(entry_key(journey["id"], step["step_number"], m["metric_id"]))
                        for m in step["measures"]}
            prov = {"results": 0, "computed": 0, "missing": 0}
            for m in step["measures"]:
                if vals.get(m["metric_id"]) is None:
                    prov["missing"] += 1
                else:
                    prov["results" if from_sheet else "computed"] += 1
            for k, v in prov.items():
                totals[k] += v
            step_prov[id(step)] = prov
            metrics = []
            for m in step["measures"]:
                exp = {"metric_id": m["metric_id"], "metric_name": m["measure"], "category": "Calculation",
                       "kind": "MEASURE", "unit": "",
                       "filter_state": ", ".join(FL.describe(f) for f in step["filters"]) or "All",
                       "spotfire_value": vals.get(m["metric_id"])}
                if ro is not None:
                    # Unified run oracle: reference slice > business formula > baseline. Nothing to type per step.
                    df_step = FL.apply(tables[journey["table"]], step["filters"])
                    jkey = entry_key(journey["id"], step["step_number"], m["metric_id"])
                    ref = RO.resolve_reference(ro, m["itemId"], expression=m["expression"], table=journey["table"],
                                               df=df_step, index=index,
                                               label=RO.slice_label_of_filters(step["filters"]), journey_key=jkey)
                    defect = ro.defects.get(m["itemId"]) or {}
                    exp["item_id"] = m["itemId"]
                    exp["adjudicate"] = {
                        "reference": ref.value, "reference_evidence": ref.evidence,
                        "tol": _tolerance_for(settings, ref.tol_pct), "run_choice": ro.choice,
                        "defect_decision": defect.get("decision"), "corrected": ref.corrected,
                        "kpi_defect_open": ro.open_defect_state(m["itemId"]), "kpi_note": ref.note}
                    exp["oracle_value"] = ref.value
                    exp["oracle_version"] = ro.version
                    exp["evidence_basis"] = ref.basis
                elif not step["filters"] and oracle and ometa.get("approval_ref"):
                    rows = oracle.get(f"total:{m['itemId']}")
                    val = next((v for k, v in rows[0].items() if k.startswith("[")), None) if rows else None
                    if val is not None:
                        exp.update(oracle_value=str(val), approval_ref=ometa["approval_ref"],
                                   oracle_version=ometa.get("version", 1))
                # Approved value from the Journey Oracle form (Stage 6). It is specific to this
                # step and metric, so it wins over the whole-model total above.
                jo = (None if ro is not None else
                      (journey_oracle or {}).get(f"{journey['id']}|{step['step_number']}|{m['metric_id']}"))
                if jo is not None and (jo_meta or {}).get("approval_ref"):
                    exp.update(oracle_value=str(jo["expected_value"]), approval_ref=jo_meta["approval_ref"],
                               oracle_version=jo_meta.get("version", 1))
                if settings.abs_tol is not None:
                    exp["absolute_tolerance"] = settings.abs_tol
                if settings.rel_tol_pct is not None:
                    exp["tolerance_pct"] = settings.rel_tol_pct
                if jo is not None and jo.get("tolerance_pct") not in (None, ""):
                    exp["tolerance_pct"] = str(jo["tolerance_pct"])
                metrics.append(exp)
            exp_steps.append({"step_number": step["step_number"], "action_type": step["action_type"],
                              "requested_action": step["requested_action"], "role": role,
                              "expected_state": _expected_state(step), "metrics": metrics})

            res = got.get((journey["id"], step["step_number"]))
            act = {"step_number": step["step_number"], "action_type": step["action_type"],
                   "requested_action": step["requested_action"], "role": role,
                   "observed_state": None, "metrics": [],
                   "execution": {"executed": False, "error": "The Desktop agent did not return this step."},
                   "duration_ms": None}
            if res is not None:
                act["duration_ms"] = res.get("duration_ms")
                if res.get("status") == "OK" and res.get("rows"):
                    row = _norm_rows(res["rows"])[0]
                    act["execution"] = {"executed": True, "operation": "dax"}
                    act["observed_state"] = _expected_state(step)
                    for m in step["measures"]:
                        v = row.get(f"[{m['measure']}]")
                        act["metrics"].append({"metric_id": m["metric_id"],
                                               "raw_text": None if v is None else str(v),
                                               "value": None if v is None else str(v)})
                elif res.get("status") == "OK":
                    act["execution"] = {"executed": True, "operation": "dax"}
                    act["observed_state"] = _expected_state(step)  # query ran; measures blank under this filter
                    act["metrics"] = [{"metric_id": m["metric_id"], "raw_text": None, "value": None}
                                      for m in step["measures"]]
                else:
                    act["execution"] = {"executed": False, "error": str(res.get("error") or "Query failed.")[:1000]}
            act_steps.append(act)
        compared = _with_values(compare_journey_steps(exp_steps, act_steps), source_name(plan))
        for st, stp in zip(compared, journey["steps"]):
            _add_provenance(st, step_prov.get(id(stp)), source_name(plan), evidence_for(plan, spotfire_sheet))
        all_steps.extend(_tag(compared, journey))

    for n, s in enumerate(all_steps, start=1):
        s["step_number"] = n
        for m in s.get("metrics", []):
            m["step_number"] = n
    verdict = summarize_journey(all_steps) if all_steps else {
        "total_steps": 0, "passed_steps": 0, "failed_steps": 0, "blocked_steps": 0,
        "inconclusive_steps": 0, "status": "BLOCKED"}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    personas = sorted({(j.get("persona") or j.get("role_case") or "").strip() for j in plan.get("journeys", [])} - {""})
    rules = journey_rules(plan, all_steps, ro) if ro is not None else []
    result = {"run_id": run_id, "journey_id": f"journey-{run_id}", "name": "Power BI Desktop journey replay (DAX semantic check)",
              "persona": "; ".join(personas) or "Migration Assurance Engine", "report_url": "powerbi-desktop://local",
              "spotfire_value_sources": totals,
              "started_at": now, "finished_at": now, "verdict": verdict, "steps": all_steps,
              **({"rules": rules, "oracle_version": ro.version,
                  "defects": journey_defects(all_steps)} if ro is not None else {})}
    if ro is not None:
        verdict["rule_failures"] = sum(1 for r in rules if r["status"] == "FAIL")
    if not all_steps:
        result["blocked_reason"] = "The plan has no translated measures, so there is nothing to replay."
    return result


_COUNT_ONLY = re.compile(r"^\s*(count|distinctcount)\s*\(\s*\[[^\]]+\]\s*\)\s*$", re.I)


def journey_defects(steps: list[dict]) -> list[dict]:
    """Legacy defects seen at journey steps, in the shape run_oracle.note_defects takes."""
    out = []
    for st in steps:
        for m in st.get("metrics", []):
            if m.get("defect") and m.get("metric_id"):
                out.append({"item_id": m.get("item_id") or m["metric_id"], "name": m.get("metric_name"),
                            "scope": f"{st.get('requested_action')} - {m.get('metric_name')}",
                            "spotfire": m.get("spotfire_value"), "powerbi": m.get("powerbi_value"),
                            "reference": m.get("reference_value")})
    return out


def journey_rules(plan: dict, all_steps: list[dict], ro) -> list[dict]:
    """Rules that need no expected values, checked on the Power BI numbers of each journey:
      1. adding a filter never increases a count;
      2. clearing all filters returns the starting totals.
    Only plain Count / DistinctCount measures take part in rule 1 (a sum or a ratio can legitimately rise)."""
    out: list[dict] = []
    offset = 0
    for journey in plan.get("journeys", []):
        n = len(journey["steps"])
        steps = all_steps[offset:offset + n]
        offset += n
        if len(steps) != n:
            continue
        first = {m["metric_id"]: to_decimal(m.get("powerbi_value")) for m in steps[0].get("metrics", [])}
        for i, (plan_step, st) in enumerate(zip(journey["steps"], steps)):
            vals = {m["metric_id"]: to_decimal(m.get("powerbi_value")) for m in st.get("metrics", [])}
            prev_filters = journey["steps"][i - 1]["filters"] if i else []
            for meas in plan_step["measures"]:
                mid, name = meas["metric_id"], meas["measure"]
                cur = vals.get(mid)
                if cur is None:
                    continue
                adds = bool(plan_step["filters"]) and len(plan_step["filters"]) > len(prev_filters) and i > 0
                if adds and _COUNT_ONLY.match(meas.get("expression") or ""):
                    before = to_decimal(next((m.get("powerbi_value") for m in steps[i - 1].get("metrics", [])
                                              if m["metric_id"] == mid), None))
                    if before is not None:
                        ok = cur <= before
                        out.append({"journey": journey["name"], "step": plan_step["step_number"], "metric": name,
                                    "rule": "Adding a filter never increases a count",
                                    "status": "PASS" if ok else "FAIL",
                                    "reason": (f"{name}: {cur} after the filter, {before} before." if ok else
                                               f"{name} rose from {before} to {cur} after adding a filter.")})
                if i > 0 and not plan_step["filters"] and journey["steps"][i - 1]["filters"] and first.get(mid) is not None:
                    ok = cur == first[mid]
                    out.append({"journey": journey["name"], "step": plan_step["step_number"], "metric": name,
                                "rule": "Clearing filters returns the starting totals",
                                "status": "PASS" if ok else "FAIL",
                                "reason": (f"{name}: {cur}, same as when the report was opened." if ok else
                                           f"{name} is {cur} after clearing but was {first[mid]} when the report opened.")})
    return out



def source_name(plan: Optional[dict]) -> str:
    """'Tableau' or 'Spotfire': the platform this run is migrating from, for stored text."""
    return "Tableau" if (plan or {}).get("sourcePlatform") == "tableau" else "Spotfire"


def evidence_for(plan: Optional[dict], sheet: Optional[dict]) -> str:
    """Evidence label of the uploaded results. Only Tableau runs have one: a Spotfire run's text never changes."""
    return (sheet or {}).get("evidence", "") if (plan or {}).get("sourcePlatform") == "tableau" else ""


def _add_provenance(step: dict, prov: Optional[dict], name: str = "Spotfire", evidence: str = "") -> None:
    """Say, under the source values of a step, whether they were measured in the source tool or computed here.

    evidence: "measured" = read automatically in the source tool (Tableau Desktop extension),
              "manual" = typed into a results sheet by a person, "" = unknown / Spotfire script.
    """
    beh = step.get("behavior")
    if not prov or not isinstance(beh, dict):
        return
    parts = []
    if prov["results"]:
        how = {"measured": f"measured in {name} Desktop (automatic)", "manual": f"typed from the {name} results sheet"
               }.get(evidence, f"from the {name} results")
        parts.append(f"{prov['results']} {how}")
    if prov["computed"]:
        parts.append(f"{prov['computed']} computed from the source data (no {name} results supplied)")
    if prov["missing"]:
        parts.append(f"{prov['missing']} missing")
    if parts:
        beh["expected_state"] = f"{beh.get('expected_state', '')}\n{name} values: " + ", ".join(parts)


def _with_values(steps: list[dict], name: str = "Spotfire") -> list[dict]:
    """Show the three values of every metric in the step's expected / actual text.

    The journey tables only keep one short text per side, so without this the Stage 6 page
    could not show the Spotfire, Oracle and Power BI values the comparison used.
    """
    def show(v: Any) -> str:
        return "-" if v in (None, "") else str(v)

    def clean(x: Any) -> str:
        return str("" if x in (None, "") else x).replace("|", "/").replace("\n", " ").strip()

    for st in steps:
        ms = st.get("metrics") or []
        if not ms:
            continue
        beh = st.get("behavior")
        if not isinstance(beh, dict):
            beh = {}
            st["behavior"] = beh
        base = beh.get("expected_state") or "Filter context applied"
        beh["expected_state"] = (
            f"{base}\n{name}: " + "; ".join(f"{m.get('metric_name')} = {show(m.get('spotfire_value'))}" for m in ms)
            + "\nOracle: " + "; ".join(f"{m.get('metric_name')} = {show(m.get('oracle_value'))}" for m in ms))
        beh["actual_state"] = "Power BI: " + "; ".join(
            f"{m.get('metric_name')} = {show(m.get('powerbi_value'))} [{m.get('status')}]" for m in ms)
        # NEW: one machine-readable line per metric so Stage 6 can draw a plain table with the exact
        # difference in numbers (name|spotfire|oracle|power bi|status|absolute diff|% diff|reason).
        for m in ms:
            beh["actual_state"] += "\n@@M|" + "|".join(clean(x) for x in (
                m.get("metric_name"), m.get("spotfire_value"), m.get("oracle_value"), m.get("powerbi_value"),
                m.get("status"), m.get("absolute_diff"), m.get("relative_diff_pct"), (m.get("reason") or "")[:400],
                m.get("evidence"), m.get("diff_text"), m.get("defect_state")))
    return steps


def _tag(steps: list[dict], journey: dict) -> list[dict]:
    for s in steps:
        s["requested_action"] = f"[{journey['table']}] {s.get('requested_action')}"
    return steps


# ------------------------------------------------------------------ oracle
def load_oracle(settings, tenant_id=None, application_id=None, snapshot_id=None,
                plan=None) -> tuple[Optional[dict], dict]:
    """Business Oracle saved for this snapshot (Stage 5 form) first, then ASSUREBI_ORACLE_FILE."""
    import json
    if snapshot_id and plan:
        from app.powerbi.oracle_store import build_oracle_for_run
        oracle, meta = build_oracle_for_run(tenant_id, application_id, snapshot_id, plan)
        if oracle:
            return oracle, meta
    if not settings.oracle_file:
        return None, {}
    data = json.loads(settings.oracle_file.read_text(encoding="utf-8"))
    meta = data.pop("_meta", {}) if isinstance(data, dict) else {}
    return data, meta