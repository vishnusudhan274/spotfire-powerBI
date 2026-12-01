from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from app.auth import get_current_user, CurrentUser
from app.db import SessionLocal
from app.db_models import (
    DecisionAuditRecord,
    ReviewDecisionRecord,
)
from app.models import (
    ReviewDecision,
    SubmitDecisionRequest,
    HumanReviewItem,
    HumanReviewDecisionRequest,
)
from app.services.review_service import (
    get_review_decision,
    submit_decision,
)
from app.rls import set_tenant_context
from app.tenant import DEFAULT_TENANT_ID


router = APIRouter(
    prefix="/v1/projects/{project_id}/apps/{application_id}",
    tags=["reviews"],
)


def _base_human_reviews(
    project_id: str,
    application_id: str,
) -> list[HumanReviewItem]:
    """
    Retain the original static demo review records.

    These are fallback/demo records only. Actual Detect/Repair
    generated reviews are persisted in review_decision and are
    returned by _persisted_human_reviews().
    """
    return [
        HumanReviewItem(
            reviewId="hr-001",
            assessmentId="assessment-1",
            objectName="FX Volatility Stress Table",
            objectType="table",
            spotfireFunctionality=(
                "Custom Spotfire table with complex validations "
                "and threshold logic"
            ),
            proposedPowerBIEquivalent=(
                "Power BI fact table + DAX measure model "
                "with parameterized thresholds"
            ),
            reason=(
                "The Spotfire expression depends on business "
                "rules that require reviewer validation before "
                "automation."
            ),
            blocker=True,
            proposedAction="MANUAL_REDESIGN",
            reviewStatus="Pending Review",
        ),
        HumanReviewItem(
            reviewId="hr-002",
            assessmentId="assessment-2",
            objectName="Treasury FX Exposure Script",
            objectType="script",
            spotfireFunctionality=(
                "IronPython script controlling table refresh "
                "and visual filtering"
            ),
            proposedPowerBIEquivalent=(
                "Power BI bookmarks, slicers, and flow logic "
                "with calculated measures"
            ),
            reason=(
                "This script has an operational dependency on "
                "UI state and requires user review before mapping."
            ),
            blocker=False,
            proposedAction="DAX_MEASURE_MAPPING",
            reviewStatus="Approved",
            reviewedBy="Dr. A. Vance",
            reviewedAt="2026-10-04T16:42:22Z",
            reviewerComment=(
                "Mapping aligns with the intended business flow."
            ),
        ),
    ]


def _map_status(
    status_value: str | None,
) -> str:
    """
    Map ReviewDecisionRecord status to the HumanReviewStatus
    vocabulary exposed by the existing API.
    """
    value = str(
        status_value or "PENDING"
    ).upper()

    if value == "APPROVED":
        return "Approved"

    if value == "REJECTED":
        return "Rejected"

    if value == "RETURNED":
        return "Manual Handling Required"

    return "Pending Review"


def _map_proposed_action(
    object_type: str | None,
) -> str:
    """
    Map persisted review information into the existing
    HumanReviewItem action vocabulary.

    This represents a proposed action only. It does not claim
    that an automatic migration or repair has been performed.
    """
    value = str(
        object_type or ""
    ).lower()

    if value in {
        "calculation",
        "measure",
    }:
        return "DAX_MEASURE_MAPPING"

    if value == "table":
        return "MANUAL_REDESIGN"

    return "MANUAL_REDESIGN"


def _row_to_human_review(
    row: ReviewDecisionRecord,
) -> HumanReviewItem:
    """
    Convert one persisted ReviewDecisionRecord into the API's
    HumanReviewItem representation.
    """
    status_value = _map_status(
        row.status
    )

    blocker = (
        str(
            row.risk_assessment or ""
        ).upper()
        in {
            "BLOCKED",
            "FAIL",
            "FAILED",
        }
    )

    reason = (
        row.justification
        or row.ai_rationale
        or (
            "Comparison evidence requires human review "
            "before migration certification."
        )
    )

    return HumanReviewItem(
        reviewId=row.id,
        assessmentId=row.id,
        objectName=(
            row.object_name
            or "Unnamed review object"
        ),
        objectType=(
            row.object_type
            or "unknown"
        ),
        spotfireFunctionality=(
            row.source_code
            or (
                "Source-side functionality requires "
                "review against the approved mapping."
            )
        ),
        proposedPowerBIEquivalent=(
            row.target_code
            or (
                "Target Power BI mapping requires "
                "review before certification."
            )
        ),
        reason=reason,
        blocker=blocker,
        proposedAction=_map_proposed_action(
            row.object_type
        ),
        reviewStatus=status_value,
        reviewerComment=row.justification,
        reviewedBy=row.reviewer,
        reviewedAt=(
            row.resolved_at.strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            if row.resolved_at
            else None
        ),
    )


def _persisted_human_reviews(
    project_id: str,
    application_id: str,
) -> list[HumanReviewItem]:
    """
    Load actual Detect/Repair-created human reviews from PostgreSQL.

    Only reviews belonging to the requested project, application,
    and tenant are returned.
    """
    with SessionLocal() as session:
        set_tenant_context(
            session,
            DEFAULT_TENANT_ID,
        )

        rows = session.execute(
            select(ReviewDecisionRecord)
            .where(
                ReviewDecisionRecord.project_id == project_id,
                ReviewDecisionRecord.application_id
                == application_id,
                ReviewDecisionRecord.tenant_id
                == DEFAULT_TENANT_ID,
            )
            .order_by(
                ReviewDecisionRecord.id
            )
        ).scalars().all()

        return [
            _row_to_human_review(row)
            for row in rows
        ]


