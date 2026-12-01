"""Business Oracle: save the form values for a snapshot, optionally re-compare a run now."""
import asyncio
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from sqlalchemy import select

from app.auth import CurrentUser, get_current_user
from app.db import SessionLocal
from app.db_models import RunRecord
from app.powerbi import oracle_store
from app.desktop import results as R
from app.desktop import stages
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import Unsupported, build_column_index
from app.rls import set_tenant_context
from app.tenant import DEFAULT_TENANT_ID

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}/oracle",
                   tags=["oracle"])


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


@router.post("")
async def save_oracle(project_id: str, application_id: str,
                      snapshot_id: str = Query(...), run_id: Optional[str] = Query(default=None),
                      payload: Dict[str, Any] = Body(...),
                      current_user: CurrentUser = Depends(get_current_user),
                      x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    # TODO production: change to "reviewer" (the business approver). The frontend currently
    # sends role "admin", which ranks below reviewer, so "engineer" is used for now.
    current_user.require("engineer")
    tenant = _tenant(current_user, x_tenant_id)
    if run_id:
        run_snap = await asyncio.to_thread(_run_snapshot, tenant, project_id, application_id, run_id)
        if run_snap and run_snap != snapshot_id:
            raise HTTPException(409, "The run belongs to a different workbook snapshot.")
    try:
        saved = oracle_store.save_oracle(tenant, application_id, snapshot_id, payload, current_user.name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result: Dict[str, Any] = {**saved, "recompared": False}

    if run_id:
        meta = await asyncio.to_thread(stages.load_meta, tenant, application_id, run_id)
        if not meta:
            result["note"] = "No Desktop model for this run yet; the next run will use the oracle."
        else:
            _, ometa = oracle_store.build_oracle_for_run(tenant, application_id, snapshot_id, meta["plan"])
            result.update(matched=ometa.get("matched", []), unmatched=ometa.get("unmatched", []),
                          notApproved=ometa.get("not_approved", []))
            status, summary = await stages.compare(tenant, application_id, run_id, snapshot_id, True)
            result.update(recompared=True, status=status, summary=summary)
    return result


@router.get("")
def oracle_status(project_id: str, application_id: str, snapshot_id: str = Query(...),
                  current_user: CurrentUser = Depends(get_current_user),
                  x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    current_user.require("reader")
    rec = oracle_store.load_record(_tenant(current_user, x_tenant_id), application_id, snapshot_id)
    if not rec:
        return {"present": False}
    return {"present": True, "version": rec["version"], "uploadedBy": rec["uploaded_by"],
            "uploadedAt": rec["uploaded_at"], "approvalRef": rec["approval_ref"],
            "selfApproved": sum(1 for d in rec["definitions"] if d.get("self_approved")),
            "definitions": rec["definitions"]}


def _targets_sync(tenant_id: str, application_id: str, snapshot_id: str, run_id: str, meta: dict) -> list:
    """Every value the parity table compares for this run, i.e. every place an Oracle value can go.

    One entry per planned query: the total / row count of each item, plus one entry per slice
    value (e.g. Quality=Good). `slice` uses the same label the Oracle store matches on.
    """
    settings = load_settings()
    plan = meta["plan"]
    src = load_source_tables(settings, tenant_id, application_id, snapshot_id, list(meta["rowCounts"]))
    index = build_column_index(src.tables)
    plan_by_item = {m["itemId"]: m for m in plan["measures"]}
    out: list = []
    for q in plan["queries"]:
        base = {"itemId": q["item_id"], "itemName": q["item_name"], "kind": q["kind"],
                "table": q["table"], "sliceCol": q.get("slice_col"),
                "expression": (plan_by_item.get(q["item_id"]) or {}).get("expression")}
        if q["kind"] != "measure_slice":
            out.append({**base, "slice": "Total", "sliceValue": None})
            continue
        if os.getenv("ASSUREBI_PARITY_SLICES", "0") != "1":
            continue                      # runs built before slices were dropped from Stage 5
        try:
            rows = R._source_rows(q, plan_by_item, src.tables, index)
        except (Unsupported, KeyError):
            continue                      # the parity table shows this one as "Source not evaluated"
        key = f"{q['table']}[{q['slice_col']}]"
        for row in rows:
            value = str(row.get(key))
            out.append({**base, "slice": f"{q['slice_col']}={value}", "sliceValue": value})
    return out


@router.get("/targets")
async def oracle_targets(project_id: str, application_id: str,
                         snapshot_id: str = Query(...), run_id: str = Query(...),
                         current_user: CurrentUser = Depends(get_current_user),
                         x_tenant_id: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """List every item + slice the run compares, so the Oracle form can ask for all of them."""
    current_user.require("reader")
    tenant = _tenant(current_user, x_tenant_id)
    meta = await asyncio.to_thread(stages.load_meta, tenant, application_id, run_id)
    if not meta:
        return {"present": False, "targets": []}
    targets = await asyncio.to_thread(_targets_sync, tenant, application_id, snapshot_id, run_id, meta)
    return {"present": True, "targets": targets}