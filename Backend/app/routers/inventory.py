from typing import Optional
from fastapi import APIRouter, Header, Query
from app.services.inventory_service import get_current_inventory_objects
from app.tenant import DEFAULT_TENANT_ID

router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}/inventory",
    tags=["Inventory"]
)


@router.get("")
async def get_inventory(
    project_id: str,
    application_id: str,
    x_tenant_id: Optional[str] = Header(None, alias="x-tenant-id"),
    snapshot_id: Optional[str] = Query(None, alias="snapshot_id"),
):
    """
    Returns current inventory objects extracted from PostgreSQL.
    Supports snapshot_id query parameter.
    """
    tenant_id = x_tenant_id or DEFAULT_TENANT_ID

    return await get_current_inventory_objects(
        tenant_id=tenant_id,
        application_id=application_id,
        snapshot_id=snapshot_id,
    )