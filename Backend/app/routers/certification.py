from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import CurrentUser, get_current_user
from app.db import SessionLocal, get_db
from app.db_models import CertificationGateRecord, RunRecord
from app.models import CertificationGate
from app.powerbi.config import BACKEND_ROOT
from app.rls import set_tenant_context
from app.tenant import DEFAULT_TENANT_ID

log = logging.getLogger(__name__)


router = APIRouter(
    prefix="/certification",
    tags=["Certification"],
)


def _datetime_to_string(value: Optional[datetime]) -> Optional[str]:
    """
    Convert a database datetime into the string format expected by
    the Pydantic API response model.
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.isoformat()

    return str(value)


def _to_schema(row: CertificationGateRecord) -> CertificationGate:
    """
    Convert the SQLAlchemy certification-gate record into the
    API response model.
    """
    return CertificationGate(
        id=row.id,
        name=row.name,
        code=row.code,
        description=row.description,
        isMandatory=row.is_mandatory,
        status=row.status,
        scorePct=row.score_pct,
        thresholdPct=row.threshold_pct,
        owner=row.owner,
        signedOffBy=row.signed_off_by,
        signedOffAt=_datetime_to_string(row.signed_off_at),
        failureReason=row.failure_reason,
        evidenceRef=row.evidence_ref,
    )


def get_certification_gates(
    application_id: str,
    run_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> list[CertificationGate]:
    """
    Return certification gates.

    When run_id is supplied, ONLY gates belonging to that run are
    returned. This prevents historical certification records from
    being mixed into the current run.

    The application-only fallback is retained for compatibility
    with older callers.
    """
    close_session = False

    if db is None:
        db = next(get_db())
        close_session = True

    try:
        stmt = select(CertificationGateRecord).where(
            CertificationGateRecord.application_id == application_id
        )

        if run_id:
            stmt = stmt.where(
                CertificationGateRecord.run_id == run_id
            )

        stmt = stmt.order_by(CertificationGateRecord.id)

        result = db.execute(stmt)
        rows = result.scalars().all()

        return [_to_schema(row) for row in rows]

    finally:
        if close_session:
            db.close()


def can_release(gates: list[CertificationGate]) -> bool:
    """
    Release is allowed only when every mandatory certification gate
    is explicitly PASS.
    """
    mandatory_gates = [
        gate for gate in gates
        if gate.isMandatory
    ]

    if not mandatory_gates:
        return False

    return all(
        gate.status == "PASS"
        for gate in mandatory_gates
    )


@router.get("/gates", response_model=list[CertificationGate])
def get_gates(
    application_id: str = Query(...),
    run_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> list[CertificationGate]:
    """
    Get certification gates for an application.

    If run_id is provided, only gates belonging to that specific
    run are returned.
    """
    return get_certification_gates(
        application_id=application_id,
        run_id=run_id,
        db=db,
    )


@router.get("/release-check")
def release_check(
    application_id: str = Query(...),
    run_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Determine whether the selected application/run is eligible
    for release.
    """
    gates = get_certification_gates(
        application_id=application_id,
        run_id=run_id,
        db=db,
    )

    mandatory_gates = [
        gate for gate in gates
        if gate.isMandatory
    ]

    return {
        "applicationId": application_id,
        "runId": run_id,
        "canRelease": can_release(gates),
        "mandatoryGateCount": len(mandatory_gates),
        "passedMandatoryGateCount": sum(
            1
            for gate in mandatory_gates
            if gate.status == "PASS"
        ),
    }


