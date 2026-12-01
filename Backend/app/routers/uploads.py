import hashlib
import traceback
from typing import Optional
from fastapi import APIRouter, UploadFile, File, Header, HTTPException, status, Request

from app.services.inventory_service import save_inventory
from app.services.source_extract import UnsupportedSourceFile, extract_source_metadata
from app.services.tableau_service import TableauExtractError, tableau_data_warnings
from app.tenant import DEFAULT_TENANT_ID

router = APIRouter(prefix="/v1/projects/{project_id}/apps/{application_id}/uploads", tags=["Uploads"])


@router.post("/direct")
async def upload_dxp_direct(
    project_id: str,
    application_id: str,
    file: UploadFile = File(...),
    request: Request = None,
    x_tenant_id: Optional[str] = Header(None, alias="x-tenant-id"),
    x_user_name: Optional[str] = Header("Dr. A. Vance", alias="x-user-name"),
    x_user_role: Optional[str] = Header("admin", alias="x-user-role"),
):
    """
    Ingests a Spotfire .dxp package or a Tableau .twb / .twbx workbook, extracts the catalog entities and commits
    them into PostgreSQL under an active versioned snapshot. The platform is detected from the file extension.
    """
    try:
        # Strip trailing/accidental whitespace from path parameters
        clean_project_id = project_id.strip()
        clean_application_id = application_id.strip()

        file_bytes = await file.read()
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty.",
            )

        sha256_hash = hashlib.sha256(file_bytes).hexdigest()

        # Resolve active tenant context safely
        active_tenant = x_tenant_id or DEFAULT_TENANT_ID
        if request and hasattr(request, "state") and hasattr(request.state, "user"):
            user = request.state.user
            resolved = getattr(user, "tenant_id", None) or getattr(user, "tenant", None)
            if resolved:
                active_tenant = resolved

        # 1. Detect the platform and extract metadata / AST objects (Spotfire .dxp, Tableau .twb/.twbx)
        try:
            platform, extracted_items = extract_source_metadata(file_bytes, file.filename)
        except UnsupportedSourceFile as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        except TableauExtractError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

        # 2. Persist extracted objects directly to PostgreSQL as the current snapshot
        new_snapshot_id = await save_inventory(
            tenant_id=active_tenant,
            project_id=clean_project_id,
            application_id=clean_application_id,
            items=extracted_items,
        )

        # Always keep the source file: its row data builds the Power BI semantic model
        # (stored regardless of target mode so switching modes later still works).
        warnings: list[str] = []
        try:
            if platform == "tableau":
                from app.services.tableau_service import store_source_tableau_default
                store_source_tableau_default(file_bytes, file.filename, active_tenant, clean_application_id,
                                             new_snapshot_id)
                warnings = tableau_data_warnings(file_bytes, file.filename)
            else:
                from app.powerbi.source_data import store_source_dxp_default
                store_source_dxp_default(file_bytes, active_tenant, clean_application_id, new_snapshot_id)
        except Exception as store_exc:  # never fail the upload because of this
            print(f"WARNING: could not store the source file for Power BI build: {store_exc}")
            warnings.append("The source file could not be stored, so the Power BI model cannot be built from it.")

        return {
            "status": "READY",
            "stage": "upload",
            "platform": platform,
            "warnings": warnings,
            "projectId": clean_project_id,
            "applicationId": clean_application_id,
            "filename": file.filename,
            "sizeBytes": len(file_bytes),
            "sha256": sha256_hash,
            "snapshotId": new_snapshot_id,
            "extractedCount": len(extracted_items),
            "message": f"Successfully received '{file.filename}' ({platform.title()}). Extracted {len(extracted_items)} objects into Stage 2.",
        }

    except HTTPException:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Upload processing failed: {str(exc)}",
        )

