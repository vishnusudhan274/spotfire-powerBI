from sqlalchemy import select
from app.db import SessionLocal
from app.db_models import ProjectRecord, ApplicationRecord
from app.models import Project


def _to_schema(row: ProjectRecord, app_count: int) -> Project:
    return Project(
        id=row.id, name=row.name, code=row.code, description=row.description,
        targetWorkspace=row.target_workspace, sourceSpotfireVersion=row.source_spotfire_version,
        targetPowerBIMode=row.target_powerbi_mode, appCount=app_count,
        userRole=row.user_role, createdAt=row.created_at.strftime("%Y-%m-%d"), status=row.status,
    )


async def get_projects() -> list[Project]:
    session = SessionLocal()
    try:
        rows = session.execute(select(ProjectRecord)).scalars().all()
        result = []
        for row in rows:
            count = session.execute(
                select(ApplicationRecord).where(ApplicationRecord.project_id == row.id)
            ).scalars().all()
            result.append(_to_schema(row, len(count)))
        return result
    finally:
        session.close()


async def get_project(project_id: str) -> Project | None:
    session = SessionLocal()
    try:
        row = session.get(ProjectRecord, project_id)
        if row is None:
            return None
        count = session.execute(
            select(ApplicationRecord).where(ApplicationRecord.project_id == project_id)
        ).scalars().all()
        return _to_schema(row, len(count))
    finally:
        session.close()