# ============================================================================
# v1 ROUTES USED BY THE FRONTEND (Stage 7)
#
#   GET  /v1/projects/{p}/apps/{a}/certification?run_id=...            gates + summary + release
#                                                                       (the gates are recalculated first)
#   POST /v1/projects/{p}/apps/{a}/certification/recompute?run_id=...  recalculate the gates now
#   POST /v1/projects/{p}/apps/{a}/certification/release?run_id=...   record the release approval
#
# Unlike the legacy routes above, these set the tenant context (so they work with
# PostgreSQL row-level security), check that the run belongs to the project and
# application in the URL, and never trust the browser for the release decision.
#
# The gates are a DERIVED view of the evidence (comparison, journeys, oracle decisions).
# They are recalculated whenever the evidence changes (see recompute_gates, which
# the Stage 5 run-oracle routes call) and every time Stage 7 is opened, so the page
# never shows a copy that is older than the evidence behind it.
# ============================================================================

v1_router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}/certification",
    tags=["Certification"],
)

GATE_ORDER = ["STRUCTURAL", "AUTOMATION", "COMPARE", "REPLAY", "DEPLOYMENT", "REFRESH"]

RELEASE_NOTE = (
    "Release approval recorded. No live Power BI publish was performed by this step; "
    "deployment must use the certified manifest."
)


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _release_path(tenant_id: str, run_id: str) -> Path:
    return BACKEND_ROOT / "release_store" / _safe(tenant_id) / f"{_safe(run_id)}.json"


def _read_release(tenant_id: str, run_id: str) -> Optional[dict]:
    p = _release_path(tenant_id, run_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _gate_dict(row: CertificationGateRecord) -> dict:
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "description": row.description,
        "isMandatory": bool(row.is_mandatory),
        "status": row.status,
        "scorePct": row.score_pct,
        "thresholdPct": row.threshold_pct,
        "owner": row.owner,
        "signedOffBy": row.signed_off_by,
        "signedOffAt": _datetime_to_string(row.signed_off_at),
        "failureReason": row.failure_reason,
        "evidenceRef": row.evidence_ref,
    }


def _gate_sort_key(g: dict) -> tuple:
    code = g["code"]
    return (GATE_ORDER.index(code) if code in GATE_ORDER else len(GATE_ORDER), code)


def _summarize(gates: list[dict]) -> dict:
    mandatory = [g for g in gates if g["isMandatory"]]
    not_passed = [g for g in mandatory if g["status"] != "PASS"]
    return {
        "totalGates": len(gates),
        "passedGates": sum(1 for g in gates if g["status"] == "PASS"),
        "failedGates": sum(1 for g in gates if g["status"] == "FAIL"),
        "pendingGates": sum(1 for g in gates if g["status"] not in ("PASS", "FAIL")),
        "mandatoryNotPassed": len(not_passed),
        # Same rule as can_release(): at least one mandatory gate, and every one is PASS.
        "canRelease": bool(mandatory) and not not_passed,
    }


