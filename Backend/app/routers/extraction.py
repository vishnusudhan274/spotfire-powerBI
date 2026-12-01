from typing import Any
from fastapi import APIRouter, HTTPException, status
from app.models import InventoryItem
from app.services.shama_adapter import adapt_shama_payload
from app.services.inventory_service import save_inventory

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}", tags=["extraction"])


@router.post("/extraction-results", response_model=list[InventoryItem], status_code=status.HTTP_201_CREATED)
async def receive_extraction_results(project_id: str, application_id: str, payload: dict[str, Any]):
    try:
        items = adapt_shama_payload(payload)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Missing required field: {exc}")

    if not items:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Extraction payload contained no items.")

    return await save_inventory(project_id, application_id, items)