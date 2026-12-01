from fastapi import APIRouter, HTTPException, status
from app.models import Project
from app.services.project_service import get_projects, get_project

router = APIRouter(prefix="/v1/projects", tags=["projects"])


@router.get("", response_model=list[Project])
async def list_projects():
    return await get_projects()


@router.get("/{project_id}", response_model=Project)
async def read_project(project_id: str):
    project = await get_project(project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    return project