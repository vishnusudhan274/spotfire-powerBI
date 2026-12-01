"""Journey Oracle: list the journey steps of a run, save the expected values, replay again."""
import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from sqlalchemy import select

from app.auth import CurrentUser, get_current_user
from app.db import SessionLocal
from app.db_models import RunRecord
from app.desktop import filters as FL
from app.desktop import journey_oracle as JO
from app.desktop import stages, store
from app.rls import set_tenant_context
from app.tenant import DEFAULT_TENANT_ID

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}/runs/{run_id}/journey-oracle",
                   tags=["journey-oracle"])


def _tenant(user: CurrentUser, x_tenant_id: Optional[str]) -> str:
    return x_tenant_id or getattr(user, "tenant_id", None) or DEFAULT_TENANT_ID


def _run_snapshot(tenant_id: str, project_id: str, application_id: str, run_id: str) -> Optional[str]:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        run = s.execute(select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.project_id == project_id,
            RunRecord.application_id == application_id, RunRecord.id == run_id)).scalars().first()
        if run is None:
            raise HTTPException(404, "Run not found.")
        return run.snapshot_id


def _spotfire_values(tenant_id: str, application_id: str, snapshot_id: Optional[str], meta: dict) -> Dict[Any, Any]:
    """What Spotfire shows for each journey step and metric (same expression on the filtered extracted rows).

    Used to pre-fill the review screen so the business only confirms or corrects. Best effort: if the source rows
    cannot be loaded the form simply shows no value and the reviewer types it.
    """
    out: Dict[Any, Any] = {}
    try:
        from app.desktop.plan import source_step_values
        from app.desktop.settings import load_settings
        from app.powerbi.source_data import load_source_tables
        from app.powerbi.translator import build_column_index
        plan = meta.get("plan") or {}
        src = load_source_tables(load_settings(), tenant_id, application_id, snapshot_id,
                                 list(meta.get("rowCounts") or []))
        index = build_column_index(src.tables)
        for j in plan.get("journeys", []):
            for s in j["steps"]:
                out[(j["id"], s["step_number"])] = source_step_values(j, s, src.tables, index)
    except Exception:  # noqa: BLE001
        return {}
    return out


@router.get("")
async def journey_form(project_id: str, application_id: str, run_id: str,
                       current_user: CurrentUser = Depends(get_current_user),
                       x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """The journey steps and metrics the form asks about, with any values saved earlier."""
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot_id = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    meta = await asyncio.to_thread(stages.load_meta, tenant, application_id, run_id)
    if not meta:
        return {"ready": False, "snapshotId": snapshot_id, "journeys": [],
                "reason": "The Power BI Desktop package has not been built for this run yet."}

    rec = JO.load_record(tenant, application_id, snapshot_id) or {}
    saved = {JO.entry_key(e["journey_id"], e["step_number"], e["metric_id"]): e
             for e in rec.get("entries", [])}

    spotfire = await asyncio.to_thread(_spotfire_values, tenant, application_id, snapshot_id, meta)
    journeys = []
    for j in (meta.get("plan") or {}).get("journeys", []):
        steps = []
        for s in j["steps"]:
            metrics = []
            for m in s["measures"]:
                e = saved.get(JO.entry_key(j["id"], s["step_number"], m["metric_id"]), {})
                metrics.append({
                    "spotfire": (spotfire.get((j["id"], s["step_number"])) or {}).get(m["metric_id"]),
                    "metricId": m["metric_id"], "measure": m["measure"], "expression": m.get("expression", ""),
                    "expected": e.get("expected_value", ""), "tolerancePct": e.get("tolerance_pct", ""),
                    "approvalStatus": e.get("approval_status", "APPROVED"), "kpiId": e.get("kpi_id", ""),
                    "businessMeaning": e.get("business_meaning", ""), "owner": e.get("owner", ""),
                    "unit": e.get("unit", "")})
            steps.append({"stepNumber": s["step_number"], "label": s["requested_action"],
                          "filters": [{"column": f["col"], "value": FL.value_text(f)} for f in s["filters"]],
                          "metrics": metrics})
        journeys.append({"id": j["id"], "name": j["name"], "table": j["table"], "steps": steps})
    plan = meta.get("plan") or {}
    blocked = [{"name": b.get("itemName"), "kind": b.get("kind"), "reason": b.get("reason"),
                "expression": b.get("expression")} for b in plan.get("blocked", [])]
    return {"ready": True, "snapshotId": snapshot_id, "version": rec.get("version"), "journeys": journeys,
            "measureCount": len(plan.get("measures", [])), "blocked": blocked}


@router.post("")
async def save_journey_oracle(project_id: str, application_id: str, run_id: str,
                              payload: Dict[str, Any] = Body(...),
                              current_user: CurrentUser = Depends(get_current_user),
                              x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot_id = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    if not snapshot_id:
        raise HTTPException(409, "This run has no workbook snapshot.")
    try:
        saved = await asyncio.to_thread(JO.save, tenant, application_id, snapshot_id,
                                        payload.get("entries"), current_user.name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result: Dict[str, Any] = {**saved, "replayed": False}

    if not store.has_results(run_id):
        result["note"] = ("Saved. The journeys will be compared once the Power BI Desktop agent has uploaded "
                          "its results.")
        return result
    status, summary = await stages._replay(tenant, project_id, application_id, run_id, snapshot_id)
    result.update(replayed=True, status=status, summary=summary)
    return result