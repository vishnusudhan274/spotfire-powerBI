from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from typing import Any


SPOTFIRE_NS = "http://www.spotfire.com/schemas/Document1.0.xsd"

NS = {
    "s": SPOTFIRE_NS,
}


# ---------------------------------------------------------------------------
# XML helpers
# ---------------------------------------------------------------------------

def _local_name(tag: str) -> str:
    """Return XML tag name without namespace."""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _text(value: Any) -> str | None:
    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    return value


def _safe_int(value: str | None) -> int | None:
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _stable_id(prefix: str, *parts: str) -> str:
    """
    Deterministic inventory ID.

    The persisted Spotfire object ID is intentionally included by callers.
    This makes the extracted ID stable for the same DXP object.
    """
    raw = "|".join(str(p) for p in parts)

    digest = hashlib.sha256(
        raw.encode("utf-8", errors="ignore")
    ).hexdigest()

    return f"{prefix}-{digest[:16]}"


def _element_values(element: ET.Element) -> list[str]:
    """
    Collect useful values from a Spotfire persistence element.

    Spotfire persistence can store values in:

        <Value Value="123"/>

    or nested text/value structures.
    """
    values: list[str] = []

    direct_value = element.get("Value")

    if direct_value:
        values.append(direct_value)

    direct_text = (element.text or "").strip()

    if direct_text:
        values.append(direct_text)

    for child in element.iter():
        if child is element:
            continue

        value = child.get("Value")

        if value:
            values.append(value)

        text = (child.text or "").strip()

        if text:
            values.append(text)

    seen: set[str] = set()
    result: list[str] = []

    for value in values:
        value = value.strip()

        if not value:
            continue

        if value not in seen:
            seen.add(value)
            result.append(value)

    return result


def _collect_fields(
    obj: ET.Element,
) -> dict[str, list[str]]:
    """
    Convert persisted Spotfire Field elements into:

        {
            "FieldName": ["value1", "value2"]
        }

    All values are retained because some fields contain persisted
    object references rather than display values.
    """
    fields: dict[str, list[str]] = {}

    for element in obj.iter():
        if _local_name(element.tag) != "Field":
            continue

        name = element.get("Name")

        if not name:
            continue

        values = _element_values(element)

        if not values:
            continue

        fields.setdefault(name, []).extend(values)

    return fields


def _first(
    fields: dict[str, list[str]],
    *names: str,
) -> str | None:
    """Return the first useful value from the supplied field names."""
    for name in names:
        values = fields.get(name)

        if not values:
            continue

        for value in values:
            value = value.strip()

            if value:
                return value

    return None


def _all(
    fields: dict[str, list[str]],
    *names: str,
) -> list[str]:
    result: list[str] = []

    for name in names:
        for value in fields.get(name, []):
            value = value.strip()

            if value and value not in result:
                result.append(value)

    return result


def _field_values_containing(
    fields: dict[str, list[str]],
    *tokens: str,
) -> list[str]:
    """
    Find field values where the field name contains one of the supplied
    tokens.

    This is useful because different Spotfire versions can persist
    semantically similar properties under slightly different field names.
    """
    result: list[str] = []

    lowered_tokens = tuple(
        token.lower()
        for token in tokens
    )

    for field_name, values in fields.items():
        lowered_name = field_name.lower()

        if not any(
            token in lowered_name
            for token in lowered_tokens
        ):
            continue

        for value in values:
            value = value.strip()

            if value and value not in result:
                result.append(value)

    return result


# ---------------------------------------------------------------------------
# Spotfire object/type resolution
# ---------------------------------------------------------------------------

def _build_type_map(
    root: ET.Element,
) -> dict[str, str]:
    """
    Build:

        persisted TypeObject ID -> FullTypeName

    Example:

        "79" -> "Spotfire.Dxp.Data.DataTable"
    """
    result: dict[str, str] = {}

    for type_object in root.iter():
        if _local_name(type_object.tag) != "TypeObject":
            continue

        object_id = type_object.get("Id")
        full_type = type_object.get("FullTypeName")

        if object_id and full_type:
            result[object_id] = full_type

    return result


