import uuid
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any

from sqlalchemy import (
    String,
    Integer,
    Boolean,
    Float,
    DateTime,
    ForeignKey,
    JSON,
    Text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)

from app.db import Base
from app.tenant import DEFAULT_TENANT_ID


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ProjectRecord(Base):
    __tablename__ = "project"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, default=DEFAULT_TENANT_ID, index=True
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    code: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    target_workspace: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    source_spotfire_version: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )
    target_powerbi_mode: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )
    user_role: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    applications: Mapped[List["ApplicationRecord"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ApplicationRecord(Base):
    __tablename__ = "application"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, default=DEFAULT_TENANT_ID, index=True
    )
    project_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("project.id"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(String, nullable=False)

    source_alias: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    source_technology: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    target_technology: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    spotfire_file_name: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )
    spotfire_file_size: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )

    department: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    criticality: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    coverage_pct: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )
    latest_run_id: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )
    latest_run_status: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )
    active_decision_count: Mapped[int] = mapped_column(
        Integer, default=0
    )
    certification_status: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )

    project: Mapped["ProjectRecord"] = relationship(
        back_populates="applications"
    )

    snapshots: Mapped[List["SnapshotRecord"]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
    )

    runs: Mapped[List["RunRecord"]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
    )


class SnapshotRecord(Base):
    __tablename__ = "snapshot"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    project_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("application.id"),
        nullable=False,
        index=True,
    )

    kind: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="CANONICAL",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
    parent_snapshot_id: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    sealed_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
    )

    application: Mapped["ApplicationRecord"] = relationship(
        back_populates="snapshots"
    )

    objects: Mapped[List["ObjectRecord"]] = relationship(
        back_populates="snapshot",
        cascade="all, delete-orphan",
    )


class ObjectRecord(Base):
    __tablename__ = "object"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    snapshot_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("snapshot.id"),
        nullable=False,
        index=True,
    )

    kind: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="table",
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    sub_type: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    source_container: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    source_locator: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    expression_or_code: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    complexity_score: Mapped[int] = mapped_column(
        Integer,
        default=3,
    )
    upstream_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    downstream_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    notes: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    canonical_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSON,
        nullable=True,
    )

    snapshot: Mapped["SnapshotRecord"] = relationship(
        back_populates="objects"
    )


class RunRecord(Base):
    __tablename__ = "run"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    project_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("application.id"),
        nullable=False,
        index=True,
    )
    snapshot_id: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
        index=True,
    )

    run_number: Mapped[int] = mapped_column(
        Integer,
        default=104,
    )
    version: Mapped[int] = mapped_column(
        Integer,
        default=1,
    )
    status: Mapped[str] = mapped_column(
        String,
        default="RUNNING",
    )
    trigger_type: Mapped[str] = mapped_column(
        String,
        default="MANUAL",
    )
    triggered_by: Mapped[str] = mapped_column(
        String,
        default="Dr. A. Vance (Lead Assurance Architect)",
    )
    current_stage: Mapped[str] = mapped_column(
        String,
        default="discover",
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
    )

    total_metrics: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    passed_metrics: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    failed_metrics: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    inconclusive_metrics: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )
    blocked_metrics: Mapped[int] = mapped_column(
        Integer,
        default=0,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
    )

    application: Mapped["ApplicationRecord"] = relationship(
        back_populates="runs"
    )

    stages: Mapped[List["StageRecord"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
    )

    metrics: Mapped[List["ValidationMetricRecord"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
    )


class StageRecord(Base):
    __tablename__ = "stage"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=False,
        index=True,
    )

    stage_key: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    order_index: Mapped[int] = mapped_column(
        Integer,
        default=1,
    )
    status: Mapped[str] = mapped_column(
        String,
        default="PENDING",
    )
    duration_seconds: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
    )
    summary: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    artifact_url: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )

    run: Mapped["RunRecord"] = relationship(
        back_populates="stages"
    )


class RunEventRecord(Base):
    __tablename__ = "run_event"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=False,
        index=True,
    )

    seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    timestamp: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    level: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    stage: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )


