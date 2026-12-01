from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import datetime, timezone
from time import monotonic

from sqlalchemy import func, select

from app.db import SessionLocal
from app.db_models import RunEventRecord, RunRecord, StageRecord
from app.rls import set_tenant_context
from app.services.assessment_service import generate_assessment
from app.services.inventory_service import get_current_inventory_objects
from app.services.pipeline_engine import (
    compute_certification_gates_for_run,
    detect_discrepancies_for_run,
    generate_journeys_for_run,
    generate_mapping_plan,
    generate_validation_metrics_for_run,
    triage_repairs_for_run,
)
from app.services.target_model_service import generate_target_model

logger = logging.getLogger(__name__)

STAGES = (
    ("discover", "Discover"),
    ("assess", "Assess"),
    ("generate", "Generate"),
    ("build", "Build"),
    ("refresh", "Refresh"),
    ("compare", "Compare"),
    ("replay", "Replay"),
    ("detect", "Detect"),
    ("repair", "Repair"),
    ("retest", "Retest"),
    ("certify", "Certify"),
)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- persistence
def _record_event(tenant_id, run_id, stage, level, message) -> None:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        seq = (s.scalar(select(func.max(RunEventRecord.seq)).where(
            RunEventRecord.tenant_id == tenant_id,
            RunEventRecord.run_id == run_id)) or 0) + 1
        s.add(RunEventRecord(tenant_id=tenant_id, run_id=run_id, seq=seq,
                             timestamp=_timestamp(), level=level,
                             stage=f"/{stage}", message=message))
        s.commit()


def _get_run_status(tenant_id, run_id) -> str | None:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        return s.scalar(select(RunRecord.status).where(
            RunRecord.tenant_id == tenant_id, RunRecord.id == run_id))


def _load_run(tenant_id, run_id) -> dict:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        run = s.scalar(select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.id == run_id))
        if run is None:
            raise RuntimeError(f"Run {run_id} not found")
        return {"project_id": run.project_id,
                "application_id": run.application_id,
                "snapshot_id": run.snapshot_id}


def _set_stage(tenant_id, run_id, stage_key, status, summary=None, duration=None) -> None:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        st = s.scalar(select(StageRecord).where(
            StageRecord.tenant_id == tenant_id, StageRecord.run_id == run_id,
            StageRecord.stage_key == stage_key))
        if st:
            st.status = status
            if summary is not None:
                st.summary = summary
            if duration is not None:
                st.duration_seconds = duration
        run = s.scalar(select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.id == run_id))
        if run and status == "RUNNING":
            run.current_stage = stage_key
        s.commit()


def _set_run_status(tenant_id, run_id, status) -> None:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        run = s.scalar(select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.id == run_id))
        if run and run.status != "CANCELLED":  # never overwrite an operator cancel
            run.status = status
        s.commit()


# ------------------------------------------------------------- service calls
async def _call(fn, **candidates):
    """Call a service function with only the arguments it accepts."""
    params = inspect.signature(fn).parameters
    accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {k: v for k, v in candidates.items() if accepts_var_kw or k in params}
    missing = [n for n, p in params.items()
               if p.default is inspect.Parameter.empty
               and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                              inspect.Parameter.KEYWORD_ONLY)
               and n not in kwargs]
    if missing:
        raise RuntimeError(f"{fn.__name__} needs parameters I cannot supply: {missing}")
    if inspect.iscoroutinefunction(fn):
        return await fn(**kwargs)
    result = await asyncio.to_thread(fn, **kwargs)
    return await result if inspect.isawaitable(result) else result


def _summary(result, default: str) -> str:
    if isinstance(result, dict):
        for key in ("summary", "message"):
            if result.get(key):
                return str(result[key])[:500]
    if isinstance(result, (list, tuple)):
        return f"{default} ({len(result)} items)."
    return default