def _build_object_map(
    root: ET.Element,
) -> dict[str, ET.Element]:
    """
    Build:

        persisted Object ID -> XML Object element
    """
    result: dict[str, ET.Element] = {}

    for element in root.iter():
        if _local_name(element.tag) != "Object":
            continue

        object_id = element.get("Id")

        if object_id:
            result[object_id] = element

    return result


def _resolve_type(
    obj: ET.Element,
    type_map: dict[str, str],
) -> str:
    """
    Resolve a persisted Spotfire object's FullTypeName.

    Supports both direct TypeObject and TypeRef persistence.
    """

    # Direct TypeObject / TypeRef under Type.
    for child in obj:
        if _local_name(child.tag) != "Type":
            continue

        for type_child in child:
            local = _local_name(type_child.tag)

            if local == "TypeObject":
                full_type = type_child.get("FullTypeName")

                if full_type:
                    return full_type

            elif local == "TypeRef":
                reference = type_child.get("Value")

                if reference and reference in type_map:
                    return type_map[reference]

    # Recursive fallback.
    for element in obj.iter():
        local = _local_name(element.tag)

        if local == "TypeObject":
            full_type = element.get("FullTypeName")

            if full_type:
                return full_type

        elif local == "TypeRef":
            reference = element.get("Value")

            if reference and reference in type_map:
                return type_map[reference]

    return ""


# ---------------------------------------------------------------------------
# Human-readable value extraction
# ---------------------------------------------------------------------------

def _looks_like_persisted_reference(
    value: str,
) -> bool:
    """
    Numeric values are normally persisted Spotfire object references.

    We therefore do not treat them as human-readable names.
    """
    return bool(
        re.fullmatch(
            r"-?\d+",
            value.strip(),
        )
    )


def _is_reasonable_display_value(
    value: str,
) -> bool:
    value = value.strip()

    if not value:
        return False

    if _looks_like_persisted_reference(value):
        return False

    if len(value) > 500:
        return False

    return True


def _extract_name(
    fields: dict[str, list[str]],
) -> str | None:
    """
    Recover a human-readable persisted name when available.

    Explicit naming fields are preferred.

    We also support fields whose names contain common naming terms,
    but we never convert numeric persisted references into names.
    """

    candidates = _all(
        fields,
        "Name",
        "DisplayName",
        "Title",
        "ManualDisplayName",
        "DocumentName",
        "Label",
        "Caption",
        "VisualizationName",
        "DataTableName",
        "ColumnName",
    )

    # Version-tolerant fallback.
    candidates.extend(
        _field_values_containing(
            fields,
            "displayname",
            "visualizationname",
            "datatablename",
            "columnname",
        )
    )

    seen: set[str] = set()

    for value in candidates:
        value = value.strip()

        if value in seen:
            continue

        seen.add(value)

        if _is_reasonable_display_value(value):
            return value

    return None


def _extract_expression(
    fields: dict[str, list[str]],
) -> str | None:
    """
    Extract only genuine expression/calculation/code content.

    Do not treat persisted TypeRef, ObjectRef, DocumentNodeId,
    GUIDs, numeric persistence IDs, or generic Source/Text values
    as expressions.
    """

    candidates = _all(
        fields,
        "Expression",
        "PreProcessedExpression",
        "ExpressionText",
        "ExpressionTexts",
        "CalculatedExpression",
        "CalculationExpression",
        "ScriptCode",
        "Code",
    )

    candidates.extend(
        _field_values_containing(
            fields,
            "expression",
            "formula",
            "calculation",
        )
    )

    seen: set[str] = set()

    for value in candidates:
        value = value.strip()

        if not value or value in seen:
            continue

        seen.add(value)

        # Ignore GUID/document-node IDs.
        if re.fullmatch(
            r"[0-9a-fA-F]{8}-"
            r"[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{12}",
            value,
        ):
            continue

        # Ignore numeric persisted Spotfire object IDs.
        if re.fullmatch(
            r"-?\d+",
            value,
        ):
            continue

        # Ignore explicit ObjectRef-style values.
        if value.startswith("ObjectRef"):
            continue

        if len(value) > 1:
            return value

    return None


