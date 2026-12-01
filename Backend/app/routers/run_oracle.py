"""Run oracle API: one oracle per run for Stage 5 (comparator) and Stage 6 (journeys).

    GET  .../run-oracle                         state: decision, KPIs (source, signals), defects, sign-off, version
    POST .../run-oracle/decision                run decision: BASELINE | VERIFY (name, role, note, time, version)
    POST .../run-oracle/kpis/{item_id}/source   BASELINE | REFERENCE | FORMULA for one KPI (+ optional displayName)
    POST .../run-oracle/formula/check           can this business formula be evaluated? preview of the total
    POST .../run-oracle/kpis/{item_id}/verify   value (+ optional formula) for one KPI. preview=true only checks;
                                                otherwise value and formula are saved together or not at all
    POST .../run-oracle/upload                  Excel / CSV / pasted table -> matched / unmatched report (commit=true stores)
    GET  .../run-oracle/request-pack            Excel request pack (KPIs and key slices, blank value/source/owner)
    POST .../run-oracle/defects/{item_id}       ACCEPT | CORRECT | LATER for a legacy defect (+ optional kpiName)
    GET  .../run-oracle/results                 server-side paged results: summary, failures first, filters
    GET  .../run-oracle/signoff                 blockers and documented exceptions

Every write that can change a verdict re-compares the stored Power BI results (when there are any), so the
screen shows the effect straight away. The same write also recalculates the Stage 7 certification gates, so the
certification page never shows a copy that is older than the decision that was just saved. The Spotfire script
toggle is not involved here.

A KPI can carry a business display name (given together with a changed formula). It is applied when the state and
the results are read; the original name and the item id are never changed.
"""
import asyncio
import base64
import json
import logging
import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response
from sqlalchemy import case, func, select

from app.auth import CurrentUser, get_current_user
from app.comparator import to_decimal, values_match
from app.db import SessionLocal
from app.db_models import RunRecord, ValidationMetricRecord
from app.desktop import journey_apply as JA
from app.desktop import measure_correction as MC
from app.desktop import oracle_io as IO
from app.desktop import run_oracle as RO
from app.desktop import stages, store
from app.desktop import verdict as V
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import Unsupported, build_column_index, translate
from app.rls import set_tenant_context
from app.routers.journey_oracle import _run_snapshot, _tenant

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}/runs/{run_id}/run-oracle",
                   tags=["run-oracle"])


# ------------------------------------------------------------------ helpers
async def _ctx(project_id, application_id, run_id, user, x_tenant_id, need_plan=True):
    tenant = _tenant(user, x_tenant_id)
    snapshot = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    meta = await asyncio.to_thread(stages.load_meta, tenant, application_id, run_id)
    if need_plan and not meta:
        raise HTTPException(409, "The Power BI Desktop package has not been built for this run yet.")
    if not snapshot:
        raise HTTPException(409, "This run has no workbook snapshot.")
    return tenant, snapshot, meta


def _tables(tenant, application_id, snapshot, meta):
    src = load_source_tables(load_settings(), tenant, application_id, snapshot, list(meta["rowCounts"]))
    return src.tables, build_column_index(src.tables)


async def _recompute_gates(tenant, project_id, application_id, run_id, snapshot) -> bool:
    """Recalculate the Stage 7 certification gates from the evidence as it is now.

    The decision, value or defect choice is already saved when this runs, so a problem here is only logged
    and reported as gatesRecalculated=false; it never turns a saved decision into an error.
    """
    try:
        from app.routers.certification import recompute_gates      # imported here: no import cycle at start-up
        return await recompute_gates(tenant, project_id, application_id, run_id, snapshot) is None
    except Exception as exc:  # noqa: BLE001
        log.warning("Certification gates for run %s were not recalculated: %s", run_id, exc)
        return False