class ValidationMetricRecord(Base):
    __tablename__ = "validation_metric"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=False,
        index=True,
    )

    metric_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    category: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="GENERAL",
    )
    slice_context: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )

    source_value: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    target_value: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )

    absolute_diff: Mapped[float] = mapped_column(
        Float,
        default=0.0,
    )
    relative_diff_pct: Mapped[float] = mapped_column(
        Float,
        default=0.0,
    )
    tolerance_pct: Mapped[float] = mapped_column(
        Float,
        default=0.01,
    )

    status: Mapped[str] = mapped_column(
        String,
        default="PASSED",
    )
    evidence_id: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    notes: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    run: Mapped["RunRecord"] = relationship(
        back_populates="metrics"
    )


class JourneyRecord(Base):
    __tablename__ = "journey"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    persona: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    total_steps: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )
    passed_steps: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )
    status: Mapped[str] = mapped_column(
        String,
        default="PASS",
    )
    execution_time_sec: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.0,
    )

    steps: Mapped[List["JourneyStepRecord"]] = relationship(
        back_populates="journey",
        cascade="all, delete-orphan",
        order_by="JourneyStepRecord.step_number",
    )


class JourneyStepRecord(Base):
    __tablename__ = "journey_step"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    journey_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("journey.id"),
        nullable=False,
        index=True,
    )

    step_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    action_type: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    expected_state: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    actual_state: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    duration_ms: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    trace_snapshot_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    journey: Mapped["JourneyRecord"] = relationship(
        back_populates="steps"
    )


class ReviewDecisionRecord(Base):
    __tablename__ = "review_decision"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )

    project_id: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("application.id"),
        nullable=False,
        index=True,
    )

    # Links the human-review decision to the exact pipeline run
    # that produced the unresolved validation result.
    run_id: Mapped[Optional[str]] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=True,
        index=True,
    )

    object_name: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    object_type: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    category: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String,
        default="PENDING",
    )
    reviewer: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    justification: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    source_language: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    source_code: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    target_language: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    target_code: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    ai_rationale: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    risk_assessment: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    affected_visuals: Mapped[Optional[List[str]]] = mapped_column(
        JSON,
        nullable=True,
    )
    proposed_by: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )

    version: Mapped[int] = mapped_column(
        Integer,
        default=1,
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )


class DecisionAuditRecord(Base):
    __tablename__ = "decision_audit"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    decision_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("review_decision.id"),
        nullable=False,
        index=True,
    )

    timestamp: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    actor: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    action: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    comment: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
    )


class CertificationGateRecord(Base):
    __tablename__ = "certification_gate"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )
    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )

    project_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        index=True,
    )
    application_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("application.id"),
        nullable=False,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    code: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    is_mandatory: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
    )
    status: Mapped[str] = mapped_column(
        String,
        default="PENDING",
    )

    score_pct: Mapped[float] = mapped_column(
        Float,
        default=100.0,
    )
    threshold_pct: Mapped[float] = mapped_column(
        Float,
        default=100.0,
    )

    owner: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )
    signed_off_by: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    signed_off_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )
    failure_reason: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
    )
    evidence_ref: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="",
    )


# ---------------------------------------------------------------------------
# Aliases for cross-service import compatibility
# ---------------------------------------------------------------------------

Project = ProjectRecord
Application = ApplicationRecord
Snapshot = SnapshotRecord
Object = ObjectRecord
Run = RunRecord
Stage = StageRecord
ValidationMetric = ValidationMetricRecord
UserJourney = JourneyRecord
Journey = JourneyRecord
ReviewDecision = ReviewDecisionRecord
DecisionAudit = DecisionAuditRecord
CertificationGate = CertificationGateRecord


class TargetModelRecord(Base):
    __tablename__ = "target_model"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=_uuid,
    )

    tenant_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )

    project_id: Mapped[str] = mapped_column(
        String,
        nullable=False,
        index=True,
    )

    application_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("application.id"),
        nullable=False,
        index=True,
    )

    run_id: Mapped[Optional[str]] = mapped_column(
        String,
        ForeignKey("run.id"),
        nullable=True,
        index=True,
    )

    snapshot_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("snapshot.id"),
        nullable=False,
        index=True,
    )

    model_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    model_format: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="TARGET_MODEL_JSON",
    )

    generator_version: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="target-model-generator-v1",
    )

    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="GENERATED",
    )

    deployment_status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="NOT_DEPLOYED",
    )

    definition: Mapped[Dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
    )

    deployment_metadata: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSON,
        nullable=True,
    )

    error_message: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_now,
        onupdate=_now,
    )