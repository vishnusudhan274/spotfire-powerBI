from datetime import datetime, timezone
from fastapi import HTTPException, status
from sqlalchemy import select
from app.db import SessionLocal
from app.db_models import ReviewDecisionRecord, DecisionAuditRecord
from app.models import ReviewDecision, AuditEntry


def _to_schema(row: ReviewDecisionRecord) -> ReviewDecision:
    return ReviewDecision(
        id=row.id, applicationId=row.application_id, objectName=row.object_name,
        objectType=row.object_type, category=row.category, status=row.status,
        sourceLanguage=row.source_language, sourceCode=row.source_code,
        targetLanguage=row.target_language, targetCode=row.target_code,
        aiRationale=row.ai_rationale, riskAssessment=row.risk_assessment,
        affectedVisuals=row.affected_visuals, reviewer=row.reviewer,
        reviewDate=row.review_date, justification=row.justification, version=row.version,
        auditTrail=[
            AuditEntry(timestamp=e.timestamp, actor=e.actor, action=e.action, comment=e.comment)
            for e in row.audit_trail
        ],
    )


async def get_review_decision(decision_id: str) -> ReviewDecision | None:
    session = SessionLocal()
    try:
        row = session.get(ReviewDecisionRecord, decision_id)
        return _to_schema(row) if row else None
    finally:
        session.close()


async def submit_decision(
    decision_id: str,
    action: str,
    justification: str,
    reviewer: str,
    expected_version: int | None,
) -> ReviewDecision:
    session = SessionLocal()
    try:
        row = session.get(ReviewDecisionRecord, decision_id)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Decision not found.")

        if expected_version is not None and expected_version != row.version:
            raise HTTPException(
                status_code=status.HTTP_412_PRECONDITION_FAILED,
                detail="Decision has changed since you loaded it. Reload before submitting again.",
            )

        row.status = action
        row.reviewer = reviewer
        row.justification = justification
        row.review_date = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        row.version += 1

        session.add(DecisionAuditRecord(
            decision_id=row.id,
            timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            actor=reviewer, action=action, comment=justification,
        ))
        session.commit()
        session.refresh(row)
        return _to_schema(row)
    finally:
        session.close()