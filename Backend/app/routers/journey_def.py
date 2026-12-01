"""Journey definitions: list/save/reset the journeys a role performs, plus JSON import/export."""
import asyncio
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from fastapi.responses import Response
from sqlalchemy import select

from app.auth import CurrentUser, get_current_user
from app.db import SessionLocal
from app.db_models import RunRecord
from app.desktop import journey_apply as JA
from app.desktop import journey_def as JD
from app.desktop.plan import build_defined_journeys, build_plan
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.rls import set_tenant_context
from app.tenant import DEFAULT_TENANT_ID

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}/runs/{run_id}/journey-definitions",
                   tags=["journey-definitions"])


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


async def _model(tenant: str, application_id: str, snapshot_id: Optional[str]):
    """(plan, tables) of the workbook: which tables, columns, values and calculations a journey can use."""
    if not snapshot_id:
        raise HTTPException(409, "This run has no workbook snapshot.")
    from app.services.pipeline_engine import _load_classifications
    classified = await _load_classifications(tenant, application_id, snapshot_id)

    def work():
        settings = load_settings()
        items = [i for i, _, _ in classified if i.type in ("table", "calculation")]
        names = [i.name for i in items if i.type == "table"]
        src = load_source_tables(settings, tenant, application_id, snapshot_id, names)
        plan, _ = build_plan(settings, items, src)
        return plan, src.tables

    try:
        return await asyncio.to_thread(work)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


def _dxp_filters(tenant_id: str, application_id: str, snapshot_id: Optional[str]) -> dict:
    """The filters defined in the stored Spotfire file (empty with a note when it cannot be read)."""
    if not snapshot_id:
        return {"filters": [], "notes": ["This run has no stored Spotfire file."]}
    try:
        from app.powerbi.dxp_filters import parse_filters
        from app.powerbi.source_data import _store_path
        path = _store_path(load_settings(), tenant_id, application_id, snapshot_id)
        if not path.exists():
            return {"filters": [], "notes": ["The Spotfire file was not stored for this snapshot."]}
        return parse_filters(path.read_bytes())
    except Exception as exc:  # noqa: BLE001  (a file we cannot read only means we propose journeys from the data)
        return {"filters": [], "notes": [f"The Spotfire filters could not be read: {exc}"]}


@router.get("")
async def get_definitions(project_id: str, application_id: str, run_id: str,
                          current_user: CurrentUser = Depends(get_current_user),
                          x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot_id = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    plan, tables = await _model(tenant, application_id, snapshot_id)
    saved = await asyncio.to_thread(JD.load, tenant, application_id)
    proposal, notes, journeys = "saved", [], saved
    if not saved:
        dxp = await asyncio.to_thread(_dxp_filters, tenant, application_id, snapshot_id)
        from_dxp, notes = JD.from_dxp_filters(dxp, tables, plan["measures"]) if dxp.get("filters") else ([], dxp.get("notes", []))
        if from_dxp:
            proposal, journeys = "dxp", from_dxp
        else:
            proposal, journeys = "auto", JD.from_plan_journeys(plan["journeys"])
            notes = notes + ["No usable Spotfire filters were found, so the journeys are proposed from the data."]
    return {"saved": bool(saved), "proposal": proposal, "proposalNotes": notes,
            "journeys": journeys,
            "catalog": JD.catalog(tables, plan["measures"])}


@router.post("")
async def save_definitions(project_id: str, application_id: str, run_id: str,
                           payload: Dict[str, Any] = Body(...),
                           current_user: CurrentUser = Depends(get_current_user),
                           x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    tenant = _tenant(current_user, x_tenant_id)
    snapshot_id = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
    plan, tables = await _model(tenant, application_id, snapshot_id)
    try:
        clean = JD.normalise(payload.get("journeys"))
        built = build_defined_journeys(clean, tables, plan["measures"])      # checks columns/values/measures
        applied = await asyncio.to_thread(JA.apply_to_run, tenant, application_id, run_id, snapshot_id, clean,
                                          tables, current_user.name, plan["measures"])
        await asyncio.to_thread(JD.save, tenant, application_id, clean, current_user.name)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if applied.get("applied"):
        note = ("Saved. The Spotfire script was written to the backend outbox folder, and Power BI Desktop will run "
                "these steps automatically (your watcher picks the run up). The comparison appears on this page "
                "when it is done.")
    else:
        note = "Saved. These journeys are used when this run is built."
    empty = [f"{j['name']}, step {s['step_number']}: no source rows match these filters, so the calculations will be blank."
             for j in built for s in j["steps"] if s.get("rows") == 0]
    return {"saved": True, "journeys": len(built), "steps": sum(len(j["steps"]) for j in built),
            "queued": bool(applied.get("applied")), "note": note, "warnings": empty}


@router.delete("")
async def reset_definitions(project_id: str, application_id: str, run_id: str,
                            current_user: CurrentUser = Depends(get_current_user),
                            x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    return {"reset": await asyncio.to_thread(JD.clear, _tenant(current_user, x_tenant_id), application_id)}


@router.post("/export")
async def export_definitions(project_id: str, application_id: str, run_id: str,
                             payload: Dict[str, Any] = Body(...),
                             current_user: CurrentUser = Depends(get_current_user)) -> Response:
    """JSON file of the journeys currently in the form (saved or not)."""
    current_user.require("reader")
    try:
        doc = JD.export_json(JD.normalise(payload.get("journeys")), application_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(json.dumps(doc, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="journeys_{application_id}.json"'})


@router.post("/import")
async def import_definitions(project_id: str, application_id: str, run_id: str,
                             payload: Any = Body(...),
                             current_user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    """Convert an imported JSON file to form rows. Nothing is saved until the person presses Save."""
    current_user.require("reader")
    try:
        return {"journeys": JD.from_ops(payload)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/status")
async def definitions_status(project_id: str, application_id: str, run_id: str) -> Dict[str, Any]:
    """What Stage 6 shows: nothing until journeys are defined, then 'waiting for Power BI', then the comparison."""
    return await asyncio.to_thread(JA.status, run_id)