def _extract_script_code(
    obj: ET.Element,
) -> str | None:
    """
    Search a persisted script object for actual source-like text.

    We do not assume IronPython merely because the object is a script.
    """
    candidates: list[str] = []

    for element in obj.iter():
        local = _local_name(element.tag).lower()

        if not any(
            token in local
            for token in (
                "script",
                "code",
                "source",
                "text",
            )
        ):
            continue

        text = (element.text or "").strip()

        if len(text) > 10:
            candidates.append(text)

        value = element.get("Value")

        if value and len(value.strip()) > 10:
            candidates.append(value.strip())

    seen: set[str] = set()
    unique_candidates: list[str] = []

    for value in candidates:
        if value not in seen:
            seen.add(value)
            unique_candidates.append(value)

    # Prefer something that looks like actual source code.
    for value in unique_candidates:
        lowered = value.lower()

        if (
            "import " in lowered
            or "from " in lowered
            or "def " in lowered
            or "document." in lowered
            or "spotfire" in lowered
            or "python" in lowered
        ):
            return value

    return (
        unique_candidates[0]
        if unique_candidates
        else None
    )


def _extract_source_description(
    fields: dict[str, list[str]],
) -> str | None:
    return _first(
        fields,
        "FilePath",
        "ConnectionString",
        "DataSource",
        "Source",
        "Path",
        "FileName",
        "WorkSheetName",
    )


# ---------------------------------------------------------------------------
# Dependency extraction
# ---------------------------------------------------------------------------

def _extract_reference_ids(
    obj: ET.Element,
    object_map: dict[str, ET.Element],
) -> list[str]:
    """
    Collect persisted numeric Object IDs referenced by this object.

    We deliberately avoid treating every numeric value as a dependency.

    Explicit reference XML nodes are accepted.

    In addition, certain Spotfire persisted Field names are known to
    represent object relationships, for example:

        DataTable
        CurrentVisual
        FilteringScheme
        FilterHandle
        Visual
        Visualization
        ModReference

    A numeric value is only accepted when it also exists in object_map.

    TypeRef is intentionally NOT treated as an object dependency because
    TypeRef normally points to a persisted type definition, not an
    application object.
    """

    refs: list[str] = []

    explicit_reference_tags = {
        "objectref",
        "reference",
        "crossreference",
        "persistedzombiecrossreference",
    }

    for element in obj.iter():
        local = _local_name(element.tag).lower()

        if local not in explicit_reference_tags:
            continue

        value = element.get("Value")

        if not value:
            value = element.get("Id")

        if not value:
            continue

        value = value.strip()

        if value in object_map and value not in refs:
            refs.append(value)

    # Field-based persisted references.
    reference_field_tokens = (
        "datatable",
        "currentvisual",
        "filteringscheme",
        "filterhandle",
        "visualization",
        "visual",
        "modreference",
        "filtercollection",
        "relatedobject",
        "sourceobject",
        "targetobject",
        "parentobject",
    )

    for element in obj.iter():
        if _local_name(element.tag) != "Field":
            continue

        field_name = (
            element.get("Name") or ""
        ).lower()

        if not any(
            token in field_name
            for token in reference_field_tokens
        ):
            continue

        values = _element_values(element)

        for value in values:
            value = value.strip()

            if not _looks_like_persisted_reference(value):
                continue

            if value not in object_map:
                continue

            if value not in refs:
                refs.append(value)

    return refs


