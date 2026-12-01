from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Header,
    HTTPException,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select, text

from app.db import SessionLocal
from app.db_models import (
    ObjectRecord,
    RunEventRecord,
    RunRecord,
    SnapshotRecord,
    StageRecord,
    ValidationMetricRecord,
)
from app.models import CreateRunRequest
from app.rls import set_tenant_context
from app.services.pipeline_orchestrator import (
    STAGES,
    execute_pipeline,
)
from app.tenant import DEFAULT_TENANT_ID


# ============================================================================
# RUN ROUTER
# ============================================================================

router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}/runs",
    tags=["Runs"],
)


# ============================================================================
# MIGRATION STATE ROUTER
# ============================================================================

migration_state_router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}",
    tags=["Migration State"],
)


# ============================================================================
# MIGRATION STATE REQUEST MODEL
# ============================================================================

class MigrationStateUpdate(BaseModel):
    """
    Partial update for the Migration Workbench state.

    Fields omitted from the request are not changed.

    Nullable fields such as snapshotId and activeRunId can
    intentionally be set to null when starting a new ingestion.
    """

    currentStage: int | None = Field(
        default=None,
        ge=1,
        le=7,
    )

    currentView: str | None = None

    snapshotId: str | None = None

    sourceFileName: str | None = None

    sourceFileSize: int | None = None

    activeRunId: str | None = None

    runStatus: str | None = None

    completedStages: list[int] | None = None


# ============================================================================
# IDLE RUN
# ============================================================================

def _idle_run(
    project_id: str,
    application_id: str,
) -> dict[str, Any]:
    return {
        "runId": None,
        "projectId": project_id,
        "applicationId": application_id,
        "status": "IDLE",
        "currentStage": None,
        "triggeredBy": None,
        "triggeredAt": None,
        "stages": [
            {
                "id": key,
                "name": name,
                "order": index,
                "status": "PENDING",
                "durationSeconds": None,
                "duration": "-",
                "summary": None,
            }
            for index, (key, name) in enumerate(
                STAGES,
                start=1,
            )
        ],
        "metrics": {
            "totalEvaluatedSlices": 0,
            "passedParity": 0,
            "failedDiscrepancies": 0,
            "blockedDependencies": 0,
            "inconclusiveMetrics": 0,
            "currentPassRate": "0%",
            "targetSla": "99.9%",
        },
        "logs": [],
    }


# ============================================================================
# SERIALIZE RUN
# ============================================================================

def _run_platform(run: RunRecord) -> str:
    """'tableau' when the run's snapshot was a Tableau upload, else 'spotfire' (decided by which source file
    is stored for the snapshot, the same rule the pipeline uses). Never fails the response."""
    try:
        from app.powerbi.config import load_settings
        from app.powerbi.tableau_data import stored_tableau_path
        found = stored_tableau_path(load_settings(), run.tenant_id, run.application_id, run.snapshot_id)
        return "tableau" if found is not None else "spotfire"
    except Exception:  # noqa: BLE001
        return "spotfire"


