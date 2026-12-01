
from sqlalchemy import select

from app.db import SessionLocal
from app.db_models import ApplicationRecord
from app.models import Application, ObjectStats


def _to_schema(row: ApplicationRecord) -> Application:
    # ApplicationRecord currently does not contain a last_updated field.
    # Use a safe fallback so the Applications API does not fail.
    last_updated = getattr(row, "last_updated", None)

    if last_updated is not None:
        last_updated_value = last_updated.strftime("%Y-%m-%d %H:%M")
    else:
        last_updated_value = ""

    return Application(
        id=row.id,
        projectId=row.project_id,
        name=row.name,
        spotfireFileName=row.spotfire_file_name,
        spotfireFileSize=row.spotfire_file_size,
        department=row.department,
        criticality=row.criticality,
        status=row.status,
        coveragePct=row.coverage_pct,

        objectStats=ObjectStats(
            tables=0,
            columns=0,
            calculations=0,
            scripts=0,
            visuals=0,
            parameters=0,
        ),

        latestRunId=row.latest_run_id,
        latestRunStatus=row.latest_run_status,
        activeDecisionCount=row.active_decision_count,
        certificationStatus=row.certification_status,

        lastUpdated=last_updated_value,
    )


async def get_applications(project_id: str) -> list[Application]:
    session = SessionLocal()

    try:
        rows = session.execute(
            select(ApplicationRecord).where(
                ApplicationRecord.project_id == project_id
            )
        ).scalars().all()

        return [_to_schema(row) for row in rows]

    finally:
        session.close()


async def get_application(application_id: str) -> Application | None:
    session = SessionLocal()

    try:
        row = session.get(ApplicationRecord, application_id)

        return _to_schema(row) if row else None

    finally:
        session.close()