async def _refresh_results(tenant, project_id, application_id, run_id, snapshot) -> dict:
    """Compare again on the stored Power BI results; replay the journeys too; then recalculate the certification
    gates. Safe when nothing is uploaded yet (the gates are still recalculated: the run decision, a defect choice
    or a reference value can change them even before the Power BI results arrive)."""
    if not store.has_results(run_id):
        gates_ok = await _recompute_gates(tenant, project_id, application_id, run_id, snapshot)
        return {"recompared": False, "gatesRecalculated": gates_ok,
                "note": "Saved. It will be applied when the Power BI results arrive."}
    out: Dict[str, Any] = {"recompared": True}
    status, summary = await stages.compare(tenant, application_id, run_id, snapshot, True)
    out.update(compareStatus=status, compareSummary=summary)
    status, summary = await stages._replay(tenant, project_id, application_id, run_id, snapshot)
    out.update(replayStatus=status, replaySummary=summary)
    out["gatesRecalculated"] = await _recompute_gates(tenant, project_id, application_id, run_id, snapshot)
    return out


async def _sync_measures(tenant, application_id, run_id, snapshot, meta) -> dict:
    """Put the Power BI measures in line with the oracle (corrected formula -> DAX) and queue the run for the
    watcher. The decision is already saved at this point, so a problem is reported, never raised."""
    if not meta:
        return {}
    try:
        return await asyncio.to_thread(MC.sync_corrections, tenant, application_id, run_id, snapshot, meta)
    except (Unsupported, ValueError, RuntimeError) as exc:
        return {"measureError": str(exc)}


def _with_measure_note(out: dict, sync: dict) -> dict:
    if sync.get("changed"):
        out.update(measuresChanged=sync["changed"], queuedForDesktop=True, queuedRevision=sync.get("revision"),
                   note=("The Power BI measure(s) " + ", ".join(sync["changed"]) + " were rebuilt with your formula. "
                         "The run is queued for Power BI Desktop (the watcher picks it up). The results are compared "
                         "automatically when Desktop uploads them."))
    elif sync.get("measureError"):
        out.update(measureError=sync["measureError"], recompared=False,
                   note="Saved, but the Power BI measure could not be rebuilt: " + sync["measureError"])
    return out


def _display_name_or_none(payload: Dict[str, Any], key: str) -> Optional[str]:
    """None when the request does not carry the key (leave the name alone); otherwise the text, possibly ''."""
    if key not in payload or payload[key] is None:
        return None
    return str(payload[key])


def _validate_display_name(meta: Optional[dict], rec: Optional[dict], item_id: str, name: Optional[str]) -> Optional[str]:
    """Check a business display name: length, characters and that it does not clash with another KPI's name."""
    if name is None:
        return None
    name = name.strip()
    if not name:
        return ""
    if len(name) > 120 or re.search(r"[\x00-\x1f]", name):
        raise HTTPException(422, "The KPI name must be 120 characters or fewer and contain no control characters.")
    taken = set()
    if meta:
        taken |= {str(m["itemName"]).strip().lower() for m in meta["plan"].get("measures", []) if m["itemId"] != item_id}
    for iid, k in ((rec or {}).get("kpis") or {}).items():
        if iid != item_id and k.get("display_name"):
            taken.add(str(k["display_name"]).strip().lower())
    if name.lower() in taken:
        raise HTTPException(422, f"Another KPI is already called '{name}'. Choose a different name.")
    return name


def _correction_problem(rec: Optional[dict], item_id: str, m: dict, formula: str, total_text: Optional[str]) -> Optional[str]:
    """Why a corrected formula must not be saved, or None. A correction has to change something, and when the owner
    typed or uploaded a value for this KPI the formula has to give that value."""
    if RO.norm_expr(formula) == RO.norm_expr(m.get("expression")):
        return ("This formula is identical to the Spotfire expression, so it would not correct anything. "
                "Change the formula.")
    ref = RO.reference_total(rec, item_id)
    got = to_decimal(total_text)
    if ref is None or got is None:
        return None
    value, tol_pct = ref
    a_tol, r_tol = V._tol({"rel_pct": tol_pct})
    if values_match(to_decimal(value), got, a_tol, r_tol):
        return None
    return (f"The value is different in the formula: it gives {total_text}, but the value you entered is {value}. "
            f"Change the formula so that it gives {value}.")