def _serialize_run(
    session,
    run: RunRecord,
) -> dict[str, Any]:
    stages = (
        session.execute(
            select(StageRecord)
            .where(
                StageRecord.run_id == run.id,
                StageRecord.tenant_id == run.tenant_id,
            )
            .order_by(
                StageRecord.order_index
            )
        )
        .scalars()
        .all()
    )

    events = (
        session.execute(
            select(RunEventRecord)
            .where(
                RunEventRecord.run_id == run.id,
                RunEventRecord.tenant_id == run.tenant_id,
            )
            .order_by(
                RunEventRecord.seq
            )
        )
        .scalars()
        .all()
    )

    metric_count = (
        session.scalar(
            select(
                func.count(
                    ValidationMetricRecord.id
                )
            ).where(
                ValidationMetricRecord.run_id == run.id,
                ValidationMetricRecord.tenant_id
                == run.tenant_id,
            )
        )
        or 0
    )

    pass_rate = (
        round(
            run.passed_metrics
            / metric_count
            * 100,
            2,
        )
        if metric_count
        else 0.0
    )

    return {
        "runId": run.id,
        "sourcePlatform": _run_platform(run),
        "runNumber": run.run_number,
        "projectId": run.project_id,
        "applicationId": run.application_id,
        "snapshotId": run.snapshot_id,
        "status": run.status,
        "currentStage": run.current_stage,
        "triggerType": run.trigger_type,
        "triggeredBy": run.triggered_by,
        "triggeredAt": (
            run.started_at.isoformat()
            if run.started_at
            else None
        ),
        "stages": [
            {
                "id": stage.stage_key,
                "name": stage.name,
                "order": stage.order_index,
                "status": stage.status,
                "durationSeconds": stage.duration_seconds,
                "duration": (
                    f"{stage.duration_seconds}s"
                    if stage.duration_seconds is not None
                    else "-"
                ),
                "summary": stage.summary,
                "artifactUrl": stage.artifact_url,
            }
            for stage in stages
        ],
        "metrics": {
            "totalEvaluatedSlices":
                run.total_metrics,
            "passedParity":
                run.passed_metrics,
            "failedDiscrepancies":
                run.failed_metrics,
            "blockedDependencies":
                run.blocked_metrics,
            "inconclusiveMetrics":
                run.inconclusive_metrics,
            "currentPassRate":
                f"{pass_rate:g}%",
            "targetSla": "99.9%",
        },
        "logs": [
            {
                "id": event.id,
                "time": event.timestamp,
                "timestamp": event.timestamp,
                "level": event.level,
                "stage": event.stage,
                "message": event.message,
            }
            for event in events
        ],
    }


# ============================================================================
# MIGRATION STATE HELPERS
# ============================================================================

def _normalize_completed_stages(
    value: Any,
) -> list[int]:
    """
    Convert JSON/list values into a clean list containing
    only valid Migration Workbench stages 1-7.
    """

    if value is None:
        return []

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return []

    if not isinstance(value, list):
        return []

    normalized: list[int] = []

    for item in value:
        try:
            stage = int(item)
        except (
            TypeError,
            ValueError,
        ):
            continue

        if 1 <= stage <= 7:
            normalized.append(stage)

    return sorted(set(normalized))


def _get_migration_state_row(
    session,
    tenant_id: str,
    project_id: str,
    application_id: str,
):
    return (
        session.execute(
            text(
                """
                SELECT
                    id,
                    tenant_id,
                    project_id,
                    application_id,
                    current_stage,
                    current_view,
                    snapshot_id,
                    source_file_name,
                    source_file_size,
                    active_run_id,
                    run_status,
                    completed_stages,
                    updated_at
                FROM migration_state
                WHERE tenant_id = :tenant_id
                  AND project_id = :project_id
                  AND application_id = :application_id
                """
            ),
            {
                "tenant_id": tenant_id,
                "project_id": project_id,
                "application_id": application_id,
            },
        )
        .mappings()
        .first()
    )


