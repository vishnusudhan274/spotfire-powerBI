from __future__ import annotations

from typing import Any
import uuid

from sqlalchemy import select, update, insert

from app.db import SessionLocal
from app.db_models import ApplicationRecord, ObjectRecord, SnapshotRecord
from app.rls import set_tenant_context


def _dependency_id(item: dict[str, Any]) -> str | None:
    """
    Return the stable extractor-side ID for an inventory item.

    The DXP extractor creates deterministic IDs such as:
      tbl-...
      col-...
      vis-...
      filter-...

    PostgreSQL ObjectRecord.id is a UUID, so we preserve the extractor ID
    separately and maintain a mapping between extractor IDs and DB UUIDs.
    """
    value = item.get("id")

    if value is None:
        return None

    value = str(value).strip()
    return value or None


def _translate_dependencies(
    dependencies: Any,
    extractor_to_db_id: dict[str, str],
) -> list[str]:
    """
    Convert extractor dependency IDs into PostgreSQL ObjectRecord UUIDs.

    Unknown dependency IDs are retained rather than silently discarded.
    This is important because the extractor may intentionally report a
    reference to an object that was not extracted into the supported
    inventory catalog.
    """
    if not isinstance(dependencies, list):
        return []

    translated: list[str] = []

    for dependency in dependencies:
        if dependency is None:
            continue

        dependency_id = str(dependency).strip()
        if not dependency_id:
            continue

        translated.append(
            extractor_to_db_id.get(dependency_id, dependency_id)
        )

    return translated


async def save_inventory(
    tenant_id: str,
    project_id: str,
    application_id: str,
    items: list[dict[str, Any]],
) -> str:
    """
    Persist a new canonical inventory snapshot.

    Important ID handling:
      1. The extractor generates deterministic IDs for DXP objects.
      2. PostgreSQL ObjectRecord.id remains a real database UUID.
      3. The extractor ID is stored as canonical_json["extractorObjectId"].
      4. Dependency references are translated from extractor IDs to the
         corresponding PostgreSQL ObjectRecord UUIDs whenever possible.

    This keeps the inventory graph stable across the extraction/database
    boundary without pretending that the extractor ID is a database UUID.
    """

    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        # ---------------------------------------------------------------
        # 1. Ensure the application exists
        # ---------------------------------------------------------------
        app_record = session.execute(
            select(ApplicationRecord).where(
                ApplicationRecord.id == application_id,
                ApplicationRecord.tenant_id == tenant_id,
            )
        ).scalar_one_or_none()

        if not app_record:
            app_record = ApplicationRecord(
                id=application_id,
                tenant_id=tenant_id,
                project_id=project_id,
                name=application_id,
            )
            session.add(app_record)
            session.flush()

        # ---------------------------------------------------------------
        # 2. Mark all previous snapshots as non-current
        # ---------------------------------------------------------------
        session.execute(
            update(SnapshotRecord)
            .where(
                SnapshotRecord.tenant_id == tenant_id,
                SnapshotRecord.application_id == application_id,
            )
            .values(is_current=False)
        )

        # ---------------------------------------------------------------
        # 3. Determine next snapshot version
        # ---------------------------------------------------------------
        last_version = session.execute(
            select(SnapshotRecord.version)
            .where(
                SnapshotRecord.tenant_id == tenant_id,
                SnapshotRecord.application_id == application_id,
            )
            .order_by(SnapshotRecord.version.desc())
        ).scalars().first()

        next_version = (last_version or 0) + 1

        # ---------------------------------------------------------------
        # 4. Create the new canonical snapshot
        # ---------------------------------------------------------------
        snapshot = SnapshotRecord(
            tenant_id=tenant_id,
            project_id=project_id,
            application_id=application_id,
            kind="CANONICAL",
            version=next_version,
            is_current=True,
        )

        session.add(snapshot)
        session.flush()

        # ---------------------------------------------------------------
        # 5. Pre-generate UUIDs for all items in-memory.
        #    Map extractor ID -> database UUID before insertion to eliminate
        #    per-row network roundtrips over cloud/serverless connections.
        # ---------------------------------------------------------------
        extractor_to_db_id: dict[str, str] = {}
        item_uuids: list[str] = []

        for item in items:
            db_id = str(uuid.uuid4())
            item_uuids.append(db_id)
            extractor_id = _dependency_id(item)
            if extractor_id:
                extractor_to_db_id[extractor_id] = db_id

        # ---------------------------------------------------------------
        # 6. Build ObjectRecord rows with dependencies pre-resolved.
        # ---------------------------------------------------------------
        records_to_insert: list[dict[str, Any]] = []

        for item, db_id in zip(items, item_uuids):
            extractor_id = _dependency_id(item)
            upstream = item.get("upstreamDependencies", [])
            downstream = item.get("downstreamDependencies", [])

            canonical_json = {
                # Stable identity from the DXP extraction layer.
                "extractorObjectId": extractor_id,

                # Original counts reported by the extractor.
                "extractedUpstreamCount": item.get("upstreamCount", 0),
                "extractedDownstreamCount": item.get("downstreamCount", 0),

                # Database-resolved dependency graph.
                "upstreamDependencies": _translate_dependencies(
                    upstream,
                    extractor_to_db_id,
                ),
                "downstreamDependencies": _translate_dependencies(
                    downstream,
                    extractor_to_db_id,
                ),

                # Preserve the original extractor references as evidence.
                "extractorUpstreamDependencies": (
                    upstream if isinstance(upstream, list) else []
                ),
                "extractorDownstreamDependencies": (
                    downstream if isinstance(downstream, list) else []
                ),
            }

            records_to_insert.append({
                "id": db_id,
                "tenant_id": tenant_id,
                "snapshot_id": snapshot.id,
                "kind": item.get("type", "object"),
                "name": item.get("name", "Unnamed"),
                "sub_type": item.get("subType"),
                "source_container": item.get("sourceContainer"),
                "source_locator": item.get("sourceLocator"),
                "expression_or_code": item.get("expressionOrCode"),
                "complexity_score": item.get("complexityScore", 3),
                "upstream_count": item.get("upstreamCount", 0),
                "downstream_count": item.get("downstreamCount", 0),
                "notes": item.get("notes"),
                "canonical_json": canonical_json,
            })

        if records_to_insert:
            session.execute(insert(ObjectRecord), records_to_insert)

        session.commit()

        return snapshot.id


