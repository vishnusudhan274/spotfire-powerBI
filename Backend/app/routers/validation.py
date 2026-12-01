from typing import Dict, Any, Optional
from fastapi import APIRouter, Depends, Header, Query

from app.auth import CurrentUser, get_current_user
from app.tenant import DEFAULT_TENANT_ID
from app.services.validation_service import get_validation_metrics

router = APIRouter(prefix="/v1", tags=["validation"])


@router.get(
    "/projects/{project_id}/apps/{application_id}/validation",
    response_model=Dict[str, Any],
)
async def get_metrics(
    project_id: str,
    application_id: str,
    run_id: Optional[str] = Query(default=None),
    current_user: CurrentUser = Depends(get_current_user),
    x_tenant_id: Optional[str] = Header(default=None),
):
    current_user.require("reader")
    tenant_id = x_tenant_id or getattr(current_user, "tenant_id", None) or DEFAULT_TENANT_ID

    return await get_validation_metrics(
        tenant_id=tenant_id,
        project_id=project_id,
        application_id=application_id,
        run_id=run_id,
    )