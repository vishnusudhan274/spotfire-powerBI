from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.db import SessionLocal
from app.db_models import TargetModelRecord
from app.rls import set_tenant_context
from app.services.pipeline_engine import _load_classifications


GENERATOR_VERSION = "target-model-generator-v1"


def _safe_name(value: str | None, fallback: str) -> str:
    value = (value or "").strip()

    if not value:
        return fallback

    return value


def _target_table_definition(
    object_id: str,
    object_name: str,
    source_container: str | None,
) -> dict[str, Any]:
    return {
        "objectId": object_id,
        "name": object_name,
        "type": "table",
        "source": {
            "kind": "spotfire-source",
            "container": source_container,
        },
        "target": {
            "kind": "power-bi-table",
            "mode": "source-bound",
        },
        "status": "GENERATED",
        "traceability": {
            "sourceObjectId": object_id,
            "generator": GENERATOR_VERSION,
        },
    }


def _target_column_definition(
    object_id: str,
    object_name: str,
    source_container: str | None,
    data_type: str | None,
) -> dict[str, Any]:
    return {
        "objectId": object_id,
        "name": object_name,
        "type": "column",
        "target": {
            "kind": "semantic-model-column",
            "format": "TMDL-compatible-structure",
            "dataType": data_type,
        },
        "sourceContainer": source_container,
        "status": "GENERATED",
        "traceability": {
            "sourceObjectId": object_id,
            "generator": GENERATOR_VERSION,
        },
    }


def _target_calculation_definition(
    object_id: str,
    object_name: str,
    expression: str | None,
    proposal: Any,
) -> dict[str, Any]:
    expression_available = bool((expression or "").strip())

    if proposal.proposed_action == "AUTO_TRANSPILE":
        status = "GENERATED"
        target_kind = "dax-measure"
    else:
        status = "REVIEW_REQUIRED"
        target_kind = "dax-measure-or-calculated-column"

    return {
        "objectId": object_id,
        "name": object_name,
        "type": "calculation",
        "target": {
            "kind": target_kind,
            "language": "DAX",
        },
        "source": {
            "expression": expression,
            "expressionAvailable": expression_available,
        },
        "mapping": {
            "ruleId": proposal.rule_id,
            "tier": proposal.tier,
            "proposedAction": proposal.proposed_action,
            "confidenceScore": proposal.base_confidence,
        },
        "status": status,
        "traceability": {
            "sourceObjectId": object_id,
            "generator": GENERATOR_VERSION,
        },
    }


def _target_visual_definition(
    object_id: str,
    object_name: str,
    object_type: str,
    proposal: Any,
) -> dict[str, Any]:
    if proposal.proposed_action == "AUTO_TRANSPILE":
        status = "GENERATED"
    else:
        status = "REVIEW_REQUIRED"

    return {
        "objectId": object_id,
        "name": object_name,
        "type": object_type,
        "target": {
            "kind": "power-bi-visual",
            "mapping": proposal.power_bi_equivalent,
        },
        "mapping": {
            "ruleId": proposal.rule_id,
            "tier": proposal.tier,
            "proposedAction": proposal.proposed_action,
            "confidenceScore": proposal.base_confidence,
        },
        "status": status,
        "traceability": {
            "sourceObjectId": object_id,
            "generator": GENERATOR_VERSION,
        },
    }


def _target_generic_definition(
    object_id: str,
    object_name: str,
    object_type: str,
    proposal: Any,
) -> dict[str, Any]:
    status = (
        "REVIEW_REQUIRED"
        if proposal.proposed_action != "AUTO_TRANSPILE"
        else "GENERATED"
    )

    return {
        "objectId": object_id,
        "name": object_name,
        "type": object_type,
        "target": {
            "kind": "power-bi-object",
            "mapping": proposal.power_bi_equivalent,
        },
        "mapping": {
            "ruleId": proposal.rule_id,
            "tier": proposal.tier,
            "proposedAction": proposal.proposed_action,
            "confidenceScore": proposal.base_confidence,
        },
        "status": status,
        "traceability": {
            "sourceObjectId": object_id,
            "generator": GENERATOR_VERSION,
        },
    }


