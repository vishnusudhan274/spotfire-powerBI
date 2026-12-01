from typing import Any
from app.models import InventoryItem, DependencyRef, ObjectType

_TYPE_MAP: dict[str, ObjectType] = {
    "TABLE": "table", "COLUMN": "column", "RELATIONSHIP": "relationship",
    "CALCULATED_COLUMN": "calculation", "CALCULATED_MEASURE": "calculation", "EXPRESSION": "calculation",
    "VISUALIZATION": "visual", "FILTER": "filter", "MARKING": "marking",
    "PROPERTY": "property", "ACTION": "action",
    "INFORMATION_LINK": "information_link", "DATA_CONNECTION": "data_connection",
    "SCRIPT": "script", "FUNCTION": "function",
}

_SUBTYPE_LABEL: dict[str, str] = {
    "CALCULATED_COLUMN": "Calculated Column",
    "CALCULATED_MEASURE": "Calculated Measure",
    "EXPRESSION": "Expression",
}


def _map_dependency(raw_dep: dict[str, Any]) -> DependencyRef:
    raw_type = str(raw_dep.get("object_type", "TABLE")).upper()
    return DependencyRef(
        id=raw_dep.get("canonical_object_id", raw_dep.get("id", "unknown")),
        name=raw_dep.get("name", "Unknown"),
        type=_TYPE_MAP.get(raw_type, "table"),
    )


def adapt_shama_item(raw: dict[str, Any]) -> InventoryItem:
    raw_type = str(raw.get("object_type", "TABLE")).upper()
    mapped_type = _TYPE_MAP.get(raw_type, "table")

    outcome: str = raw.get("outcome", "READ")
    outcome_note = None if outcome == "READ" else f"Extraction outcome: {outcome}"

    upstream_raw = raw.get("upstream_dependencies", []) or []
    downstream_raw = raw.get("downstream_dependencies", []) or []

    return InventoryItem(
        id=raw["canonical_object_id"],
        name=raw.get("name", raw["canonical_object_id"]),
        type=mapped_type,
        subType=_SUBTYPE_LABEL.get(raw_type) or raw.get("sub_type"),
        sourceContainer=raw.get("source_container", "Unknown container"),
        dataType=raw.get("data_type"),
        expressionOrCode=raw.get("expression") or raw.get("code"),
        complexityScore=raw.get("complexity_score", 5),
        upstreamCount=len(upstream_raw),
        downstreamCount=len(downstream_raw),
        upstreamDependencies=[_map_dependency(d) for d in upstream_raw],
        downstreamDependencies=[_map_dependency(d) for d in downstream_raw],
        notes=outcome_note or raw.get("notes"),
    )


def adapt_shama_payload(payload: dict[str, Any]) -> list[InventoryItem]:
    raw_items = payload.get("items", [])
    return [adapt_shama_item(item) for item in raw_items]