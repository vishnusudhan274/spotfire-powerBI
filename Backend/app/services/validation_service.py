from typing import Any, Dict, Optional
import re
from sqlalchemy import select
from app.db import SessionLocal
from app.db_models import RunRecord, ValidationMetricRecord
from app.rls import set_tenant_context

STATUS_MAP = {
    "PASSED": "PASS",
    "PASS": "PASS",
    "FAILED": "FAIL",
    "FAIL": "FAIL",
    "INCONCLUSIVE": "INCONCLUSIVE",
    "BLOCKED": "BLOCKED",
}

_ORACLE_RE = re.compile(r"\|\s*oracle=(.*?)\s*(?=\||$)", re.IGNORECASE)
_CHECK_RE = re.compile(r"\|\s*check=(INTEGRITY|KPI)\b")
_ORACLE_V_RE = re.compile(r"\|\s*oracle_v=(\d+)\b")
_COMP_RE = re.compile(r"\|\s*compensating=1\b")
CLASSIFICATION_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")   # underscores allowed: MIGRATION_DEFECT, ROW_COUNT_MATCH

def _parse_notes(notes: Optional[str]) -> Dict[str, Optional[str]]:
    text = notes or ""

    first_section = text.split(" | ", 1)[0].strip()
    classification, separator, reason = first_section.partition(": ")

    classification = classification.strip()
    if not CLASSIFICATION_RE.fullmatch(classification):
        classification = None

    reason_value = reason.strip() if separator and reason.strip() else None

    oracle_match = _ORACLE_RE.search(text)
    oracle_value = ((oracle_match.group(1) or "").strip() or None) if oracle_match else None

    if oracle_value == "":
        oracle_value = None

    check = _CHECK_RE.search(text)
    ov = _ORACLE_V_RE.search(text)
    return {
        "oracleValue": oracle_value,
        "classification": classification,
        "reason": reason_value,
        "check": check.group(1) if check else None,        # None = result saved before check types existed
        "oracleVersion": int(ov.group(1)) if ov else None,
        "compensating": bool(_COMP_RE.search(text)),
    }

def _current_oracle_version(tenant_id: str, application_id: str, snapshot_id: Optional[str]) -> Optional[int]:
    """The oracle version the stored results should carry. Uses the same rule as the certification gate
    (highest of the run oracle, the Business Oracle form and the journey oracle). The old code read only the
    Business Oracle form, so a run decided at Stage 5 always showed 'different oracle version ... none'."""
    if not snapshot_id:
        return None
    try:
        from app.services.pipeline_engine import _current_oracle_version as _effective
        return _effective(tenant_id, application_id, snapshot_id) or None
    except Exception:  # noqa: BLE001  (an unreadable oracle file must not break the results page)
        return None


async def get_validation_metrics(
    tenant_id: str,
    project_id: str,
    application_id: str,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        run_query = select(RunRecord).where(
            RunRecord.tenant_id == tenant_id,
            RunRecord.project_id == project_id,
            RunRecord.application_id == application_id,
        )

        if run_id:
            run_query = run_query.where(RunRecord.id == run_id)
        else:
            run_query = (
                run_query
                .order_by(RunRecord.created_at.desc())
                .limit(1)
            )

        run = session.execute(run_query).scalars().first()

        if run is None:
            return {
                "runId": run_id,
                "projectId": project_id,
                "applicationId": application_id,
                "totalMetrics": 0,
                "passRatePct": 0.0,
                "summary": {
                    "PASS": 0,
                    "FAIL": 0,
                    "INCONCLUSIVE": 0,
                    "BLOCKED": 0,
                },
                "metrics": [],
            }

        rows = session.execute(
            select(ValidationMetricRecord)
            .where(
                ValidationMetricRecord.tenant_id == tenant_id,
                ValidationMetricRecord.run_id == run.id,
            )
            .order_by(ValidationMetricRecord.metric_name)
        ).scalars().all()

        counts = {
            "PASS": 0,
            "FAIL": 0,
            "INCONCLUSIVE": 0,
            "BLOCKED": 0,
        }
        by_check = {k: {"total": 0, "PASS": 0, "FAIL": 0, "INCONCLUSIVE": 0, "BLOCKED": 0}
                    for k in ("INTEGRITY", "KPI")}
        current_oracle = _current_oracle_version(tenant_id, application_id, run.snapshot_id)
        stale_count = 0

        metrics = []

        for row in rows:
            raw_status = (row.status or "INCONCLUSIVE").upper()
            status = STATUS_MAP.get(raw_status, "INCONCLUSIVE")

            counts[status] = counts.get(status, 0) + 1

            notes = row.notes or ""
            evidence = _parse_notes(notes)

            check = evidence["check"] or ("INTEGRITY" if (row.category or "") == "Table" else "KPI")
            by_check[check]["total"] += 1
            by_check[check][status] += 1
            # A result is stale when the approved oracle changed after it was compared.
            # Results saved before check types existed carry no oracle version and are not flagged.
            # A BLOCKED result was never compared, so it carries no oracle version and cannot be stale
            # (the certification gate skips it the same way).
            stale = (evidence["check"] is not None and raw_status != "BLOCKED"
                     and (evidence["oracleVersion"] or 0) != (current_oracle or 0))
            stale_count += 1 if stale else 0

            metrics.append(
                {
                    "check": check,
                    "oracleVersion": evidence["oracleVersion"],
                    "stale": stale,
                    "compensating": evidence["compensating"],
                    "id": row.id,
                    "runId": run.id,
                    "metricName": row.metric_name,
                    "category": row.category,
                    "sliceContext": row.slice_context or "",
                    "sourceValue": (
                        row.source_value
                        if row.source_value is not None
                        else ""
                    ),
                    "targetValue": (
                        row.target_value
                        if row.target_value is not None
                        else ""
                    ),
                    "oracleValue": evidence["oracleValue"],
                    "classification": evidence["classification"],
                    "reason": evidence["reason"],
                    "absoluteDiff": (
                        row.absolute_diff
                        if row.absolute_diff is not None
                        else 0.0
                    ),
                    "relativeDiffPct": (
                        row.relative_diff_pct
                        if row.relative_diff_pct is not None
                        else 0.0
                    ),
                    "tolerancePct": (
                        row.tolerance_pct
                        if row.tolerance_pct is not None
                        else 0.0
                    ),
                    "status": status,
                    "evidenceId": row.evidence_id or row.id,
                    "notes": notes,
                }
            )

        total = len(metrics)

        pass_rate = (
            round((counts["PASS"] / total) * 100, 2)
            if total
            else 0.0
        )

        return {
            "runId": run.id,
            "projectId": project_id,
            "applicationId": application_id,
            "totalMetrics": total,
            "passRatePct": pass_rate,
            "summary": counts,
            "summaryByCheck": by_check,
            "currentOracleVersion": current_oracle,
            "staleCount": stale_count,
            "metrics": metrics,
        }