from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.db_models import CertificationGateRecord
from app.models import CertificationGate


def _datetime_to_string(value: Optional[datetime]) -> Optional[str]:
    """
    Convert a database datetime into the string format expected by
    the Pydantic API response model.
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.isoformat()

    return str(value)


def _to_schema(row: CertificationGateRecord) -> CertificationGate:
    """
    Convert the SQLAlchemy certification-gate record into the
    API response model.
    """
    return CertificationGate(
        id=row.id,
        name=row.name,
        code=row.code,
        description=row.description,
        isMandatory=row.is_mandatory,
        status=row.status,
        scorePct=row.score_pct,
        thresholdPct=row.threshold_pct,
        owner=row.owner,
        signedOffBy=row.signed_off_by,
        signedOffAt=_datetime_to_string(row.signed_off_at),
        failureReason=row.failure_reason,
        evidenceRef=row.evidence_ref,
    )


async def get_certification_gates(
    application_id: str,
    run_id: Optional[str] = None,
) -> list[CertificationGate]:
    """
    Return certification gates.

    When run_id is supplied, ONLY gates belonging to that run are
    returned. This prevents historical certification records from
    being mixed into the current run.

    The application-only fallback is retained for compatibility
    with older callers.
    """
    async with AsyncSessionLocal() as session:
        stmt = select(CertificationGateRecord).where(
            CertificationGateRecord.application_id == application_id
        )

        if run_id:
            stmt = stmt.where(
                CertificationGateRecord.run_id == run_id
            )

        stmt = stmt.order_by(CertificationGateRecord.id)

        result = await session.execute(stmt)
        rows = result.scalars().all()

        return [_to_schema(row) for row in rows]


def can_release(gates: list[CertificationGate]) -> bool:
    """
    Release is allowed only when every mandatory certification gate
    is explicitly PASS.
    """
    mandatory_gates = [gate for gate in gates if gate.isMandatory]

    if not mandatory_gates:
        return False

    return all(gate.status == "PASS" for gate in mandatory_gates)
