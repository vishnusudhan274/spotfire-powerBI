from __future__ import annotations

from typing import Any, Dict, List

from sqlalchemy import select
from app.models import InventoryItem

from app.db import SessionLocal
from app.db_models import ObjectRecord, SnapshotRecord
from app.rls import set_tenant_context
from app.rules.base import RuleEngine, compute_confidence
from app.rules.catalog import build_default_rule_catalog


# ---------------------------------------------------------------------------
# Small adapter object for the existing RuleEngine
# ---------------------------------------------------------------------------

class AssessmentRuleItem:
    """
    Attribute-based adapter expected by the existing RuleEngine/catalog.

    The RuleEngine currently accesses fields like:

        item.expressionOrCode
        item.type
        item.subType
        item.name

    Therefore we must NOT pass a dict directly.
    """

    def __init__(
        self,
        *,
        id: str,
        name: str,
        type: str,
        subType: str | None = None,
        expressionOrCode: str | None = None,
        complexityScore: int = 1,
        sourceContainer: str | None = None,
        sourceLocator: str | None = None,
    ):
        self.id = id
        self.name = name
        self.type = type
        self.subType = subType
        self.expressionOrCode = expressionOrCode
        self.complexityScore = complexityScore
        self.sourceContainer = sourceContainer
        self.sourceLocator = sourceLocator


# ---------------------------------------------------------------------------
# Spotfire -> canonical application object type
# ---------------------------------------------------------------------------

def _normalize_object_type(
    kind: str | None,
    sub_type: str | None,
    name: str | None = None,
) -> str:

    value = f"{kind or ''} {sub_type or ''} {name or ''}".lower()

    if "script" in value or "scriptmanager" in value:
        return "script"

    if "calculation" in value or "calculated_column" in value:
        return "calculation"

    if (
        "datatable" in value
        or "data table" in value
        or value.strip() == "table"
        or "filedatasource" in value
        or "datasource" in value
    ):
        return "table"

    if "datacolumn" in value or "data column" in value:
        return "column"

    if (
        "visual" in value
        or "tableplot" in value
        or "cross" in value
        or "barchart" in value
        or "linechart" in value
        or "scatterplot" in value
        or "heatmap" in value
        or "piechart" in value
        or "boxplot" in value
        or "mapchart" in value
        or "treemap" in value
        or "histogram" in value
        or "kpi" in value
        or "profilechart" in value
        or "combinationchart" in value
        or "percentagechart" in value
        or "waterfallchart" in value
        or "parallelcoordinate" in value
        or "pareto" in value
        or "detailsondemand" in value
        or "modvisualization" in value
    ):
        return "visual"

    if (
        "filter" in value
        or "filterpanel" in value
        or "filteringscheme" in value
    ):
        return "filter"

    if "marking" in value:
        return "marking"

    if "parameter" in value:
        return "parameter"

    if "property" in value:
        return "property"

    if "action" in value:
        return "action"

    if "informationlink" in value or "information link" in value:
        return "information_link"

    if "connection" in value:
        return "data_connection"

    if "function" in value or "datafunction" in value:
        return "function"

    if "relationship" in value:
        return "relationship"

    normalized = (kind or "").lower().strip()

    allowed = {
        "table",
        "column",
        "relationship",
        "calculation",
        "script",
        "visual",
        "parameter",
        "filter",
        "marking",
        "property",
        "action",
        "information_link",
        "data_connection",
        "function",
    }

    if normalized in allowed:
        return normalized

    return "property"


# ---------------------------------------------------------------------------
# Rule Engine
# ---------------------------------------------------------------------------

def _build_rule_engine() -> RuleEngine:
    catalog = build_default_rule_catalog()
    return RuleEngine(catalog)


