from fastapi import APIRouter, HTTPException, status
from sqlalchemy import text

from app.db import SessionLocal
from app.services.application_service import get_applications, get_application

router = APIRouter(
    prefix="/v1/projects/{project_id}/apps",
    tags=["Applications"],
)


@router.get("")
async def list_project_applications(project_id: str):
    applications = await get_applications(project_id)
    return applications


@router.get("/{application_id}")
async def read_application(project_id: str, application_id: str):
    application = await get_application(application_id)

    if application is None or application.projectId != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found for this project.",
        )

    return application


@router.post("/{application_id}/reset")
def reset_application_data(
    project_id: str,
    application_id: str,
):
    clean_app = application_id.strip()

    if not clean_app:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="application_id is required.",
        )

    with SessionLocal() as db:
        db.execute(
            text(
                "DELETE FROM object "
                "WHERE snapshot_id IN "
                "(SELECT id FROM snapshot WHERE trim(application_id) = :app)"
            ),
            {"app": clean_app},
        )

        db.execute(
            text(
                "DELETE FROM run "
                "WHERE trim(application_id) = :app"
            ),
            {"app": clean_app},
        )

        db.execute(
            text(
                "DELETE FROM snapshot "
                "WHERE trim(application_id) = :app"
            ),
            {"app": clean_app},
        )

        db.commit()

    return {
        "status": "SUCCESS",
        "message": f"Application {clean_app} reset to clean initial state.",
    }