# ---------------------------------------------------------------------------
# Object classification
# ---------------------------------------------------------------------------

def _is_type(
    full_type: str,
    *names: str,
) -> bool:
    return any(
        name in full_type
        for name in names
    )


def _is_concrete_visual_type(
    full_type: str,
) -> bool:
    """
    Return True only for actual visualization objects.

    Spotfire persists many helper/support objects under the Visuals
    namespace. These should NOT become separate migration visuals.

    We therefore whitelist actual visualization types.
    """

    concrete_types = {
        "Spotfire.Dxp.Application.Visual",
        "Spotfire.Dxp.Application.Visuals.TablePlot",
        "Spotfire.Dxp.Application.Visuals.CrossTablePlot",
        "Spotfire.Dxp.Application.Visuals.ScatterPlot",
        "Spotfire.Dxp.Application.Visuals.BarChart",
        "Spotfire.Dxp.Application.Visuals.LineChart",
        "Spotfire.Dxp.Application.Visuals.CombinationChart",
        "Spotfire.Dxp.Application.Visuals.HeatMap",
        "Spotfire.Dxp.Application.Visuals.PieChart",
        "Spotfire.Dxp.Application.Visuals.BoxPlot",
        "Spotfire.Dxp.Application.Visuals.MapChart",
        "Spotfire.Dxp.Application.Visuals.Treemap",
        "Spotfire.Dxp.Application.Visuals.Histogram",
        "Spotfire.Dxp.Application.Visuals.PercentageChart",
        "Spotfire.Dxp.Application.Visuals.WaterfallChart",
        "Spotfire.Dxp.Application.Visuals.KPIChart",
        "Spotfire.Dxp.Application.Visuals.ProfileChart",
        "Spotfire.Dxp.Application.Visuals.ParallelCoordinatePlot",
        "Spotfire.Dxp.Application.Visuals.ParetoChart",
        "Spotfire.Dxp.Application.Visuals.TreeMapPlot",
        "Spotfire.Dxp.Application.Visuals.DetailsOnDemandTablePlot",
    }

    if full_type in concrete_types:
        return True

    helper_tokens = (
        "VisualizationData",
        "VisualizationFilteringCollection",
        "VisualizationFilteringReference",
        "VisualizationSubsetCollection",
        "DefaultVisualizationSubset",
        "VisualizationRelations",
        "VisibleColumnCollection",
        "SortColumnCollection",
        "AxisConfiguration",
        "CategoricalAxis",
        "ContinuousAxis",
        "ColorAxis",
        "Legend",
        "Scale",
        "Formatting",
        "PropertyCollection",
    )

    if any(
        token in full_type
        for token in helper_tokens
    ):
        return False

    return False