async def get_current_inventory_objects(
    tenant_id: str,
    application_id: str,
    snapshot_id: str | None = None,
) -> list[dict[str, Any]]:
    """
    Read inventory strictly from a specific snapshot.

    If snapshot_id is supplied, that exact snapshot is used.

    Otherwise, the snapshot explicitly marked is_current=True is used.

    No timestamp-based "latest" fallback is used.
    """

    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        # ---------------------------------------------------------------
        # 1. Resolve the requested/current snapshot
        # ---------------------------------------------------------------
        target_snapshot = snapshot_id

        if not target_snapshot:
            target_snapshot = session.execute(
                select(SnapshotRecord.id)
                .where(
                    SnapshotRecord.tenant_id == tenant_id,
                    SnapshotRecord.application_id == application_id,
                    SnapshotRecord.is_current.is_(True),
                )
            ).scalars().first()

        if not target_snapshot:
            return []

        # ---------------------------------------------------------------
        # 2. Read only objects belonging to that snapshot
        # ---------------------------------------------------------------
        rows = session.execute(
            select(ObjectRecord)
            .where(
                ObjectRecord.tenant_id == tenant_id,
                ObjectRecord.snapshot_id == target_snapshot,
            )
        ).scalars().all()

        # ---------------------------------------------------------------
        # 3. Serialize inventory
        # ---------------------------------------------------------------
        results: list[dict[str, Any]] = []

        for row in rows:
            canonical = row.canonical_json or {}

            results.append({
                "id": str(row.id),
                "extractorObjectId": canonical.get("extractorObjectId"),

                "name": row.name,
                "type": row.kind,
                "subType": row.sub_type,

                "sourceContainer": row.source_container,
                "sourceLocator": row.source_locator,

                "expressionOrCode": row.expression_or_code,

                "complexityScore": row.complexity_score,

                "upstreamCount": row.upstream_count,
                "downstreamCount": row.downstream_count,

                # These are now PostgreSQL ObjectRecord UUIDs whenever
                # the referenced object exists in this inventory.
                "upstreamDependencies": canonical.get(
                    "upstreamDependencies",
                    [],
                ),
                "downstreamDependencies": canonical.get(
                    "downstreamDependencies",
                    [],
                ),

                # Keep extractor-level references available for traceability.
                "extractorUpstreamDependencies": canonical.get(
                    "extractorUpstreamDependencies",
                    [],
                ),
                "extractorDownstreamDependencies": canonical.get(
                    "extractorDownstreamDependencies",
                    [],
                ),

                "notes": row.notes,
            })

        return results