def _safe_proposed_action(value: Any) -> str:

    value = str(value or "").strip().upper()

    if value in {
        "AUTO_TRANSPILE",
        "DAX_MEASURE_MAPPING",
        "MANUAL_REDESIGN",
    }:
        return value

    if "DAX" in value:
        return "DAX_MEASURE_MAPPING"

    if "MANUAL" in value or "REDESIGN" in value:
        return "MANUAL_REDESIGN"

    return "AUTO_TRANSPILE"


def _safe_tier(value: Any) -> str:

    value = str(value or "").strip().upper()

    if value in {
        "GREEN",
        "AMBER",
        "RED",
    }:
        return value

    return "AMBER"


def _safe_confidence(value: Any) -> int:

    try:
        score = int(float(value))
    except (TypeError, ValueError):
        score = 50

    return max(
        0,
        min(100, score),
    )


# ---------------------------------------------------------------------------
# Rule classification
# ---------------------------------------------------------------------------

def _classify_object(
    item: dict[str, Any],
    rule_engine: RuleEngine,
) -> dict[str, Any]:

    # ---------------------------------------------------------------
    # Build the EXISTING InventoryItem model expected by RuleEngine.
    # Do NOT pass the raw dict to rule_engine.classify().
    # ---------------------------------------------------------------

    normalized_item = InventoryItem(
        id=str(item.get("id") or ""),
        name=item.get("name") or "Unnamed",
        type=item.get("type") or "table",
        subType=item.get("subType"),
        sourceContainer=item.get("sourceContainer") or "",
        dataType=item.get("dataType"),
        expressionOrCode=item.get("expressionOrCode"),
        complexityScore=int(item.get("complexityScore") or 1),
        upstreamCount=int(item.get("upstreamCount") or 0),
        downstreamCount=int(item.get("downstreamCount") or 0),
        upstreamDependencies=[],
        downstreamDependencies=[],
        notes=item.get("notes"),
    )

    # ---------------------------------------------------------------
    # Existing RuleEngine expects InventoryItem.
    # ---------------------------------------------------------------

    rule, proposal = rule_engine.classify(normalized_item)

    # ---------------------------------------------------------------
    # Convert RuleProposal into the API response shape.
    # ---------------------------------------------------------------

    return {
        "id": str(item.get("id") or ""),
        "objectId": str(item.get("id") or ""),
        "objectName": item.get("name") or "Unnamed",
        "objectType": normalized_item.type,

        "tier": proposal.tier,

        "confidenceScore": compute_confidence(
            normalized_item,
            proposal.base_confidence,
        ),

        "ruleMatched": proposal.rule_id,

        "reason": proposal.reason,

        "powerBiEquivalent": proposal.power_bi_equivalent,

        "isBlocker": proposal.is_blocker,

        "blockerDetails": proposal.blocker_details,

        "proposedAction": proposal.proposed_action,

        # Traceability
        "_extractorObjectId": item.get("extractorObjectId"),
        "_sourceType": item.get("type"),
        "_sourceSubType": item.get("subType"),
        "_sourceLocator": item.get("sourceLocator"),
        "_expressionOrCode": item.get("expressionOrCode"),
    }


# ---------------------------------------------------------------------------
# Assessment generation
# ---------------------------------------------------------------------------