def _make_item(
    *,
    prefix: str,
    name: str,
    kind: str,
    subtype: str,
    filename: str,
    locator: str,
    persisted_object_id: str | None = None,
    expression_or_code: str | None = None,
    source_container: str | None = None,
    complexity_score: int = 3,
    notes: str | None = None,
) -> dict[str, Any]:
    """
    Create the canonical extractor representation.

    persistedObjectId is retained as extraction evidence. The current
    inventory database schema does not yet persist it as a separate column,
    but keeping it here makes later ID reconciliation possible.
    """

    stable_parts = [
        filename,
        persisted_object_id or locator,
        kind,
    ]

    return {
        "id": _stable_id(
            prefix,
            *stable_parts,
        ),
        "name": name,
        "type": kind,
        "subType": subtype,
        "sourceContainer": (
            source_container
            or "AnalysisDocument.xml"
        ),
        "sourceLocator": locator,
        "persistedObjectId": (
            persisted_object_id
        ),
        "expressionOrCode": (
            expression_or_code
        ),
        "complexityScore": (
            complexity_score
        ),
        "upstreamCount": 0,
        "downstreamCount": 0,
        "upstreamDependencies": [],
        "downstreamDependencies": [],
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Main DXP extractor
# ---------------------------------------------------------------------------

def extract_dxp_metadata(
    file_bytes: bytes,
    filename: str,
) -> list[dict[str, Any]]:
    """
    Production-oriented Spotfire DXP metadata extraction.

    Extracts only evidence that can be established from the DXP.

    Supported categories include:

    - DataTables
    - DataColumns
    - Calculations
    - Concrete visualizations
    - Spotfire Visualization Mods
    - Filters
    - Filtering Schemes
    - Spotfire scripts
    - Embedded Python source files
    - Data-source metadata

    Important behavior:

    - Requires a valid .dxp ZIP archive.
    - Requires AnalysisDocument.xml.
    - Resolves persisted TypeObject / TypeRef structures.
    - Does not fabricate inventory from the filename.
    - Does not assume a script language without evidence.
    - Does not treat internal visualization support objects as visuals.
    - Does not report success if zero supported objects are extracted.
    """

    if not file_bytes:
        raise ValueError(
            "Uploaded DXP file is empty."
        )

    if not filename.lower().endswith(".dxp"):
        raise ValueError(
            f"Unsupported file type '{filename}'. "
            "Expected a .dxp Spotfire file."
        )

    # ------------------------------------------------------------------
    # Open DXP archive.
    # ------------------------------------------------------------------

    try:
        archive = zipfile.ZipFile(
            io.BytesIO(file_bytes)
        )
    except zipfile.BadZipFile as exc:
        raise ValueError(
            "The uploaded .dxp file is not a valid Spotfire ZIP archive."
        ) from exc

    with archive as z:
        names = z.namelist()

        if "AnalysisDocument.xml" not in names:
            raise ValueError(
                "Invalid Spotfire DXP: AnalysisDocument.xml was not found."
            )

        try:
            analysis_xml = z.read(
                "AnalysisDocument.xml"
            )
        except KeyError as exc:
            raise ValueError(
                "Unable to read AnalysisDocument.xml from the DXP."
            ) from exc

    # ------------------------------------------------------------------
    # Parse XML.
    # ------------------------------------------------------------------

    try:
        root = ET.fromstring(
            analysis_xml
        )
    except ET.ParseError as exc:
        raise ValueError(
            "AnalysisDocument.xml is not valid XML."
        ) from exc

    type_map = _build_type_map(root)
    object_map = _build_object_map(root)

    items: list[dict[str, Any]] = []

    # Persisted Spotfire Object ID -> inventory ID.
    persisted_to_inventory: dict[str, str] = {}

    # Inventory ID -> candidate persisted references.
    candidate_refs: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    # Walk persisted objects.
    # ------------------------------------------------------------------

    for object_id, obj in object_map.items():

        full_type = _resolve_type(
            obj,
            type_map,
        )

        if not full_type:
            continue

        fields = _collect_fields(obj)

        locator = (
            f"{filename}::Object[{object_id}]"
        )

        full_type_lower = full_type.lower()

        # ==============================================================
        # DATA TABLE
        # ==============================================================

        if (
            _is_type(
                full_type,
                "Spotfire.Dxp.Data.DataTable",
            )
            and "collection" not in full_type_lower
        ):
            name = _extract_name(fields)

            if not name:
                name = (
                    f"DataTable_{object_id}"
                )

            source = _extract_source_description(
                fields
            )

            notes_parts = [
                "Spotfire DataTable extracted from "
                f"persisted object {object_id}."
            ]

            if source:
                notes_parts.append(
                    f"Source metadata: {source}"
                )

            item = _make_item(
                prefix="tbl",
                name=name,
                kind="table",
                subtype="Spotfire Data Table",
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                source_container="AnalysisDocument.xml",
                complexity_score=3,
                notes=" ".join(notes_parts),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # DATA COLUMN
        # ==============================================================

        if (
            _is_type(
                full_type,
                "Spotfire.Dxp.Data.DataColumn",
            )
            and "collection" not in full_type_lower
        ):
            name = _extract_name(fields)

            if not name:
                name = (
                    f"DataColumn_{object_id}"
                )

            data_type = _first(
                fields,
                "DataType",
                "ColumnType",
            )

            subtype = (
                "Spotfire Data Column"
            )

            if data_type:
                subtype = (
                    "Spotfire Data Column "
                    f"({data_type})"
                )

            expression = _extract_expression(
                fields
            )

            notes = (
                "Spotfire DataColumn extracted from "
                f"persisted object {object_id}."
            )

            item = _make_item(
                prefix="col",
                name=name,
                kind="column",
                subtype=subtype,
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                expression_or_code=expression,
                source_container="AnalysisDocument.xml",
                complexity_score=(
                    2
                    if not expression
                    else 4
                ),
                notes=notes,
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # CALCULATIONS
        # ==============================================================

        if _is_type(
            full_type,
            "Spotfire.Dxp.Data.Calculation",
            "Spotfire.Dxp.Application.Calculations.Calculation",
        ):
            expression = _extract_expression(
                fields
            )

            if not expression:
                expression = _extract_script_code(
                    obj
                )

            name = _extract_name(fields)

            if not name:
                name = (
                    f"Calculation_{object_id}"
                )

            expression_lower = (
                expression or ""
            ).lower()

            complexity = 4

            if any(
                token in expression_lower
                for token in (
                    "over(",
                    "intersect",
                    "allprevious",
                    "then",
                    "node navigation",
                )
            ):
                complexity = 6

            item = _make_item(
                prefix="calc",
                name=name,
                kind="calculation",
                subtype="Spotfire Calculation",
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                expression_or_code=expression,
                source_container="Document Schema",
                complexity_score=complexity,
                notes=(
                    "Real Spotfire calculation extracted from "
                    f"persisted object {object_id}."
                ),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # CONCRETE VISUALIZATIONS
        # ==============================================================

        if _is_concrete_visual_type(
            full_type
        ):
            name = _extract_name(fields)

            if not name:
                name = (
                    f"{full_type.rsplit('.', 1)[-1]}"
                    f"_{object_id}"
                )

            visual_type = (
                full_type.rsplit(".", 1)[-1]
            )

            item = _make_item(
                prefix="vis",
                name=name,
                kind="visual",
                subtype=visual_type,
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                source_container="Visual Layout",
                complexity_score=4,
                notes=(
                    "Real Spotfire visualization type: "
                    f"{full_type}."
                ),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # SPOTFIRE MOD VISUALIZATION
        # ==============================================================

        if _is_type(
            full_type,
            "Spotfire.Dxp.Application.Mods.ModVisualization",
            "Spotfire.Dxp.Application.Mods.ManagedVisualizationMod",
        ):
            name = _extract_name(fields)

            metadata = _first(
                fields,
                "Metadata",
            )

            mod_id = _first(
                fields,
                "ModId",
            )

            parsed_metadata: dict[str, Any] = {}

            if metadata:
                try:
                    parsed = json.loads(
                        metadata
                    )

                    if isinstance(
                        parsed,
                        dict,
                    ):
                        parsed_metadata = parsed

                except (
                    json.JSONDecodeError,
                    TypeError,
                ):
                    parsed_metadata = {}

            if not name:
                name = (
                    parsed_metadata.get("name")
                    or parsed_metadata.get("id")
                    or mod_id
                )

            if not name:
                name = (
                    f"SpotfireMod_{object_id}"
                )

            notes_parts = [
                "Spotfire visualization Mod extracted "
                f"from object {object_id}."
            ]

            if mod_id:
                notes_parts.append(
                    f"ModId: {mod_id}"
                )

            if metadata:
                notes_parts.append(
                    f"Metadata: {metadata[:500]}"
                )

            item = _make_item(
                prefix="vismod",
                name=str(name),
                kind="visual",
                subtype="Spotfire Visualization Mod",
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                source_container="Visual Layout",
                complexity_score=5,
                notes=" ".join(notes_parts),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # FILTERS
        # ==============================================================

        if _is_type(
            full_type,
            "Spotfire.Dxp.Application.Filters.FilterPanel",
            "Spotfire.Dxp.Application.Filters.RangeFilter",
            "Spotfire.Dxp.Application.Filters.FilterHandle",
        ):
            name = _extract_name(fields)

            if not name:
                name = (
                    f"{full_type.rsplit('.', 1)[-1]}"
                    f"_{object_id}"
                )

            filter_type = (
                full_type.rsplit(".", 1)[-1]
            )

            item = _make_item(
                prefix="filter",
                name=name,
                kind="filter",
                subtype=filter_type,
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                source_container="Filtering",
                complexity_score=3,
                notes=(
                    "Real Spotfire filtering object: "
                    f"{full_type}."
                ),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # FILTERING SCHEMES
        # ==============================================================

        if _is_type(
            full_type,
            "Spotfire.Dxp.Application.Filters.FilteringScheme",
            "Spotfire.Dxp.Application.Filters.FilteringSchemeCollection",
        ):
            name = _extract_name(fields)

            if not name:
                name = (
                    f"FilteringScheme_{object_id}"
                )

            item = _make_item(
                prefix="scheme",
                name=name,
                kind="filter_scheme",
                subtype="Spotfire Filtering Scheme",
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                source_container="Filtering",
                complexity_score=2,
                notes=(
                    "Real Spotfire filtering scheme object: "
                    f"{full_type}."
                ),
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

        # ==============================================================
        # SCRIPTS
        # ==============================================================

        if _is_type(
            full_type,
            "Spotfire.Dxp.Application.Scripting.ManagedScriptDefinition",
            "Spotfire.Dxp.Application.Scripting.ScriptManager",
        ):
            code = _extract_script_code(
                obj
            )

            name = _extract_name(fields)

            if not name:
                name = (
                    f"Script_{object_id}"
                )

            lowered = (
                code or ""
            ).lower()

            if "ironpython" in lowered:
                script_subtype = "IronPython"

            elif "python" in lowered:
                script_subtype = "Python"

            elif (
                "javascript" in lowered
                or "function(" in lowered
            ):
                script_subtype = "JavaScript"

            else:
                script_subtype = (
                    "Spotfire Managed Script"
                )

            complexity = (
                8
                if code
                else 6
            )

            if code:
                note = (
                    "Real Spotfire scripting object: "
                    f"{full_type}. Script source extracted."
                )

            else:
                note = (
                    "Real Spotfire scripting object: "
                    f"{full_type}. Script definition detected, "
                    "but executable source was not directly "
                    "recoverable from this XML object."
                )

            item = _make_item(
                prefix="script",
                name=name,
                kind="script",
                subtype=script_subtype,
                filename=filename,
                locator=locator,
                persisted_object_id=object_id,
                expression_or_code=code,
                source_container="Spotfire Scripting",
                complexity_score=complexity,
                notes=note,
            )

            items.append(item)

            persisted_to_inventory[
                object_id
            ] = item["id"]

            candidate_refs[
                item["id"]
            ] = _extract_reference_ids(
                obj,
                object_map,
            )

            continue

    # ------------------------------------------------------------------
    # Direct Python files inside the DXP archive.
    # ------------------------------------------------------------------

    with zipfile.ZipFile(
        io.BytesIO(file_bytes)
    ) as z:

        for archive_name in z.namelist():

            if not archive_name.lower().endswith(
                ".py"
            ):
                continue

            try:
                code_bytes = z.read(
                    archive_name
                )

                code = code_bytes.decode(
                    "utf-8",
                    errors="replace",
                ).strip()

            except Exception:
                code = ""

            script_name = (
                archive_name.rsplit(
                    "/",
                    1,
                )[-1]
            )

            item = _make_item(
                prefix="scriptfile",
                name=script_name,
                kind="script",
                subtype="Python Script File",
                filename=filename,
                locator=(
                    f"{filename}::{archive_name}"
                ),
                persisted_object_id=None,
                expression_or_code=(
                    code or None
                ),
                source_container=archive_name,
                complexity_score=8,
                notes=(
                    "Python source file directly embedded "
                    "in the DXP archive."
                ),
            )

            items.append(item)

    # ------------------------------------------------------------------
    # Resolve dependencies conservatively.
    #
    # Only references to extracted objects are turned into inventory
    # dependencies.
    # ------------------------------------------------------------------

    item_by_id = {
        item["id"]: item
        for item in items
    }

    for item in items:

        refs = candidate_refs.get(
            item["id"],
            [],
        )

        resolved: list[str] = []

        for ref in refs:

            target_inventory_id = (
                persisted_to_inventory.get(
                    ref
                )
            )

            if not target_inventory_id:
                continue

            if target_inventory_id == item["id"]:
                continue

            if target_inventory_id not in resolved:
                resolved.append(
                    target_inventory_id
                )

        item["upstreamDependencies"] = resolved

        item["upstreamCount"] = len(
            resolved
        )

    # ------------------------------------------------------------------
    # Derive reverse downstream dependencies.
    # ------------------------------------------------------------------

    for item in items:

        for upstream_id in item.get(
            "upstreamDependencies",
            [],
        ):

            upstream_item = item_by_id.get(
                upstream_id
            )

            if not upstream_item:
                continue

            downstream = upstream_item.setdefault(
                "downstreamDependencies",
                [],
            )

            if item["id"] not in downstream:
                downstream.append(
                    item["id"]
                )

    for item in items:

        item["downstreamCount"] = len(
            item.get(
                "downstreamDependencies",
                [],
            )
        )

    # ------------------------------------------------------------------
    # Archive-level metadata evidence.
    #
    # This does not create an object from metadata alone.
    # ------------------------------------------------------------------

    with zipfile.ZipFile(
        io.BytesIO(file_bytes)
    ) as z:

        try:
            metadata_xml = z.read(
                "Metadata.xml"
            ).decode(
                "utf-8",
                errors="replace",
            )

        except KeyError:
            metadata_xml = ""

        source_paths = re.findall(
            r"(?:[A-Za-z]:[\\/]+|/)"
            r"[^<\"']+?\."
            r"(?:xlsx|xls|csv|txt)",
            metadata_xml,
            flags=re.IGNORECASE,
        )

        if source_paths:

            source_note = (
                "Archive metadata references source file(s): "
                + ", ".join(
                    source_paths[:5]
                )
            )

            for item in items:

                if item["type"] != "table":
                    continue

                existing = (
                    item.get("notes")
                    or ""
                )

                if source_note not in existing:
                    item["notes"] = (
                        f"{existing} {source_note}"
                    ).strip()

    # ------------------------------------------------------------------
    # Final validation.
    # ------------------------------------------------------------------

    if not items:
        raise ValueError(
            "Spotfire DXP extraction produced zero supported inventory "
            "objects. The file was not marked as successfully extracted "
            "because no reliable DataTable, DataColumn, Calculation, "
            "Visualization, Filter, Filtering Scheme, or Script object "
            "could be identified."
        )

    # ------------------------------------------------------------------
    # Extraction summary.
    # ------------------------------------------------------------------

    counts: dict[str, int] = {}

    for item in items:

        kind = item["type"]

        counts[kind] = (
            counts.get(kind, 0) + 1
        )

    print(
        "[UploadService] Real DXP extraction:",
        filename,
        "| objects:",
        len(items),
        "| counts:",
        counts,
    )

    return items