def _serialize_migration_state(
    session,
    tenant_id: str,
    project_id: str,
    application_id: str,
    state_row,
) -> dict[str, Any]:
    """
    Convert persisted migration_state into the frontend response.

    The persisted state is authoritative.

    In particular, if snapshot_id or active_run_id is explicitly
    NULL, an older snapshot/run will NOT be automatically restored.
    This is important for the "Ingest New" workflow.
    """

    current_stage = int(
        state_row["current_stage"]
        or 1
    )

    current_view = (
        state_row["current_view"]
        or "projects"
    )

    snapshot_id = state_row["snapshot_id"]

    active_run_id = state_row["active_run_id"]

    run_status = (
        state_row["run_status"]
        or "IN_RUN"
    )

    completed_stages = (
        _normalize_completed_stages(
            state_row["completed_stages"]
        )
    )

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------

    snapshot_payload = None

    if snapshot_id:
        snapshot = (
            session.execute(
                select(SnapshotRecord)
                .where(
                    SnapshotRecord.tenant_id
                    == tenant_id,
                    SnapshotRecord.project_id
                    == project_id,
                    SnapshotRecord.application_id
                    == application_id,
                    SnapshotRecord.id
                    == snapshot_id,
                )
            )
            .scalars()
            .first()
        )

        if snapshot:
            extracted_count = (
                session.scalar(
                    select(
                        func.count(
                            ObjectRecord.id
                        )
                    ).where(
                        ObjectRecord.snapshot_id
                        == snapshot.id,
                    )
                )
                or 0
            )

            snapshot_payload = {
                "id": snapshot.id,
                "version": snapshot.version,
                "isCurrent": bool(
                    snapshot.is_current
                ),
                "sealedAt": (
                    snapshot.sealed_at.isoformat()
                    if snapshot.sealed_at
                    else None
                ),
                "extractedCount": int(
                    extracted_count
                ),
            }

    # ------------------------------------------------------------------
    # Active run
    # ------------------------------------------------------------------

    stage_results: list[
        dict[str, Any]
    ] = []

    if active_run_id:
        run = (
            session.execute(
                select(RunRecord)
                .where(
                    RunRecord.tenant_id
                    == tenant_id,
                    RunRecord.project_id
                    == project_id,
                    RunRecord.application_id
                    == application_id,
                    RunRecord.id
                    == active_run_id,
                )
            )
            .scalars()
            .first()
        )

        if run:
            # RunRecord is authoritative for the actual backend
            # run status.
            run_status = (
                run.status
                or run_status
            )

            serialized_run = _serialize_run(
                session,
                run,
            )

            stage_results = serialized_run.get(
                "stages",
                [],
            )

    return {
        "projectId": project_id,
        "applicationId": application_id,
        "currentStage": current_stage,
        "currentView": current_view,
        "sourceFileName": (
            state_row["source_file_name"]
        ),
        "sourceFileSize": (
            state_row["source_file_size"]
        ),
        "snapshot": snapshot_payload,
        "activeRunId": active_run_id,
        "runStatus": run_status,
        "completedStages": completed_stages,
        "stageResults": stage_results,
    }


# ============================================================================
# START RUN
# ============================================================================