async def generate_assessment(
    tenant_id: str,
    project_id: str,
    application_id: str,
    snapshot_id: str | None = None,
) -> Dict[str, Any]:

    with SessionLocal() as session:

        set_tenant_context(
            session,
            tenant_id,
        )

        # ---------------------------------------------------------------
        # 1. Resolve exact snapshot
        # ---------------------------------------------------------------

        if snapshot_id:

            snapshot_stmt = (
                select(SnapshotRecord)
                .where(
                    SnapshotRecord.id == snapshot_id,
                    SnapshotRecord.tenant_id == tenant_id,
                    SnapshotRecord.application_id == application_id,
                )
            )

        else:

            snapshot_stmt = (
                select(SnapshotRecord)
                .where(
                    SnapshotRecord.tenant_id == tenant_id,
                    SnapshotRecord.application_id == application_id,
                    SnapshotRecord.is_current.is_(True),
                )
            )

        snapshot = (
            session.execute(snapshot_stmt)
            .scalars()
            .first()
        )

        if not snapshot:

            return {
                "applicationId": application_id,
                "projectId": project_id,
                "snapshotId": snapshot_id,
                "snapshotVersion": None,
                "totalObjects": 0,
                "overallComplexity": "UNKNOWN",
                "averageComplexityScore": 0.0,
                "migrationReadinessScorePct": 0.0,
                "categoryCounts": {
                    "GREEN": 0,
                    "AMBER": 0,
                    "RED": 0,
                },
                "assessments": [],
            }

        # ---------------------------------------------------------------
        # 2. Load objects
        # ---------------------------------------------------------------

        object_stmt = (
            select(ObjectRecord)
            .where(
                ObjectRecord.tenant_id == tenant_id,
                ObjectRecord.snapshot_id == snapshot.id,
            )
        )

        objects = (
            session.execute(object_stmt)
            .scalars()
            .all()
        )

        # ---------------------------------------------------------------
        # 3. Rule engine
        # ---------------------------------------------------------------

        rule_engine = _build_rule_engine()

        assessments: List[Dict[str, Any]] = []

        tier_counts = {
            "GREEN": 0,
            "AMBER": 0,
            "RED": 0,
        }

        complexity_total = 0

        # ---------------------------------------------------------------
        # 4. Assess every object
        # ---------------------------------------------------------------

        for obj in objects:

            canonical = obj.canonical_json or {}

            item = {
                "id": str(obj.id),

                "extractorObjectId": canonical.get(
                    "extractorObjectId"
                ),

                "name": obj.name or "Unnamed",

                "type": obj.kind or "property",

                "subType": obj.sub_type,

                "sourceContainer": obj.source_container,

                "sourceLocator": obj.source_locator,

                "expressionOrCode": obj.expression_or_code,

                "complexityScore": obj.complexity_score or 1,

                "upstreamCount": obj.upstream_count or 0,

                "downstreamCount": obj.downstream_count or 0,

                "upstreamDependencies": canonical.get(
                    "upstreamDependencies",
                    [],
                ),

                "downstreamDependencies": canonical.get(
                    "downstreamDependencies",
                    [],
                ),

                "notes": obj.notes,
            }

            assessed = _classify_object(
                item,
                rule_engine,
            )

            assessments.append(assessed)

            tier = assessed["tier"]

            tier_counts[tier] = (
                tier_counts.get(tier, 0) + 1
            )

            complexity_total += int(
                obj.complexity_score or 1
            )

        # ---------------------------------------------------------------
        # 5. Summary
        # ---------------------------------------------------------------

        total_objects = len(assessments)

        average_complexity = (
            round(
                complexity_total / total_objects,
                2,
            )
            if total_objects
            else 0.0
        )

        green = tier_counts["GREEN"]
        amber = tier_counts["AMBER"]
        red = tier_counts["RED"]

        if total_objects:

            readiness = round(
                (
                    green
                    + amber * 0.5
                )
                / total_objects
                * 100,
                1,
            )

        else:

            readiness = 0.0

        if red > 0:

            overall_complexity = "HIGH_COMPLEXITY"

        elif amber > 0:

            overall_complexity = "MODERATE_COMPLEXITY"

        elif total_objects > 0:

            overall_complexity = "LOW_COMPLEXITY"

        else:

            overall_complexity = "UNKNOWN"

        return {
            "applicationId": application_id,
            "projectId": project_id,

            "snapshotId": str(snapshot.id),
            "snapshotVersion": snapshot.version,

            "totalObjects": total_objects,

            "overallComplexity": overall_complexity,

            "averageComplexityScore": average_complexity,

            "migrationReadinessScorePct": readiness,

            "categoryCounts": tier_counts,

            "assessments": assessments,
        }