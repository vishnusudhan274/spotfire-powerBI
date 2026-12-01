"""Tableau Desktop dashboard extension: serves the extension and tells it which run to measure.

  GET  /v1/tableau-extension/manifest.trex      download once; Extension object > Access Local Extensions
  GET  /v1/tableau-extension/index.html | runner.js | lib/...   the extension page (same origin as the API)
  GET  /v1/tableau-extension/pending            {"run_id": ...|null}  newest Tableau run waiting to be measured
  POST /v1/tableau-extension/runs/{id}/claim    the extension takes the run (no second window repeats it)
  POST /v1/tableau-extension/runs/{id}/finish   {"ok": bool, "message": str}  (failures are not retried in a loop)
  POST /v1/tableau-extension/runs/{id}/measure  a person asks for the journeys to be measured again
  GET  /v1/tableau-extension/runs/{id}/status   waiting | requested | claimed | done | failed | measured

Every call except the static files needs the demo role header (engineer). Results are uploaded with the
normal results endpoint, so the compare/replay stages see them exactly like any other results file.
"""
import asyncio
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.auth import CurrentUser, get_current_user
from app.desktop import tableau_queue as TQ

router = APIRouter(prefix="/v1/tableau-extension", tags=["tableau-extension"])
ASSETS = Path(__file__).resolve().parent.parent / "desktop" / "tableau_extension"

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest manifest-version="0.1" xmlns="http://www.tableau.com/xml/extension_manifest">
  <dashboard-extension id="com.assurebi.validation" extension-version="0.2.0">
    <default-locale>en_US</default-locale>
    <name resource-id="name"/>
    <description>Runs AssureBI journey steps in Tableau and reports the KPI values.</description>
    <author name="AssureBI" email="noreply@assurebi.local" organization="AssureBI" website="{base}"/>
    <min-api-version>1.10</min-api-version>
    <source-location>
      <url>{base}/v1/tableau-extension/index.html</url>
    </source-location>
    <icon/>
    <permissions/>
  </dashboard-extension>
  <resources>
    <resource id="name">
      <text locale="en_US">AssureBI Validation</text>
    </resource>
  </resources>
</manifest>
"""


class Finish(BaseModel):
    ok: bool
    message: str = ""


@router.get("/manifest.trex")
async def manifest(request: Request):
    base = str(request.base_url).rstrip("/")
    return Response(MANIFEST.format(base=base), media_type="application/xml",
                    headers={"Content-Disposition": 'attachment; filename="AssureBI_Validation.trex"'})


@router.get("/pending")
async def pending(user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    user.require("engineer")
    return {"run_id": await asyncio.to_thread(TQ.pending_run)}


def _guard(fn, *a):
    try:
        return fn(*a)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/runs/{run_id}/claim")
async def claim(run_id: str, user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    user.require("engineer")
    return await asyncio.to_thread(_guard, TQ.claim, run_id)


@router.post("/runs/{run_id}/finish")
async def finish(run_id: str, body: Finish, user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    user.require("engineer")
    return await asyncio.to_thread(TQ.finish, run_id, body.ok, body.message)


@router.post("/runs/{run_id}/measure")
async def measure_again(run_id: str, user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    user.require("engineer")
    return await asyncio.to_thread(_guard, TQ.reset, run_id)


@router.get("/runs/{run_id}/status")
async def status(run_id: str, user: CurrentUser = Depends(get_current_user)) -> Dict[str, Any]:
    user.require("engineer")
    return await asyncio.to_thread(TQ.status, run_id)


@router.get("/{name:path}")
async def asset(name: str):
    allowed = {"index.html": "text/html", "runner.js": "application/javascript",
               "lib/tableau.extensions.1.latest.min.js": "application/javascript",
               "lib/NOTICE.txt": "text/plain"}
    if name not in allowed:
        raise HTTPException(404, "Not found")
    return FileResponse(ASSETS / name, media_type=allowed[name], headers={"Cache-Control": "no-store"})