# ------------------------------------------------------------------ dispatch
async def _run_stage_operation(stage_key, tenant_id, run_id, project_id,
                               application_id, snapshot_id):
    """Returns (status, summary). Status: COMPLETED / FAILED / BLOCKED."""
    from app.desktop import stages as desktop_stages

    # Power BI Desktop target (build, refresh, compare, replay, retest)
    if desktop_stages.handles(stage_key):
        return await desktop_stages.run_stage(
            stage_key, tenant_id, run_id, project_id, application_id, snapshot_id)

    ctx = dict(tenant_id=tenant_id, run_id=run_id, project_id=project_id,
               application_id=application_id, snapshot_id=snapshot_id)

    if stage_key == "discover":
        r = await _call(get_current_inventory_objects, **ctx)
        return "COMPLETED", _summary(r, "Inventory loaded")
    if stage_key == "assess":
        r = await _call(generate_assessment, **ctx)
        return "COMPLETED", _summary(r, "Assessment generated")
    if stage_key == "generate":
        r1 = await _call(generate_mapping_plan, **ctx)
        r2 = await _call(generate_target_model, **ctx)
        return "COMPLETED", _summary(r2, _summary(r1, "Mapping plan and target model generated"))
    if stage_key in ("compare", "retest"):
        r = await _call(generate_validation_metrics_for_run, **ctx)
        return "COMPLETED", _summary(r, "Validation metrics generated")
    if stage_key == "replay":
        r = await _call(generate_journeys_for_run, **ctx)
        return "COMPLETED", _summary(r, "Journeys generated")
    if stage_key == "detect":
        r = await _call(detect_discrepancies_for_run, **ctx)
        return "COMPLETED", _summary(r, "Discrepancies detected")
    if stage_key == "repair":
        r = await _call(triage_repairs_for_run, **ctx)
        return "COMPLETED", _summary(r, "Repairs triaged")
    if stage_key == "certify":
        r = await _call(compute_certification_gates_for_run, **ctx)
        return "COMPLETED", _summary(r, "Certification gates computed")

    # build / refresh only exist for a real Power BI target
    return "BLOCKED", (f"'{stage_key}' needs ASSUREBI_TARGET_MODE=DESKTOP; it was not run.")


# ------------------------------------------------------------------ pipeline
async def execute_pipeline(tenant_id: str, run_id: str, from_stage: str | None = None) -> None:
    """Run the pipeline. from_stage resumes a run paused at that stage (Desktop mode: after results arrive)."""
    try:
        ctx = await asyncio.to_thread(_load_run, tenant_id, run_id)
    except Exception:
        logger.exception("Cannot start pipeline for %s", run_id)
        return

    final = "COMPLETED"
    if from_stage:
        if from_stage not in {k for k, _ in STAGES}:
            logger.error("Unknown from_stage %s", from_stage)
            return
        await asyncio.to_thread(_set_run_status, tenant_id, run_id, "RUNNING")
    started = from_stage is None
    for stage_key, stage_name in STAGES:
        if not started:
            if stage_key != from_stage:
                continue
            started = True
        if await asyncio.to_thread(_get_run_status, tenant_id, run_id) == "CANCELLED":
            logger.info("Run %s cancelled before %s", run_id, stage_key)
            return

        await asyncio.to_thread(_set_stage, tenant_id, run_id, stage_key,
                                "RUNNING", f"{stage_name} in progress.")
        await asyncio.to_thread(_record_event, tenant_id, run_id, stage_key,
                                "INFO", f"{stage_name} started.")
        t0 = monotonic()
        try:
            status, summary = await _run_stage_operation(
                stage_key, tenant_id, run_id, ctx["project_id"],
                ctx["application_id"], ctx["snapshot_id"])
        except Exception as exc:  # noqa: BLE001
            logger.exception("Stage %s crashed", stage_key)
            status, summary = "FAILED", f"{stage_name} failed: {str(exc)[:300]}"

        if await asyncio.to_thread(_get_run_status, tenant_id, run_id) == "CANCELLED":
            return

        await asyncio.to_thread(_set_stage, tenant_id, run_id, stage_key, status,
                                summary, int(monotonic() - t0))
        await asyncio.to_thread(_record_event, tenant_id, run_id, stage_key,
                                "INFO" if status == "COMPLETED" else "WARN" if status == "BLOCKED" else "ERROR",
                                summary)           # BLOCKED = waiting (e.g. for Power BI Desktop), not a failure

        if status != "COMPLETED":
            final = status
            break

    await asyncio.to_thread(_set_run_status, tenant_id, run_id, final)