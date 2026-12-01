"""Power BI Desktop (Approach A) endpoints.

  GET  /v1/desktop/status
  GET  /v1/desktop/pending                        runs built and waiting for Desktop (used by watch_assurebi.ps1)
  GET  /v1/desktop/runs/{run_id}                  state of this run's Desktop validation
  GET  /v1/desktop/runs/{run_id}/package          download the PBIP zip
  POST /v1/desktop/runs/{run_id}/results          agent upload (X-Agent-Token)
  POST /v1/desktop/runs/{run_id}/results/manual   upload powerbi_results.json from the UI (user role)
  POST /v1/desktop/runs/{run_id}/recompare        re-run compare + replay on the stored results
  GET  /v1/desktop/runs/{run_id}/spotfire/script      download the Spotfire journey script (.py, runs in Spotfire Analyst)
  POST /v1/desktop/runs/{run_id}/spotfire/results     upload the results package the script wrote (.zip, or the bare .json)
  GET  /v1/desktop/runs/{run_id}/spotfire/screens/{name}  a screenshot from the uploaded package
  GET  /v1/desktop/runs/{run_id}/spotfire/status      inbox folder, results found, values read, problems
  POST /v1/desktop/runs/{run_id}/spotfire/compare     compare the journeys now using the results in the inbox
  POST /v1/desktop/runs/{run_id}/spotfire/prepare     (called silently by Stage 6) make sure the script is in the outbox folder
"""
import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import select

from app.auth import CurrentUser, get_current_user
from app.db import SessionLocal
from app.db_models import RunRecord
from app.desktop import results as R
from app.desktop import settings as S
from app.desktop import spotfire_sheet as SS
from app.desktop import spotfire_watch as SW
from app.desktop import stages, store
from app.rls import set_tenant_context
from app.services.pipeline_orchestrator import execute_pipeline
from app.tenant import DEFAULT_TENANT_ID

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/desktop", tags=["desktop"])


def _tenant(x_tenant_id: Optional[str]) -> str:
    return x_tenant_id or DEFAULT_TENANT_ID


def _run(tenant_id: str, run_id: str) -> Dict[str, str]:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        run = s.execute(select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.id == run_id)).scalars().first()
        if run is None:
            raise HTTPException(404, "Run not found.")
        return {"project_id": run.project_id, "application_id": run.application_id,
                "snapshot_id": run.snapshot_id}


@router.get("/status")
async def desktop_status() -> Dict[str, Any]:
    return {"enabled": S.enabled(), "publicUrl": S.public_url(), "visuals": S.include_visuals()}