def _manifest_hash(run_id: str, gates: list[dict]) -> str:
    """Fingerprint of the exact gate results the release was based on."""
    body = {
        "run_id": run_id,
        "gates": [
            {"code": g["code"], "status": g["status"], "scorePct": g["scorePct"],
             "thresholdPct": g["thresholdPct"], "evidenceRef": g["evidenceRef"]}
            for g in sorted(gates, key=_gate_sort_key)
        ],
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def _read_state(tenant_id: str, project_id: str, application_id: str, run_id: str) -> Optional[dict]:
    """None if the run does not exist for this tenant/project/application."""
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        run = s.execute(
            select(RunRecord).where(
                RunRecord.tenant_id == tenant_id,
                RunRecord.project_id == project_id,
                RunRecord.application_id == application_id,
                RunRecord.id == run_id,
            )
        ).scalars().first()
        if run is None:
            return None
        rows = s.execute(
            select(CertificationGateRecord).where(
                CertificationGateRecord.tenant_id == tenant_id,
                CertificationGateRecord.project_id == project_id,
                CertificationGateRecord.application_id == application_id,
                CertificationGateRecord.run_id == run_id,
            )
        ).scalars().all()
        gates = sorted((_gate_dict(r) for r in rows), key=_gate_sort_key)
        return {"snapshot_id": run.snapshot_id, "gates": gates}


def _tenant(current_user: CurrentUser, x_tenant_id: Optional[str]) -> str:
    return x_tenant_id or getattr(current_user, "tenant_id", None) or DEFAULT_TENANT_ID


# One recalculation at a time per run (two page loads, or a page load and a Stage 5 save, must not
# write the same gate rows at the same moment).
_RECOMPUTE_LOCKS: dict[str, asyncio.Lock] = {}


async def recompute_gates(
    tenant_id: str,
    project_id: str,
    application_id: str,
    run_id: str,
    snapshot_id: Optional[str],
) -> Optional[str]:
    """Recalculate the certification gates of a run from the evidence stored right now.

    Returns None when it worked, or the error text when it did not. It never raises, so a Stage 5 decision
    that has already been saved is never undone by a gate problem; the caller shows the text if it wants to.
    """
    from app.services.pipeline_engine import compute_certification_gates_for_run

    lock = _RECOMPUTE_LOCKS.setdefault(f"{tenant_id}:{run_id}", asyncio.Lock())
    async with lock:
        try:
            await compute_certification_gates_for_run(
                run_id, project_id, application_id, tenant_id, snapshot_id,
            )
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("Certification gates for run %s could not be recalculated: %s", run_id, exc)
            return str(exc)


async def _gates_payload(tenant_id: str, project_id: str, application_id: str, run_id: str) -> dict:
    """Recalculate, then return gates + summary + release. Serves the saved gates if the recalculation fails."""
    state = await asyncio.to_thread(_read_state, tenant_id, project_id, application_id, run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    error = await recompute_gates(tenant_id, project_id, application_id, run_id, state["snapshot_id"])
    if error is None:
        state = await asyncio.to_thread(_read_state, tenant_id, project_id, application_id, run_id)
        if state is None:
            raise HTTPException(status_code=404, detail="Run not found.")

    payload = {
        "runId": run_id,
        "gates": state["gates"],
        "summary": _summarize(state["gates"]),
        "release": await asyncio.to_thread(_read_release, tenant_id, run_id),
        "recalculated": error is None,
    }
    if error is not None:
        payload["recalculateError"] = error
    return payload


@v1_router.get("")
async def get_run_certification(
    project_id: str,
    application_id: str,
    run_id: str = Query(...),
    current_user: CurrentUser = Depends(get_current_user),
    x_tenant_id: Optional[str] = Header(default=None),
) -> dict:
    current_user.require("reader")
    tenant_id = _tenant(current_user, x_tenant_id)
    return await _gates_payload(tenant_id, project_id, application_id, run_id)


@v1_router.post("/recompute")
async def recompute_run_certification(
    project_id: str,
    application_id: str,
    run_id: str = Query(...),
    current_user: CurrentUser = Depends(get_current_user),
    x_tenant_id: Optional[str] = Header(default=None),
) -> dict:
    """The "Refresh gates" button: recalculate from the latest evidence and return the new gates."""
    current_user.require("reader")
    tenant_id = _tenant(current_user, x_tenant_id)
    return await _gates_payload(tenant_id, project_id, application_id, run_id)



SIGNOFF_STAGES = 5   # workbench stages 1-5 are the certification gates that need a sign-off


def _enforce_signoffs(run_id: str) -> bool:
    """Server-side sign-off check: Tableau runs always; Spotfire runs only if ASSUREBI_ENFORCE_SIGNOFF=1.
    (The Stage 7 screen already requires the sign-offs for both; this only adds the server-side backstop.)"""
    import os
    if (os.getenv("ASSUREBI_ENFORCE_SIGNOFF") or "").strip().lower() in ("1", "true", "yes"):
        return True
    from app.desktop import store
    try:
        return (store.read_json(run_id, "plan.json") or {}).get("sourcePlatform") == "tableau"
    except Exception:  # noqa: BLE001
        return False


def _unsigned_stages(tenant_id: str, run_id: str, project_id: str, application_id: str) -> list[dict]:
    """Stages 1-5 of the run that have no sign-off record.
    The browser signs off a stage under its stage_key (runs.py sends id = stage.stage_key), so that is the key here."""
    from app.db_models import StageRecord
    try:
        from app import certification_signoffs as so
    except ImportError:
        from app.routers import certification_signoffs as so

    with SessionLocal() as db:
        set_tenant_context(db, tenant_id)
        rows = db.execute(
            select(StageRecord.stage_key, StageRecord.name, StageRecord.order_index)
            .where(StageRecord.run_id == run_id, StageRecord.tenant_id == tenant_id,
                   StageRecord.order_index >= 1, StageRecord.order_index <= SIGNOFF_STAGES)
            .order_by(StageRecord.order_index)
        ).all()
    names = {r.stage_key: f"Stage {r.order_index}: {r.name}" for r in rows}
    missing = so.unsigned_gate_ids(project_id, application_id, run_id, list(names))
    return [{"id": i, "name": names[i]} for i in missing]

@v1_router.post("/release")
async def release_run(
    project_id: str,
    application_id: str,
    run_id: str = Query(...),
    current_user: CurrentUser = Depends(get_current_user),
    x_tenant_id: Optional[str] = Header(default=None),
) -> dict:
    # Per the guide, admin does not imply release authority.
    current_user.require("release_manager")
    tenant_id = _tenant(current_user, x_tenant_id)

    state = await asyncio.to_thread(_read_state, tenant_id, project_id, application_id, run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    existing = await asyncio.to_thread(_read_release, tenant_id, run_id)
    if existing:
        return {**existing, "alreadyReleased": True}

    # Re-evaluate the gates from the latest persisted results. The browser's view
    # of the gates is never used for this decision.
    error = await recompute_gates(tenant_id, project_id, application_id, run_id, state["snapshot_id"])
    if error is not None:
        raise HTTPException(
            status_code=500,
            detail={"code": "GATE_RECHECK_FAILED",
                    "message": f"Certification gates could not be re-evaluated: {error}"},
        )

    state = await asyncio.to_thread(_read_state, tenant_id, project_id, application_id, run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    gates = state["gates"]
    summary = _summarize(gates)

    if not summary["canRelease"]:
        blocking = [
            {"code": g["code"], "name": g["name"], "status": g["status"], "reason": g["failureReason"]}
            for g in gates if g["isMandatory"] and g["status"] != "PASS"
        ]
        raise HTTPException(
            status_code=409,
            detail={
                "code": "RELEASE_BLOCKED",
                "message": (f"{summary['mandatoryNotPassed']} mandatory gate(s) have not passed."
                            if gates else "No certification gates exist for this run."),
                "blocking": blocking,
            },
        )

    # Every workbench stage 1-5 must also be signed off by its responsible role (Stage 7 sign-offs).
    # The browser's view is not trusted: the stage ids and the sign-off store are read here.
    unsigned = (await asyncio.to_thread(_unsigned_stages, tenant_id, run_id, project_id, application_id)
                if await asyncio.to_thread(_enforce_signoffs, run_id) else [])
    if unsigned:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "SIGNOFF_MISSING",
                "message": (f"{len(unsigned)} stage(s) are not signed off yet: "
                            + ", ".join(u["name"] for u in unsigned) + "."),
                "unsigned": unsigned,
            },
        )

    record = {
        "releaseId": f"rel-{uuid.uuid4().hex[:12]}",
        "runId": run_id,
        "applicationId": application_id,
        "projectId": project_id,
        "releasedBy": current_user.name,
        "releasedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gateManifestSha256": _manifest_hash(run_id, gates),
        "published": False,
        "note": RELEASE_NOTE,
    }

    def _write() -> Optional[dict]:
        p = _release_path(tenant_id, run_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(p, "x", encoding="utf-8") as f:   # "x": a second request cannot overwrite
                json.dump(record, f, indent=2)
        except FileExistsError:
            return _read_release(tenant_id, run_id)
        return None

    raced = await asyncio.to_thread(_write)
    if raced:
        return {**raced, "alreadyReleased": True}
    return {**record, "alreadyReleased": False}