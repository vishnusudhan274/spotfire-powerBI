from sqlalchemy import select
from app.db import SessionLocal
from app.db_models import JourneyRecord
from app.models import UserJourney, JourneyStep


def _to_schema(row: JourneyRecord) -> UserJourney:
    return UserJourney(
        id=row.id, runId=row.run_id, name=row.name, persona=row.persona,
        description=row.description, totalSteps=row.total_steps, passedSteps=row.passed_steps,
        status=row.status, executionTimeSec=row.execution_time_sec,
        steps=[
            JourneyStep(
                stepNumber=s.step_number, actionType=s.action_type, description=s.description,
                expectedState=s.expected_state, actualState=s.actual_state,
                status=s.status, durationMs=s.duration_ms, traceSnapshotId=s.trace_snapshot_id,
            ) for s in row.steps
        ],
    )


async def get_journeys(run_id: str) -> list[UserJourney]:
    session = SessionLocal()
    try:
        rows = session.execute(select(JourneyRecord).where(JourneyRecord.run_id == run_id)).scalars().all()
        return [_to_schema(r) for r in rows]
    finally:
        session.close()