@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
)
def start_run(
    project_id: str,
    application_id: str,
    request: CreateRunRequest,
    background_tasks: BackgroundTasks,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    clean_project = project_id.strip()
    clean_application = application_id.strip()

    if (
        request.applicationId.strip()
        != clean_application
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "applicationId in request body must match "
                "the application path parameter."
            ),
        )

    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        snapshot_query = (
            select(SnapshotRecord)
            .where(
                SnapshotRecord.tenant_id
                == x_tenant_id,
                SnapshotRecord.project_id
                == clean_project,
                SnapshotRecord.application_id
                == clean_application,
            )
        )

        if request.snapshotId:
            snapshot_query = snapshot_query.where(
                SnapshotRecord.id
                == request.snapshotId
            )
        else:
            snapshot_query = (
                snapshot_query
                .where(
                    SnapshotRecord.is_current.is_(True)
                )
                .order_by(
                    desc(
                        SnapshotRecord.sealed_at
                    )
                )
            )

        snapshot = (
            session.execute(
                snapshot_query
            )
            .scalars()
            .first()
        )

        if snapshot is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "No matching extracted snapshot is available. "
                    "Upload and extract a DXP before starting a run."
                ),
            )

        existing = (
            session.execute(
                select(RunRecord)
                .where(
                    RunRecord.tenant_id
                    == x_tenant_id,
                    RunRecord.project_id
                    == clean_project,
                    RunRecord.application_id
                    == clean_application,
                    RunRecord.snapshot_id
                    == snapshot.id,
                    RunRecord.status.in_(
                        (
                            "PENDING",
                            "RUNNING",
                            "IN_PROGRESS",
                        )
                    ),
                )
                .order_by(
                    desc(
                        RunRecord.created_at
                    )
                )
            )
            .scalars()
            .first()
        )

        if existing:
            return _serialize_run(
                session,
                existing,
            )

        latest_number = (
            session.scalar(
                select(
                    func.max(
                        RunRecord.run_number
                    )
                ).where(
                    RunRecord.tenant_id
                    == x_tenant_id,
                    RunRecord.application_id
                    == clean_application,
                )
            )
            or 0
        )

        run_id = (
            f"run-{clean_application}-"
            f"{uuid.uuid4().hex[:8]}"
        )

        run = RunRecord(
            id=run_id,
            tenant_id=x_tenant_id,
            project_id=clean_project,
            application_id=clean_application,
            snapshot_id=snapshot.id,
            run_number=latest_number + 1,
            status="RUNNING",
            current_stage=STAGES[0][0],
            trigger_type=request.triggerType,
            triggered_by=request.triggeredBy,
            started_at=datetime.now(
                timezone.utc
            ),
            total_metrics=0,
            passed_metrics=0,
            failed_metrics=0,
            inconclusive_metrics=0,
            blocked_metrics=0,
        )

        session.add(run)
        session.flush()

        for order, (
            stage_key,
            stage_name,
        ) in enumerate(
            STAGES,
            start=1,
        ):
            session.add(
                StageRecord(
                    tenant_id=x_tenant_id,
                    run_id=run_id,
                    stage_key=stage_key,
                    name=stage_name,
                    order_index=order,
                    status="PENDING",
                    summary=(
                        "Waiting for preceding stage."
                    ),
                )
            )

        session.commit()

        response = _serialize_run(
            session,
            run,
        )

    # Synchronize Migration Workbench state.
    try:
        with SessionLocal() as state_session:
            set_tenant_context(
                state_session,
                x_tenant_id,
            )

            existing_state = (
                _get_migration_state_row(
                    state_session,
                    x_tenant_id,
                    clean_project,
                    clean_application,
                )
            )

            if existing_state:
                state_session.execute(
                    text(
                        """
                        UPDATE migration_state
                        SET
                            active_run_id = :active_run_id,
                            run_status = :run_status,
                            current_stage = 4,
                            current_view = 'workspace',
                            snapshot_id = :snapshot_id,
                            updated_at = NOW()
                        WHERE tenant_id = :tenant_id
                          AND project_id = :project_id
                          AND application_id = :application_id
                        """
                    ),
                    {
                        "active_run_id": run_id,
                        "run_status": "IN_RUN",
                        "snapshot_id": snapshot.id,
                        "tenant_id": x_tenant_id,
                        "project_id": clean_project,
                        "application_id":
                            clean_application,
                    },
                )
            else:
                state_session.execute(
                    text(
                        """
                        INSERT INTO migration_state (
                            id,
                            tenant_id,
                            project_id,
                            application_id,
                            current_stage,
                            current_view,
                            snapshot_id,
                            active_run_id,
                            run_status,
                            completed_stages,
                            updated_at
                        )
                        VALUES (
                            :id,
                            :tenant_id,
                            :project_id,
                            :application_id,
                            4,
                            'workspace',
                            :snapshot_id,
                            :active_run_id,
                            'IN_RUN',
                            '[]'::jsonb,
                            NOW()
                        )
                        """
                    ),
                    {
                        "id": (
                            f"migration-state-"
                            f"{uuid.uuid4().hex}"
                        ),
                        "tenant_id": x_tenant_id,
                        "project_id": clean_project,
                        "application_id":
                            clean_application,
                        "snapshot_id":
                            snapshot.id,
                        "active_run_id":
                            run_id,
                    },
                )

            state_session.commit()

    except Exception:
        # Run creation itself must not fail merely because
        # Workbench-state persistence fails.
        pass

    background_tasks.add_task(
        execute_pipeline,
        x_tenant_id,
        run_id,
    )

    return response


# ============================================================================
# CANCEL RUN
# ============================================================================