@router.get(
    "/reviews/{decision_id}",
    response_model=ReviewDecision,
)
async def read_review_decision(
    project_id: str,
    application_id: str,
    decision_id: str,
):
    """
    Read a persisted review decision.

    The underlying review service remains responsible for loading
    the actual ReviewDecisionRecord.
    """
    decision = await get_review_decision(
        decision_id
    )

    if decision is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Decision not found.",
        )

    return decision


@router.post(
    "/reviews/{decision_id}/resolve",
    response_model=ReviewDecision,
)
async def resolve_review_decision(
    project_id: str,
    application_id: str,
    decision_id: str,
    payload: SubmitDecisionRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """
    Resolve a persisted ReviewDecision using the existing
    ReviewDecision service.
    """
    current_user.require(
        "reviewer"
    )

    return await submit_decision(
        decision_id=decision_id,
        action=payload.action,
        justification=payload.justification,
        reviewer=payload.reviewer,
        expected_version=payload.expectedVersion,
    )


@router.get(
    "/human-reviews",
    response_model=list[HumanReviewItem],
)
async def list_human_reviews(
    project_id: str,
    application_id: str,
):
    """
    Return persisted pipeline-generated human reviews followed by
    the original static demo records.

    Persisted records are authoritative.

    The demo records remain available so the existing frontend
    continues to have its original demo content when no pipeline
    review exists for that ID.
    """
    persisted = _persisted_human_reviews(
        project_id,
        application_id,
    )

    demo = _base_human_reviews(
        project_id,
        application_id,
    )

    persisted_ids = {
        item.reviewId
        for item in persisted
    }

    return persisted + [
        item
        for item in demo
        if item.reviewId not in persisted_ids
    ]


@router.post(
    "/human-reviews/{review_id}/resolve",
    response_model=HumanReviewItem,
)
async def resolve_human_review(
    project_id: str,
    application_id: str,
    review_id: str,
    payload: HumanReviewDecisionRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """
    Persist resolution of an actual pipeline-generated review.

    The resolution updates the ReviewDecisionRecord and creates a
    DecisionAuditRecord.

    Importantly, resolving a review does NOT modify the original
    ValidationMetricRecord and therefore does not manufacture a
    PASS verdict.
    """
    current_user.require(
        "reviewer"
    )

    with SessionLocal() as session:
        set_tenant_context(
            session,
            DEFAULT_TENANT_ID,
        )

        try:
            row = session.execute(
                select(ReviewDecisionRecord)
                .where(
                    ReviewDecisionRecord.id
                    == review_id,
                    ReviewDecisionRecord.project_id
                    == project_id,
                    ReviewDecisionRecord.application_id
                    == application_id,
                    ReviewDecisionRecord.tenant_id
                    == DEFAULT_TENANT_ID,
                )
            ).scalars().first()

            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=(
                        "Human review item not found. "
                        "Only persisted pipeline-generated "
                        "reviews can be resolved."
                    ),
                )

            status_mapping = {
                "Pending Review": "PENDING",
                "Approved": "APPROVED",
                "Rejected": "REJECTED",
                "Manual Handling Required": "RETURNED",
            }

            new_status = status_mapping.get(
                payload.reviewStatus,
            )

            if new_status is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        "Unsupported human review status: "
                        f"{payload.reviewStatus}"
                    ),
                )

            old_status = str(
                row.status or "PENDING"
            )

            # ------------------------------------------------------
            # Persist reviewer decision.
            # ------------------------------------------------------
            row.status = new_status
            row.reviewer = payload.reviewedBy
            row.justification = payload.reviewerComment
            row.resolved_at = datetime.now(
                timezone.utc
            )
            row.version = (
                int(row.version or 0)
                + 1
            )

            # ------------------------------------------------------
            # Persist an audit event.
            # ------------------------------------------------------
            audit_comment = (
                f"Human review '{row.object_name}' "
                f"resolved from {old_status} to "
                f"{new_status} by "
                f"{payload.reviewedBy}."
            )

            if payload.reviewerComment:
                audit_comment += (
                    f" Comment: {payload.reviewerComment}"
                )

            session.add(
                DecisionAuditRecord(
                    tenant_id=DEFAULT_TENANT_ID,
                    decision_id=row.id,
                    timestamp=datetime.now(
                        timezone.utc
                    ).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                    actor=payload.reviewedBy,
                    action=new_status,
                    comment=audit_comment,
                )
            )

            session.commit()
            session.refresh(row)

            # ------------------------------------------------------
            # Convert the exact updated DB row.
            #
            # Do NOT query the endpoint again. This prevents the old
            # double-call problem and guarantees that the response
            # corresponds to the row we just updated.
            # ------------------------------------------------------
            return _row_to_human_review(
                row
            )

        except HTTPException:
            session.rollback()
            raise

        except Exception:
            session.rollback()
            raise