def _signals(plan: dict, item_id: str, name: str, mismatched: set) -> list[str]:
    """Facts a reviewer may weigh when choosing what to verify. Never a 'critical' decision: the owner ticks."""
    out = []
    n = sum(1 for v in plan.get("visuals", []) if name and name.lower() in json.dumps(v, default=str).lower())
    if n >= 2:
        out.append(f"Appears in {n} Spotfire visuals")
    m = next((x for x in plan.get("measures", []) if x["itemId"] == item_id), None)
    expr = (m or {}).get("expression") or ""
    if len(re.findall(r"(?i)\b(sum|count|distinctcount|avg|average|min|max)\s*\(", expr)) >= 2 or "/" in expr:
        out.append("Combines several aggregations or a ratio")
    cols = set(re.findall(r"\[([^\]]+)\]", expr))
    shared = sum(1 for x in plan.get("measures", []) if x["itemId"] != item_id
                 and cols & set(re.findall(r"\[([^\]]+)\]", x.get("expression") or "")))
    if shared:
        out.append(f"Shares columns with {shared} other calculation(s)")
    if item_id in mismatched:
        out.append("Spotfire and Power BI differed in this run")
    return out


def _mismatched_items(run_id: str, tenant: str) -> set:
    try:
        with SessionLocal() as s:
            set_tenant_context(s, tenant)
            rows = s.execute(select(ValidationMetricRecord.evidence_id).where(
                ValidationMetricRecord.run_id == run_id, ValidationMetricRecord.status == "FAIL")).all()
        return {r[0] for r in rows}
    except Exception:  # noqa: BLE001
        return set()