@router.post(
    "/{run_id}/cancel"
)
def cancel_run(
    project_id: str,
    application_id: str,
    run_id: str,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    """
    Cancel an active migration assurance run.

    Cancellation is persisted in PostgreSQL.

    The pipeline orchestrator observes this persisted state and
    stops dispatching subsequent stages.
    """

    clean_project = project_id.strip()
    clean_application = application_id.strip()
    clean_run_id = run_id.strip()

    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        run = (
            session.execute(
                select(RunRecord).where(
                    RunRecord.tenant_id
                    == x_tenant_id,
                    RunRecord.project_id
                    == clean_project,
                    RunRecord.application_id
                    == clean_application,
                    RunRecord.id
                    == clean_run_id,
                )
            )
            .scalars()
            .first()
        )

        if run is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Migration run '{clean_run_id}' "
                    "was not found."
                ),
            )

        if run.status in (
            "CANCELLED",
            "COMPLETED",
            "SUCCEEDED",
            "FAILED",
            "BLOCKED",
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Migration run '{clean_run_id}' "
                    f"is already in terminal status "
                    f"'{run.status}'."
                ),
            )

        if run.status not in (
            "PENDING",
            "RUNNING",
            "IN_PROGRESS",
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Migration run '{clean_run_id}' "
                    f"cannot be cancelled from status "
                    f"'{run.status}'."
                ),
            )

        now = datetime.now(
            timezone.utc
        )

        # Persist terminal cancellation.
        run.status = "CANCELLED"

        # Mark the currently running stage as cancelled.
        running_stage = (
            session.execute(
                select(StageRecord)
                .where(
                    StageRecord.tenant_id
                    == x_tenant_id,
                    StageRecord.run_id
                    == clean_run_id,
                    StageRecord.status
                    == "RUNNING",
                )
                .order_by(
                    StageRecord.order_index
                )
            )
            .scalars()
            .first()
        )

        if running_stage:
            running_stage.status = (
                "CANCELLED"
            )

            running_stage.summary = (
                "Stage cancelled by operator."
            )

            # Keep currentStage pointing to the stage where
            # cancellation actually happened.
            run.current_stage = (
                running_stage.stage_key
            )

        event_seq = (
            session.scalar(
                select(
                    func.max(
                        RunEventRecord.seq
                    )
                ).where(
                    RunEventRecord.tenant_id
                    == x_tenant_id,
                    RunEventRecord.run_id
                    == clean_run_id,
                )
            )
            or 0
        )

        session.add(
            RunEventRecord(
                id=(
                    f"evt-{uuid.uuid4().hex}"
                ),
                tenant_id=x_tenant_id,
                run_id=clean_run_id,
                seq=int(event_seq) + 1,
                timestamp=now.isoformat(),
                level="WARN",
                stage=(
                    run.current_stage
                    or "pipeline"
                ),
                message=(
                    "Migration run cancelled by operator. "
                    "No subsequent pipeline stages will be dispatched."
                ),
            )
        )

        session.commit()

        response = _serialize_run(
            session,
            run,
        )

    # Synchronize Migration Workbench state.
    try:
        with SessionLocal() as state_session:
            set_tenant_context(
                state_session,
                x_tenant_id,
            )

            state_session.execute(
                text(
                    """
                    UPDATE migration_state
                    SET
                        active_run_id = :active_run_id,
                        run_status = 'CANCELLED',
                        updated_at = NOW()
                    WHERE tenant_id = :tenant_id
                      AND project_id = :project_id
                      AND application_id = :application_id
                    """
                ),
                {
                    "active_run_id":
                        clean_run_id,
                    "tenant_id":
                        x_tenant_id,
                    "project_id":
                        clean_project,
                    "application_id":
                        clean_application,
                },
            )

            state_session.commit()

    except Exception:
        pass

    return response


# ============================================================================
# GET MIGRATION STATE
# ============================================================================

