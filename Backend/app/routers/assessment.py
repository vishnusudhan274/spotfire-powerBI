from typing import Optional

from fastapi import APIRouter, Header, Query

from app.services.assessment_service import generate_assessment
from app.tenant import DEFAULT_TENANT_ID


router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}/assessment",
    tags=["Assessment"],
)


@router.get("")
async def get_application_assessment(
    project_id: str,
    application_id: str,
    x_tenant_id: Optional[str] = Header(
        default=None,
        alias="x-tenant-id",
    ),
    snapshot_id: Optional[str] = Query(
        default=None,
        alias="snapshot_id",
    ),
):
    """
    Return migration assessment for the application's canonical snapshot.

    Classification is performed by the assessment service and shared
    RuleEngine rather than duplicated inside the HTTP router.
    """

    tenant_id = x_tenant_id or DEFAULT_TENANT_ID

    return await generate_assessment(
        tenant_id=tenant_id,
        project_id=project_id.strip(),
        application_id=application_id.strip(),
        snapshot_id=snapshot_id,
    )