# ------------------------------------------------------------------ state
@router.get("")
async def state(project_id: str, application_id: str, run_id: str,
                current_user: CurrentUser = Depends(get_current_user),
                x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("reader")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    plan = meta["plan"]
    rec = RO.load_raw(tenant, application_id, snapshot)
    eff = RO.load_effective(tenant, application_id, snapshot, plan)
    mism = await asyncio.to_thread(_mismatched_items, run_id, tenant)
    kpis = []
    for m in plan.get("measures", []):
        cfg = (eff.kpis.get(m["itemId"]) if eff else None) or {}
        shown = cfg.get("display_name") or m["itemName"]
        kpis.append({"itemId": m["itemId"], "name": shown, "originalName": m["itemName"],
                     "displayName": cfg.get("display_name"), "expression": m.get("expression"),
                     "source": cfg.get("source", RO.SRC_BASELINE), "formula": cfg.get("formula"),
                     "owner": cfg.get("owner", ""), "critical": bool(cfg.get("critical")),
                     "provenance": cfg.get("provenance"), "referenceCount": len(cfg.get("references", [])),
                     "referenceValue": (RO.total_reference(cfg) or (None, None))[0],
                     "referenceTolerance": (RO.total_reference(cfg) or (None, None))[1],
                     "corrected": bool(cfg.get("corrected")),
                     "signals": _signals(plan, m["itemId"], m["itemName"], mism)})
    for b in plan.get("blocked", []):
        if b.get("kind") == "calculation":
            kpis.append({"itemId": b["itemId"], "name": b["itemName"], "originalName": b["itemName"],
                         "expression": b.get("expression"),
                         "source": RO.SRC_BASELINE, "supported": False,
                         "notSupportedReason": f"Not supported: {b.get('reason')}. Stays on the Spotfire baseline."})
    failed = 0
    try:
        with SessionLocal() as s:
            set_tenant_context(s, tenant)
            run = s.get(RunRecord, run_id)
            failed = int(getattr(run, "failed_metrics", 0) or 0)
    except Exception:  # noqa: BLE001
        pass
    defects = []
    for d in (rec or {}).get("defects", {}).values():
        dn = ((eff.kpis.get(d.get("item_id")) if eff else None) or {}).get("display_name")
        defects.append({**d, "name": dn} if dn else d)
    return {"decision": (rec or {}).get("run_decision") or (eff.decision if eff and eff.legacy else None),
            "decided": eff is not None and eff.choice is not None, "choice": eff.choice if eff else None,
            "legacyValues": bool(eff and eff.legacy), "version": (eff.version if eff else 0),
            "kpis": kpis, "defects": defects,
            "signoff": RO.signoff_blockers(rec, failed_count=failed), "history": (rec or {}).get("history", [])[-20:],
            "desktop": {"packageBuilt": store.has_package(run_id), "resultsReceived": store.has_results(run_id),
                        "revision": JA.revision(run_id)}}


# ------------------------------------------------------------------ decision
@router.post("/decision")
async def decision(project_id: str, application_id: str, run_id: str, payload: Dict[str, Any] = Body(...),
                   current_user: CurrentUser = Depends(get_current_user),
                   x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    # TODO production: "reviewer" (the business approver); see routers/oracle.py for why "engineer" for now.
    current_user.require("engineer")
    tenant, snapshot, _ = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id, need_plan=False)
    try:
        rec = await asyncio.to_thread(RO.set_run_decision, tenant, application_id, snapshot, payload.get("choice"),
                                      current_user.name, payload.get("role") or "", payload.get("note") or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"decision": rec["run_decision"], "version": rec["version"],
            **await _refresh_results(tenant, project_id, application_id, run_id, snapshot)}


# ------------------------------------------------------------------ KPI source + formulas
@router.post("/formula/check")
async def formula_check(project_id: str, application_id: str, run_id: str, payload: Dict[str, Any] = Body(...),
                        current_user: CurrentUser = Depends(get_current_user),
                        x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("reader")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    m = next((x for x in meta["plan"]["measures"] if x["itemId"] == payload.get("itemId")), None)
    if not m:
        raise HTTPException(404, "KPI not found (or it is not supported, so it stays on the baseline).")
    tables, index = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
    out = RO.check_formula(str(payload.get("formula") or ""), tables[m["table"]], m["table"], index)
    out["sameAsSpotfire"] = RO.norm_expr(payload.get("formula")) == RO.norm_expr(m.get("expression"))
    if out["sameAsSpotfire"]:
        out["warning"] = "This formula is identical to the Spotfire expression, so it gives no independent evidence."
    if not out["supported"]:
        out["label"] = "Not supported: this KPI stays on the Spotfire baseline."
    else:       # show what Power BI will calculate (the owner never types DAX)
        try:
            out["dax"] = translate(str(payload.get("formula") or ""), tables, index).dax
        except Unsupported as exc:
            out["daxNote"] = f"This formula cannot be built as a Power BI measure: {exc}"
    if payload.get("forCorrection") and out.get("supported"):
        out["problem"] = _correction_problem(RO.load_raw(tenant, application_id, snapshot), str(payload.get("itemId")),
                                             m, str(payload.get("formula") or ""), out.get("total"))
    return out


@router.post("/kpis/{item_id}/source")
async def kpi_source(project_id: str, application_id: str, run_id: str, item_id: str,
                     payload: Dict[str, Any] = Body(...),
                     current_user: CurrentUser = Depends(get_current_user),
                     x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    m = next((x for x in meta["plan"]["measures"] if x["itemId"] == item_id), None)
    if not m:
        raise HTTPException(404, "KPI not found or not supported (it stays on the baseline).")
    source = str(payload.get("source") or "").upper()
    if source == RO.SRC_FORMULA:
        tables, index = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
        chk = RO.check_formula(str(payload.get("formula") or ""), tables[m["table"]], m["table"], index)
        if not chk["supported"]:
            raise HTTPException(422, f"Not supported: {chk['reason']} This KPI stays on the Spotfire baseline.")
    display = _validate_display_name(meta, RO.load_raw(tenant, application_id, snapshot), item_id,
                                     _display_name_or_none(payload, "displayName"))
    try:
        rec = await asyncio.to_thread(
            RO.set_kpi_source, tenant, application_id, snapshot, item_id, m["itemName"], source, current_user.name,
            formula=payload.get("formula"), owner=str(payload.get("owner") or ""), critical=payload.get("critical"),
            display_name=display)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sync = await _sync_measures(tenant, application_id, run_id, snapshot, meta)
    return _with_measure_note({"version": rec["version"],
                               **await _refresh_results(tenant, project_id, application_id, run_id, snapshot)}, sync)


@router.post("/kpis/{item_id}/verify")
async def kpi_verify(project_id: str, application_id: str, run_id: str, item_id: str,
                     payload: Dict[str, Any] = Body(...),
                     current_user: CurrentUser = Depends(get_current_user),
                     x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """A value (and optionally the formula that gives it) for one KPI.

    Body: {value, formula?, tolerancePct?, displayName?, note?, mode: 'verify' | 'correction', preview?}
    preview=true   only checks and returns what the dialog shows. Nothing is stored.
    preview=false  checks again and, only when everything agrees, stores the value and the formula in ONE write.
                   Any problem is a 422 and nothing at all is stored."""
    preview = bool(payload.get("preview"))
    current_user.require("reader" if preview else "engineer")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    m = next((x for x in meta["plan"]["measures"] if x["itemId"] == item_id), None)
    if not m:
        raise HTTPException(404, "KPI not found or not supported (it stays on the baseline).")
    tables, index = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
    rec = RO.load_raw(tenant, application_id, snapshot)
    out = await asyncio.to_thread(RO.assess_value, rec, item_id, m, tables, index, payload)
    if preview:
        return out
    if not out["ok"]:
        raise HTTPException(422, out["problem"])
    display = _validate_display_name(meta, rec, item_id, _display_name_or_none(payload, "displayName")) \
        if str(payload.get("formula") or "").strip() else None
    try:
        saved = await asyncio.to_thread(
            RO.commit_value, tenant, application_id, snapshot, item_id, m["itemName"], payload.get("value"),
            current_user.name, formula=payload.get("formula"), tolerance_pct=payload.get("tolerancePct"),
            correction=out["correction"], display_name=display, owner=str(payload.get("owner") or ""),
            note=str(payload.get("note") or ""), original_name=m["itemName"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sync = await _sync_measures(tenant, application_id, run_id, snapshot, meta)
    return _with_measure_note({"version": saved["version"], "correction": out["correction"], "assessment": out,
                               **await _refresh_results(tenant, project_id, application_id, run_id, snapshot)}, sync)


@router.post("/retest")
async def retest(project_id: str, application_id: str, run_id: str,
                 current_user: CurrentUser = Depends(get_current_user),
                 x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Compare Spotfire, Power BI and the oracle again on the Power BI results that are stored for this run."""
    current_user.require("engineer")
    tenant, snapshot, _ = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    out = await _refresh_results(tenant, project_id, application_id, run_id, snapshot)
    if not out.get("recompared"):
        out["note"] = ("There are no Power BI results for this run yet. Power BI Desktop is still running the queries; "
                       "the comparison starts by itself when they arrive.")
    return out


# ------------------------------------------------------------------ upload + request pack
@router.post("/upload")
async def upload(project_id: str, application_id: str, run_id: str, payload: Dict[str, Any] = Body(...),
                 current_user: CurrentUser = Depends(get_current_user),
                 x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Body: {filename, contentBase64 | pasted, sheet?, mapping?, aliases?, commit?, document?, owner?}.
    Without commit the answer is only the matched / unmatched report; with commit the matched rows are stored."""
    current_user.require("engineer" if payload.get("commit") else "reader")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    try:
        raw = base64.b64decode(payload["contentBase64"], validate=True) if payload.get("contentBase64") else None
        table = IO.read_table(raw, payload.get("filename") or "", payload.get("pasted"), payload.get("sheet"))
        mapping = payload.get("mapping") or IO.suggest_mapping(table["columns"])
        tables, index = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
        targets = IO.plan_targets(meta["plan"], tables, settings=load_settings())
        ratio = {}
        from app.powerbi.translator import evaluate_source
        for m in meta["plan"]["measures"]:
            v = evaluate_source(m["expression"], tables[m["table"]], m["table"], index)
            ratio[m["itemId"]] = v is not None and abs(v) <= 1.5
        report = IO.analyze(table["rows"], mapping, targets, payload.get("aliases"), ratio)
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc
    out = {"columns": table["columns"], "sheets": table["sheets"], "sheet": table["sheet"],
           "truncated": table["truncated"], "mapping": mapping, "targets": [{"itemId": t["itemId"], "name": t["itemName"]}
                                                                             for t in targets], **report, "stored": False}
    if payload.get("commit"):
        by_item: Dict[str, list] = {}
        for r in report["matched"]:
            by_item.setdefault(r["itemId"], []).append(
                {"slice": r["slice"], "value": r["value"], "tolerance_pct": r["tolerance_pct"], "row": r["row"]})
        prov = {"source_type": "upload" if raw else "pasted", "document": payload.get("filename") or "pasted table",
                "owner": str(payload.get("owner") or current_user.name), "date": payload.get("documentDate")}
        version = None
        for iid, refs in by_item.items():
            name = next(t["itemName"] for t in targets if t["itemId"] == iid)
            try:
                rec = await asyncio.to_thread(RO.set_references, tenant, application_id, snapshot, iid, name, refs,
                                              current_user.name, prov, str(payload.get("owner") or ""))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            version = rec["version"]
        out.update(stored=True, version=version, kpisStored=len(by_item),
                   **await _refresh_results(tenant, project_id, application_id, run_id, snapshot))
    return out


@router.get("/request-pack")
async def request_pack(project_id: str, application_id: str, run_id: str,
                       current_user: CurrentUser = Depends(get_current_user),
                       x_tenant_id: Optional[str] = Header(default=None)) -> Response:
    current_user.require("reader")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id)
    tables, _ = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
    targets = IO.plan_targets(meta["plan"], tables, settings=load_settings())
    data = IO.request_pack_xlsx(targets, application_id)
    return Response(content=data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="assurebi-reference-request.xlsx"'})


# ------------------------------------------------------------------ defects
@router.post("/defects/{item_id}")
async def defect_decision(project_id: str, application_id: str, run_id: str, item_id: str,
                          payload: Dict[str, Any] = Body(...),
                          current_user: CurrentUser = Depends(get_current_user),
                          x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    tenant, snapshot, meta = await _ctx(project_id, application_id, run_id, current_user, x_tenant_id, need_plan=False)
    m = next((x for x in meta["plan"]["measures"] if x["itemId"] == item_id), None) if meta else None
    if payload.get("correctedFormula") and meta and m:
        tables, index = await asyncio.to_thread(_tables, tenant, application_id, snapshot, meta)
        chk = RO.check_formula(str(payload["correctedFormula"]), tables[m["table"]], m["table"], index)
        if not chk["supported"]:
            raise HTTPException(422, f"Not supported: {chk['reason']}")
        problem = _correction_problem(RO.load_raw(tenant, application_id, snapshot), item_id, m,
                                      str(payload["correctedFormula"]), chk.get("total"))
        if problem:
            raise HTTPException(422, problem)
        try:        # it must also be possible to build it as a Power BI measure of the same table
            tr = translate(str(payload["correctedFormula"]), tables, index)
        except Unsupported as exc:
            raise HTTPException(422, f"Not supported as a Power BI measure: {exc}") from exc
        if tr.table != m["table"]:
            raise HTTPException(422, f"The formula uses table '{tr.table}' but this KPI lives in '{m['table']}'.")
    kpi_name = _validate_display_name(meta, RO.load_raw(tenant, application_id, snapshot), item_id,
                                      _display_name_or_none(payload, "kpiName"))
    try:
        rec = await asyncio.to_thread(RO.decide_defect, tenant, application_id, snapshot, item_id,
                                      payload.get("decision"), current_user.name, payload.get("note") or "",
                                      payload.get("correctedFormula"), kpi_name=kpi_name,
                                      original_name=(m or {}).get("itemName"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sync = await _sync_measures(tenant, application_id, run_id, snapshot, meta)
    return _with_measure_note({"defect": rec["defects"][item_id], "version": rec["version"],
                               **await _refresh_results(tenant, project_id, application_id, run_id, snapshot)}, sync)


# ------------------------------------------------------------------ results (server-side paging)
def _note(notes: str, key: str) -> Optional[str]:
    m = re.search(rf"\| {key}=([^|]+?)(?= \||$)", notes or "")
    return m.group(1).strip() if m else None


@router.get("/results")
async def results(project_id: str, application_id: str, run_id: str,
                  status: Optional[str] = Query(default=None), evidence: Optional[str] = Query(default=None),
                  item: Optional[str] = Query(default=None), q: Optional[str] = Query(default=None),
                  page: int = Query(default=1, ge=1), page_size: int = Query(default=50, ge=1, le=200),
                  current_user: CurrentUser = Depends(get_current_user),
                  x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Summary first (counts by evidence, status, defects), then one page of rows with failures first."""
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    rec = RO.load_raw(tenant, application_id, snapshot)
    current_version = (rec or {}).get("version")
    # KPIs that carry a business display name: item id -> (original name, name to show)
    renames = {iid: (k.get("name"), k["display_name"]) for iid, k in ((rec or {}).get("kpis") or {}).items()
               if k.get("display_name") and k.get("name")}

    def run() -> Dict[str, Any]:
        T = ValidationMetricRecord
        with SessionLocal() as s:
            set_tenant_context(s, tenant)
            base = [T.run_id == run_id]
            by_status = dict(s.execute(select(T.status, func.count()).where(*base).group_by(T.status)).all())
            ev_counts = {}
            for key in (*V.EVIDENCE_LABEL,):
                ev_counts[key] = s.execute(select(func.count()).where(*base, T.notes.like(f"%| evidence={key}%"))).scalar() or 0
            defects = s.execute(select(func.count()).where(*base, T.notes.like("%| defect=%"))).scalar() or 0
            filt = list(base)
            if status:
                filt.append(T.status == status.upper())
            if evidence:
                filt.append(T.notes.like(f"%| evidence={evidence.upper()}%"))
            if item:
                filt.append(T.evidence_id == item)
            if q:
                filt.append(T.metric_name.ilike(f"%{q}%"))
            total = s.execute(select(func.count()).where(*filt)).scalar() or 0
            order = case((T.status == "FAIL", 0), (T.notes.like("%| defect=%"), 1), (T.status == "BLOCKED", 2),
                         (T.status == "INCONCLUSIVE", 3), else_=4)
            rows = s.execute(select(T).where(*filt).order_by(order, T.evidence_id, T.metric_name)
                             .offset((page - 1) * page_size).limit(page_size)).scalars().all()
        out_rows = []
        for r in rows:
            notes = r.notes or ""
            ev = _note(notes, "evidence")
            ov = _note(notes, "oracle_v")
            shown_name = r.metric_name
            rn = renames.get(r.evidence_id)
            if rn and rn[0] and rn[0] in shown_name:
                shown_name = shown_name.replace(rn[0], rn[1], 1)
            out_rows.append({
                "id": r.id, "item": r.evidence_id, "name": shown_name, "context": r.slice_context,
                "spotfire": r.source_value, "powerbi": r.target_value, "status": r.status,
                "difference": _note(notes, "diff") or (
                    None if r.status == "PASS" else f"Differs by {r.absolute_diff:g} ({r.relative_diff_pct:.2f}%)"),
                "evidence": ev, "evidenceLabel": V.EVIDENCE_LABEL.get(ev or "", None),
                "defectState": _note(notes, "defect"), "decision": _note(notes, "decision"),
                "oracleVersion": ov, "stale": bool(ov and current_version and RO.is_stale(ov, current_version)),
                "reason": notes.split(" | ")[0]})
        return {"summary": {"total": sum(by_status.values()), "byStatus": by_status, "byEvidence": ev_counts,
                            "defects": defects, "failures": by_status.get("FAIL", 0)},
                "page": page, "pageSize": page_size, "matching": total, "rows": out_rows}

    return await asyncio.to_thread(run)


# ------------------------------------------------------------------ sign-off
@router.get("/signoff")
async def signoff(project_id: str, application_id: str, run_id: str,
                  current_user: CurrentUser = Depends(get_current_user),
                  x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    rec = RO.load_raw(tenant, application_id, snapshot)
    journeys = store.read_json(run_id, "journey_result.source.json") or {}
    rule_fail = int((journeys.get("verdict") or {}).get("rule_failures", 0))
    failed = int((journeys.get("verdict") or {}).get("failed_steps", 0))

    def counts() -> int:
        with SessionLocal() as s:
            set_tenant_context(s, tenant)
            run = s.get(RunRecord, run_id)
            return int(getattr(run, "failed_metrics", 0) or 0)

    failed += await asyncio.to_thread(counts)
    return RO.signoff_blockers(rec, failed_count=failed, rule_failures=rule_fail)


@router.get("/journey-rules")
async def journey_rules_view(project_id: str, application_id: str, run_id: str,
                             current_user: CurrentUser = Depends(get_current_user),
                             x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Consistency-rule results of the last journey replay (the journeys list endpoint does not carry them)."""
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    res = store.read_json(run_id, "journey_result.source.json") or {}
    return {"rules": res.get("rules") or [], "oracle_version": res.get("oracle_version")}