@router.get("/pending")
async def pending_runs(max_age_hours: float = 6.0,
                       x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Runs whose package is built but whose Desktop results have not arrived yet (newest last).

    Only recent packages are listed so old, abandoned runs are never picked up by the watcher.
    """
    tenant = _tenant(x_tenant_id)
    base = S.runs_dir()
    found = []
    if base.is_dir():
        for d in base.iterdir():
            pkg, meta = d / "package.zip", d / "meta.json"
            if not d.is_dir() or not (pkg.exists() and meta.exists() and (d / "plan.json").exists()):
                continue
            if (d / "results.json").exists() or time.time() - pkg.stat().st_mtime > max_age_hours * 3600:
                continue
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if m.get("tenantId") != tenant:
                continue
            try:
                rev = int((json.loads((d / "journeys_saved.json").read_text(encoding="utf-8"))
                           if (d / "journeys_saved.json").exists() else {}).get("revision", 0))
            except (ValueError, OSError):
                rev = 0
            found.append((pkg.stat().st_mtime, {"runId": d.name, "tenantId": tenant,
                                               "modelName": m.get("modelName"), "revision": rev}))
    return {"runs": [r for _, r in sorted(found, key=lambda x: x[0])]}


@router.get("/runs/{run_id}")
async def run_state(run_id: str, x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    tenant = _tenant(x_tenant_id)
    await asyncio.to_thread(_run, tenant, run_id)
    res = store.read_json(run_id, "results.json")
    return {"runId": run_id, "packageBuilt": store.has_package(run_id),
            "packageUrl": f"/v1/desktop/runs/{run_id}/package" if store.has_package(run_id) else None,
            "resultsReceived": res is not None,
            "capturedAt": (res or {}).get("captured_at"),
            "queries": len((res or {}).get("queries", [])),
            "queriesOk": sum(1 for q in (res or {}).get("queries", []) if q.get("status") == "OK"),
            "refresh": (res or {}).get("refresh")}


@router.get("/runs/{run_id}/package")
async def download_package(run_id: str, x_tenant_id: Optional[str] = Header(default=None)):
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    if not store.has_package(run_id):
        raise HTTPException(404, "No Desktop package for this run. Run the pipeline up to Build first.")
    meta = store.read_json(run_id, "meta.json") or {}
    return FileResponse(store.package_path(run_id), media_type="application/zip",
                        filename=f"{meta.get('modelName', run_id)}-pbip.zip")


async def _ingest(tenant: str, run_id: str, payload: Dict[str, Any], background: BackgroundTasks) -> Dict[str, Any]:
    run = await asyncio.to_thread(_run, tenant, run_id)
    if not store.has_package(run_id):
        raise HTTPException(409, "No Desktop package exists for this run; build it first.")
    try:
        R.validate_payload(payload, run_id)
    except R.ResultsError as exc:
        raise HTTPException(422, str(exc)) from exc
    plan = store.read_json(run_id, "plan.json") or {}
    if store.read_json(run_id, "journeys_saved.json") and plan.get("journeySource") == "defined":
        want = {(j["id"], int(s["step_number"])) for j in plan.get("journeys", []) for s in j["steps"]}
        got = {(j.get("journey_id"), int(s.get("step_number", 0)))
               for j in payload.get("journeys", []) for s in j.get("steps", [])}
        if want != got:       # produced by an older package; the run was queued again with the saved journeys
            raise HTTPException(409, "These results were produced for older journey steps. The run was queued again "
                                     "with the saved journeys; the watcher will run them.")
    store.write_json(run_id, "results.json", payload)
    try:
        await asyncio.to_thread(stages.mark_results_received, tenant, run["application_id"], run_id, payload)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    background.add_task(execute_pipeline, tenant, run_id, "refresh")
    ok = sum(1 for q in payload["queries"] if q.get("status") == "OK")
    return {"accepted": True, "runId": run_id, "queries": len(payload["queries"]), "queriesOk": ok,
            "journeySteps": sum(len(j.get("steps", [])) for j in payload.get("journeys", [])),
            "summary": f"Received {ok}/{len(payload['queries'])} query results; continuing the run from Refresh."}


@router.post("/runs/{run_id}/results")
async def agent_results(run_id: str, background: BackgroundTasks, payload: Dict[str, Any] = Body(...),
                        x_agent_token: Optional[str] = Header(default=None),
                        x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    if not stages.verify_token(run_id, x_agent_token):
        raise HTTPException(401, "Invalid or missing agent token for this run.")
    return await _ingest(_tenant(x_tenant_id), run_id, payload, background)


@router.post("/runs/{run_id}/results/manual")
async def manual_results(run_id: str, background: BackgroundTasks, payload: Dict[str, Any] = Body(...),
                         current_user: CurrentUser = Depends(get_current_user),
                         x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    return await _ingest(_tenant(x_tenant_id), run_id, payload, background)


@router.post("/runs/{run_id}/recompare")
async def recompare(run_id: str, background: BackgroundTasks,
                    current_user: CurrentUser = Depends(get_current_user),
                    x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    tenant = _tenant(x_tenant_id)
    await asyncio.to_thread(_run, tenant, run_id)
    if not store.has_results(run_id):
        raise HTTPException(409, "No Desktop results uploaded for this run yet.")
    background.add_task(execute_pipeline, tenant, run_id, "refresh")
    return {"accepted": True, "runId": run_id}


@router.get("/runs/{run_id}/spotfire/script")
async def spotfire_script(run_id: str, regenerate: bool = False,
                          x_tenant_id: Optional[str] = Header(default=None)):
    run = await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    plan = store.read_json(run_id, "plan.json")
    if plan is None:
        raise HTTPException(409, "The plan for this run is not built yet; run the pipeline up to Build first.")
    if not SS.plan_rows(plan):
        raise HTTPException(409, "No journey steps are defined for this run yet.")
    if plan.get("sourcePlatform") == "tableau":
        raise HTTPException(409, "Tableau has no script. Download the results template from "
                                 f"/v1/desktop/runs/{run_id}/tableau/results-template instead.")
    path = SS.script_path(run_id)
    if regenerate or not path.exists():
        path = await asyncio.to_thread(SS.write_script, run_id, run["application_id"], plan)
    return FileResponse(path, filename=path.name, media_type="text/x-python")


@router.get("/runs/{run_id}/tableau/results-template")
async def tableau_results_template(run_id: str, x_tenant_id: Optional[str] = Header(default=None)):
    """Tableau equivalent of the Spotfire script: a results sheet to fill in from Tableau and upload."""
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    plan = store.read_json(run_id, "plan.json")
    if plan is None:
        raise HTTPException(409, "The plan for this run is not built yet; run the pipeline up to Build first.")
    if not SS.plan_rows(plan):
        raise HTTPException(409, "No journey steps are defined for this run yet.")
    from app.desktop import tableau_sheet as TS
    return Response(TS.template_bytes(run_id, plan), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="Tableau_Results_{run_id}.json"'})


@router.post("/runs/{run_id}/spotfire/results")
async def spotfire_results(run_id: str, request: Request,
                           current_user: CurrentUser = Depends(get_current_user),
                           x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Store the results package the Spotfire script wrote (values and screenshots) and compare with it."""
    current_user.require("engineer")
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    raw = await request.body()
    try:
        await asyncio.to_thread(SS.store_upload, run_id, raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _tableau_upload_received(run_id)
    return await SW.process_run(run_id)


def _tableau_upload_received(run_id: str) -> None:
    """A Tableau run's results file arrived (from the extension or by hand): it is no longer waiting."""
    try:
        from app.desktop import tableau_queue as TQ
        if TQ._is_tableau_with_steps(run_id):
            TQ.finish(run_id, True, "Results received")
    except Exception:                         # bookkeeping only: never fail the upload because of it
        log.warning("Could not update the Tableau measure state for %s", run_id, exc_info=True)


@router.get("/runs/{run_id}/spotfire/screens/{name}")
async def spotfire_screen(run_id: str, name: str, x_tenant_id: Optional[str] = Header(default=None)):
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    path = SS.screen_path(run_id, name)
    if path is None:
        raise HTTPException(404, "Screenshot not found.")
    return FileResponse(path, media_type="image/png")


@router.get("/runs/{run_id}/spotfire/status")
async def spotfire_status(run_id: str, x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    return await asyncio.to_thread(SW.inbox_status, run_id)


@router.post("/runs/{run_id}/spotfire/compare")
async def spotfire_compare(run_id: str, current_user: CurrentUser = Depends(get_current_user),
                           x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("engineer")
    await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    return await SW.process_run(run_id)


@router.post("/runs/{run_id}/spotfire/prepare")
async def spotfire_prepare(run_id: str, x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Demo helper, called silently when the Journey page opens (nothing is shown in the UI).

    Makes sure Spotfire_Journey_<run id>.py exists in the backend outbox folder. The results file the script
    writes is later uploaded in the UI or dropped into the inbox folder and picked up by the watcher.
    """
    run = await asyncio.to_thread(_run, _tenant(x_tenant_id), run_id)
    plan = store.read_json(run_id, "plan.json")
    if plan is None:
        return {"prepared": False, "reason": "The plan for this run is not built yet."}
    if plan.get("sourcePlatform") == "tableau":      # no script for Tableau; nothing to prepare
        return {"prepared": False, "reason": "Tableau has no script; use the results template."}
    path = SS.script_path(run_id)
    created = not path.exists()
    if created:
        path = await asyncio.to_thread(SS.write_script, run_id, run["application_id"], plan)
    steps = len(SS.plan_rows(plan))
    if created:
        log.info("Spotfire script ready (%s values): %s", steps, path.resolve())
    if steps == 0:
        log.warning("Run %s has no journey steps (no translatable measures); the script is empty.", run_id)
    return {"prepared": True, "created": created, "file": str(path.resolve()), "steps": steps}