def _build_target_definition(
    classified: list[tuple[Any, Any, Any]],
    application_id: str,
    snapshot_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    columns: list[dict[str, Any]] = []
    calculations: list[dict[str, Any]] = []
    visuals: list[dict[str, Any]] = []
    other_objects: list[dict[str, Any]] = []

    automatic_count = 0
    review_count = 0
    blocker_count = 0

    for item, _, proposal in classified:
        object_type = (item.type or "").lower()
        object_name = _safe_name(item.name, item.id)

        if proposal.proposed_action == "AUTO_TRANSPILE":
            automatic_count += 1
        else:
            review_count += 1

        if proposal.is_blocker:
            blocker_count += 1

        if object_type == "table":
            tables.append(
                _target_table_definition(
                    item.id,
                    object_name,
                    item.sourceContainer,
                )
            )

        elif object_type == "column":
            columns.append(
                _target_column_definition(
                    item.id,
                    object_name,
                    item.sourceContainer,
                    item.dataType,
                )
            )

        elif object_type == "calculation":
            calculations.append(
                _target_calculation_definition(
                    item.id,
                    object_name,
                    item.expressionOrCode,
                    proposal,
                )
            )

        elif object_type == "visual":
            visuals.append(
                _target_visual_definition(
                    item.id,
                    object_name,
                    item.subType or item.type,
                    proposal,
                )
            )

        else:
            other_objects.append(
                _target_generic_definition(
                    item.id,
                    object_name,
                    item.subType or item.type,
                    proposal,
                )
            )

    definition = {
        "schemaVersion": "1.0",
        "generatorVersion": GENERATOR_VERSION,
        "applicationId": application_id,
        "snapshotId": snapshot_id,
        "model": {
            "name": "FX Risk & Currency Exposure Cockpit",
            "targetPlatform": "Microsoft Power BI / Fabric",
            "targetMode": "Fabric DirectQuery",
            "status": "GENERATED_NOT_DEPLOYED",
        },
        "tables": tables,
        "columns": columns,
        "calculations": calculations,
        "visuals": visuals,
        "otherObjects": other_objects,
    }

    summary = {
        "objectCount": len(classified),
        "automaticMappings": automatic_count,
        "reviewMappings": review_count,
        "blockers": blocker_count,
        "tables": len(tables),
        "columns": len(columns),
        "calculations": len(calculations),
        "visuals": len(visuals),
        "otherObjects": len(other_objects),
    }

    return definition, summary


async def generate_target_model(
    tenant_id: str,
    project_id: str,
    application_id: str,
    snapshot_id: str,
    run_id: str | None = None,
) -> dict[str, Any]:
    """
    Generate and persist a traceable target-model definition.

    This stage generates the target model structure from the existing
    Spotfire inventory and migration rule catalog.

    It does NOT deploy to Power BI/Fabric.
    """

    classified = await _load_classifications(
        tenant_id,
        application_id,
        snapshot_id,
    )

    definition, summary = _build_target_definition(
        classified=classified,
        application_id=application_id,
        snapshot_id=snapshot_id,
    )

    model_name = _safe_name(
        definition.get("model", {}).get("name"),
        application_id,
    )

    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        record = TargetModelRecord(
            tenant_id=tenant_id,
            project_id=project_id,
            application_id=application_id,
            run_id=run_id,
            snapshot_id=snapshot_id,
            model_name=model_name,
            model_format="TARGET_MODEL_JSON",
            generator_version=GENERATOR_VERSION,
            status="GENERATED",
            deployment_status="NOT_DEPLOYED",
            definition=definition,
            deployment_metadata={
                "targetPlatform": "Microsoft Power BI / Fabric",
                "deploymentRequired": True,
                "deploymentAdapter": "FabricPowerBIAdapter",
            },
            error_message=None,
        )

        session.add(record)
        session.commit()
        session.refresh(record)

        return {
            "targetModelId": record.id,
            "applicationId": application_id,
            "projectId": project_id,
            "snapshotId": snapshot_id,
            "runId": run_id,
            "modelName": model_name,
            "status": record.status,
            "deploymentStatus": record.deployment_status,
            "generatorVersion": GENERATOR_VERSION,
            "summary": summary,
            "definition": definition,
        }


async def get_target_model(
    tenant_id: str,
    application_id: str,
    target_model_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """
    Retrieve a previously generated target-model artifact.
    """

    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        query = select(TargetModelRecord).where(
            TargetModelRecord.tenant_id == tenant_id,
            TargetModelRecord.application_id == application_id,
        )

        if target_model_id:
            query = query.where(
                TargetModelRecord.id == target_model_id
            )

        if run_id:
            query = query.where(
                TargetModelRecord.run_id == run_id
            )

        query = query.order_by(
            TargetModelRecord.created_at.desc()
        )

        record = session.execute(query).scalars().first()

        if not record:
            return None

        return {
            "targetModelId": record.id,
            "applicationId": record.application_id,
            "projectId": record.project_id,
            "snapshotId": record.snapshot_id,
            "runId": record.run_id,
            "modelName": record.model_name,
            "modelFormat": record.model_format,
            "generatorVersion": record.generator_version,
            "status": record.status,
            "deploymentStatus": record.deployment_status,
            "definition": record.definition,
            "deploymentMetadata": record.deployment_metadata,
            "errorMessage": record.error_message,
            "createdAt": record.created_at,
            "updatedAt": record.updated_at,
        }