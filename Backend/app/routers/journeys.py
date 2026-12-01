from fastapi import APIRouter
from app.models import UserJourney
from app.services.journey_service import get_journeys

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}", tags=["journeys"])


@router.get("/runs/{run_id}/journeys", response_model=list[UserJourney])
async def list_journeys(project_id: str, application_id: str, run_id: str):
    return await get_journeys(run_id)