@migration_state_router.get(
    "/migration-state"
)
def get_migration_state(
    project_id: str,
    application_id: str,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    """
    Return persisted Migration Workbench state.

    Restores:
        - current Workbench stage 1-7
        - current view
        - source DXP filename
        - source file size
        - snapshot
        - active run
        - run status
        - completed stages
        - pipeline stage results
    """

    clean_project = project_id.strip()
    clean_application = application_id.strip()

    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        state_row = (
            _get_migration_state_row(
                session,
                x_tenant_id,
                clean_project,
                clean_application,
            )
        )

        if state_row is None:
            return {
                "projectId": clean_project,
                "applicationId": clean_application,
                "currentStage": 1,
                "currentView": "projects",
                "sourceFileName": None,
                "sourceFileSize": None,
                "snapshot": None,
                "activeRunId": None,
                "runStatus": "IN_RUN",
                "completedStages": [],
                "stageResults": [],
            }

        return _serialize_migration_state(
            session,
            x_tenant_id,
            clean_project,
            clean_application,
            state_row,
        )


# ============================================================================
# UPDATE MIGRATION STATE
# ============================================================================

@migration_state_router.put(
    "/migration-state"
)
def update_migration_state(
    project_id: str,
    application_id: str,
    request: MigrationStateUpdate,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    """
    Persist Migration Workbench state.

    This is a partial update.

    Only fields explicitly supplied by the frontend are changed.
    """

    clean_project = project_id.strip()
    clean_application = application_id.strip()

    if not clean_project:
        raise HTTPException(
            status_code=422,
            detail="project_id is required.",
        )

    if not clean_application:
        raise HTTPException(
            status_code=422,
            detail="application_id is required.",
        )

    supplied = request.model_fields_set

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    if (
        "currentStage" in supplied
        and request.currentStage is None
    ):
        raise HTTPException(
            status_code=422,
            detail="currentStage cannot be null.",
        )

    if (
        "currentView" in supplied
        and request.currentView is None
    ):
        raise HTTPException(
            status_code=422,
            detail="currentView cannot be null.",
        )

    if (
        "runStatus" in supplied
        and request.runStatus is None
    ):
        raise HTTPException(
            status_code=422,
            detail="runStatus cannot be null.",
        )

    if (
        "completedStages" in supplied
        and request.completedStages is None
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "completedStages cannot be null. "
                "Use [] to clear completed stages."
            ),
        )

    if (
        "currentView" in supplied
        and request.currentView
        not in (
            "projects",
            "catalog",
            "workspace",
        )
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "currentView must be one of: "
                "projects, catalog, workspace."
            ),
        )

    completed_stages = (
        _normalize_completed_stages(
            request.completedStages
        )
        if "completedStages" in supplied
        else None
    )

    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        state_row = (
            _get_migration_state_row(
                session,
                x_tenant_id,
                clean_project,
                clean_application,
            )
        )

        # ==============================================================
        # CREATE STATE
        # ==============================================================

        if state_row is None:
            state_id = (
                f"migration-state-"
                f"{uuid.uuid4().hex}"
            )

            session.execute(
                text(
                    """
                    INSERT INTO migration_state (
                        id,
                        tenant_id,
                        project_id,
                        application_id,
                        current_stage,
                        current_view,
                        snapshot_id,
                        source_file_name,
                        source_file_size,
                        active_run_id,
                        run_status,
                        completed_stages,
                        updated_at
                    )
                    VALUES (
                        :id,
                        :tenant_id,
                        :project_id,
                        :application_id,
                        :current_stage,
                        :current_view,
                        :snapshot_id,
                        :source_file_name,
                        :source_file_size,
                        :active_run_id,
                        :run_status,
                        CAST(:completed_stages AS jsonb),
                        NOW()
                    )
                    """
                ),
                {
                    "id": state_id,
                    "tenant_id": x_tenant_id,
                    "project_id": clean_project,
                    "application_id":
                        clean_application,
                    "current_stage": (
                        request.currentStage
                        if request.currentStage
                        is not None
                        else 1
                    ),
                    "current_view": (
                        request.currentView
                        if request.currentView
                        is not None
                        else "projects"
                    ),
                    "snapshot_id":
                        request.snapshotId,
                    "source_file_name":
                        request.sourceFileName,
                    "source_file_size":
                        request.sourceFileSize,
                    "active_run_id":
                        request.activeRunId,
                    "run_status": (
                        request.runStatus
                        if request.runStatus
                        is not None
                        else "IN_RUN"
                    ),
                    "completed_stages":
                        json.dumps(
                            completed_stages
                            if completed_stages
                            is not None
                            else []
                        ),
                },
            )

        # ==============================================================
        # UPDATE EXISTING STATE
        # ==============================================================

        else:
            assignments: list[str] = []

            params: dict[str, Any] = {
                "tenant_id":
                    x_tenant_id,
                "project_id":
                    clean_project,
                "application_id":
                    clean_application,
            }

            if "currentStage" in supplied:
                assignments.append(
                    "current_stage = :current_stage"
                )

                params["current_stage"] = (
                    request.currentStage
                )

            if "currentView" in supplied:
                assignments.append(
                    "current_view = :current_view"
                )

                params["current_view"] = (
                    request.currentView
                )

            if "snapshotId" in supplied:
                assignments.append(
                    "snapshot_id = :snapshot_id"
                )

                params["snapshot_id"] = (
                    request.snapshotId
                )

            if "sourceFileName" in supplied:
                assignments.append(
                    "source_file_name = :source_file_name"
                )

                params["source_file_name"] = (
                    request.sourceFileName
                )

            if "sourceFileSize" in supplied:
                assignments.append(
                    "source_file_size = :source_file_size"
                )

                params["source_file_size"] = (
                    request.sourceFileSize
                )

            if "activeRunId" in supplied:
                assignments.append(
                    "active_run_id = :active_run_id"
                )

                params["active_run_id"] = (
                    request.activeRunId
                )

            if "runStatus" in supplied:
                assignments.append(
                    "run_status = :run_status"
                )

                params["run_status"] = (
                    request.runStatus
                )

            if "completedStages" in supplied:
                assignments.append(
                    """
                    completed_stages =
                    CAST(:completed_stages AS jsonb)
                    """
                )

                params["completed_stages"] = (
                    json.dumps(
                        completed_stages or []
                    )
                )

            if assignments:
                assignments.append(
                    "updated_at = NOW()"
                )

                session.execute(
                    text(
                        f"""
                        UPDATE migration_state
                        SET {", ".join(assignments)}
                        WHERE tenant_id = :tenant_id
                          AND project_id = :project_id
                          AND application_id = :application_id
                        """
                    ),
                    params,
                )

        session.commit()

        final_state = (
            _get_migration_state_row(
                session,
                x_tenant_id,
                clean_project,
                clean_application,
            )
        )

        if final_state is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Migration state could not be persisted."
                ),
            )

        return _serialize_migration_state(
            session,
            x_tenant_id,
            clean_project,
            clean_application,
            final_state,
        )


