"""Database helpers for Desktop mode (target-model record, metric persistence, certification gates)."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from sqlalchemy import delete, select

from app.comparator import to_decimal
from app.db import SessionLocal
from app.db_models import RunRecord, TargetModelRecord, ValidationMetricRecord
from app.rls import set_tenant_context


def record(session, tenant_id, application_id, run_id) -> TargetModelRecord:
    rec = session.execute(
        select(TargetModelRecord).where(
            TargetModelRecord.tenant_id == tenant_id,
            TargetModelRecord.application_id == application_id,
            TargetModelRecord.run_id == run_id,
        ).order_by(TargetModelRecord.created_at.desc())).scalars().first()
    if rec is None:
        raise RuntimeError("No target model exists for this run; the Generate stage must run first.")
    return rec


def load_record_meta(tenant_id, application_id, run_id) -> dict:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        return dict(record(s, tenant_id, application_id, run_id).deployment_metadata or {})


def save(tenant_id, application_id, run_id, status: str, meta: dict) -> None:
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        rec = record(s, tenant_id, application_id, run_id)
        rec.deployment_status = status
        rec.deployment_metadata = meta
        s.commit()


def deployment_gate(code: str, tenant_id: str, application_id: str, run_id: str):
    """(status, reason) for the DEPLOYMENT / REFRESH certification gates in Desktop mode.

    DEPLOYMENT passes only once the agent has queried the model open in Power BI Desktop;
    REFRESH passes only when that model's refresh is confirmed Completed.
    """
    try:
        with SessionLocal() as s:
            set_tenant_context(s, tenant_id)
            rec = record(s, tenant_id, application_id, run_id)
            meta = rec.deployment_metadata or {}
            dep = rec.deployment_status or ""
    except Exception as exc:  # noqa: BLE001
        return "PENDING", f"No Desktop evidence: {exc}"
    if code == "DEPLOYMENT":
        if dep == "DEPLOYED" and meta.get("desktop"):
            return "PASS", None
        return "PENDING", meta.get("error") or "The model has not been opened and queried in Power BI Desktop yet."
    r = meta.get("refresh") or {}
    if r.get("status") == "Completed":
        return "PASS", None
    return ("FAIL" if r.get("status") == "Failed" else "PENDING"), r.get("error") or "Not refreshed in Desktop yet."


def persist_metrics(tenant_id, run_id, records: list[dict], retest: bool, tol_pct: Optional[str]) -> dict:
    counts = {"total": 0, "passed": 0, "failed": 0, "blocked": 0, "inconclusive": 0}
    with SessionLocal() as s:
        set_tenant_context(s, tenant_id)
        s.execute(delete(ValidationMetricRecord).where(ValidationMetricRecord.run_id == run_id))
        for r in records:
            st = r["status"] if r["status"] in ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE") else "INCONCLUSIVE"
            sv, tv = to_decimal(r.get("source")), to_decimal(r.get("target"))
            diff = float(abs(sv - tv)) if sv is not None and tv is not None else 0.0
            rel = (float(abs(sv - tv) / abs(sv) * 100) if sv not in (None, Decimal(0)) and tv is not None
                   else (100.0 if diff else 0.0))
            notes = (f"{r['cls']}: {r['reason']} | mode={r.get('mode')} tolerance={r.get('tol_source')}"
                     + (f" | oracle={r.get('oracle')}" if r.get("oracle") is not None else "")
                     + f" | check={r.get('check') or 'KPI'}"
                     + (f" | oracle_v={r['oracle_v']}" if r.get("oracle_v") is not None else "")
                     + (" | compensating=1" if r.get("compensating") else "")
                     + (f" | evidence={r['evidence']}" if r.get("evidence") else "")
                     + (f" | defect={r['defect_state']}" if r.get("defect_state") else "")
                     + (f" | decision={r['decision']}" if r.get("decision") else "")
                     + (f" | diff={r['diff_text']}" if r.get("diff_text") else "")
                     + (f" | DAX: {r['dax']}" if r.get("dax") else "")
                     + (" | Retest: re-compared the stored Power BI Desktop results; no result was altered."
                        if retest else ""))
            s.add(ValidationMetricRecord(
                tenant_id=tenant_id, run_id=run_id, metric_name=r["name"], category=r["category"],
                slice_context=r["context"], source_value=None if r.get("source") is None else str(r["source"]),
                target_value=None if r.get("target") is None else str(r["target"]),
                absolute_diff=diff, relative_diff_pct=rel,
                tolerance_pct=float(r.get("tolpct") or tol_pct or 0),
                status=st, evidence_id=r["item_id"], notes=notes))
            counts["total"] += 1
            counts[{"PASS": "passed", "FAIL": "failed", "BLOCKED": "blocked"}.get(st, "inconclusive")] += 1
        run = s.get(RunRecord, run_id)
        if run:
            run.total_metrics, run.passed_metrics = counts["total"], counts["passed"]
            run.failed_metrics, run.blocked_metrics = counts["failed"], counts["blocked"]
            run.inconclusive_metrics = counts["inconclusive"]
        s.commit()
    return counts