# ============================================================================
# LATEST RUN
# ============================================================================

@router.get("/latest")
def get_latest_run(
    project_id: str,
    application_id: str,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        run = (
            session.execute(
                select(RunRecord)
                .where(
                    RunRecord.tenant_id
                    == x_tenant_id,
                    RunRecord.project_id
                    == project_id.strip(),
                    RunRecord.application_id
                    == application_id.strip(),
                )
                .order_by(
                    desc(
                        RunRecord.created_at
                    ),
                    desc(
                        RunRecord.started_at
                    ),
                )
                .limit(1)
            )
            .scalars()
            .first()
        )

        return (
            _serialize_run(
                session,
                run,
            )
            if run
            else _idle_run(
                project_id.strip(),
                application_id.strip(),
            )
        )


# ============================================================================
# INDIVIDUAL RUN STATUS
# ============================================================================

@router.get("/{run_id}")
def get_run_status(
    project_id: str,
    application_id: str,
    run_id: str,
    x_tenant_id: str = Header(
        default=DEFAULT_TENANT_ID,
        alias="x-tenant-id",
    ),
):
    with SessionLocal() as session:
        set_tenant_context(
            session,
            x_tenant_id,
        )

        run = (
            session.execute(
                select(RunRecord).where(
                    RunRecord.tenant_id
                    == x_tenant_id,
                    RunRecord.project_id
                    == project_id.strip(),
                    RunRecord.application_id
                    == application_id.strip(),
                    RunRecord.id
                    == run_id.strip(),
                )
            )
            .scalars()
            .first()
        )

        if run is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Migration run '{run_id}' "
                    "was not found."
                ),
            )

        return _serialize_run(
            session,
            run,
        )