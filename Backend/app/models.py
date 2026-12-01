from typing import List, Literal, Optional
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------
# Inventory / Assessment
# --------------------------------------------------------------------------

ObjectType = Literal[
    "table",
    "column",
    "relationship",
    "calculation",
    "calculated_column",
    "script",
    "visual",
    "parameter",
    "filter",
    "filter_scheme",
    "marking",
    "property",
    "action",
    "information_link",
    "data_connection",
    "function",
    "data_table",
    "data_source",
    "axis",
    "page",
    "text_area",
    "cross_table",
    "chart",
    "map_chart",
    "text",
    "image",
    "legend",
    "document_property",
]

AssessmentTier = Literal["GREEN", "AMBER", "RED"]

ProposedAction = Literal[
    "AUTO_TRANSPILE",
    "DAX_MEASURE_MAPPING",
    "MANUAL_REDESIGN",
]

ExtractionOutcome = Literal[
    "READ",
    "NOT_APPLICABLE",
    "UNSUPPORTED",
    "ACCESS_DENIED",
    "EXTERNAL_INPUT_REQUIRED",
    "FAILED",
]


class DependencyRef(BaseModel):
    id: str
    name: str
    type: ObjectType


class InventoryItem(BaseModel):
    id: str
    name: str
    type: ObjectType
    subType: Optional[str] = None
    sourceContainer: str
    dataType: Optional[str] = None
    expressionOrCode: Optional[str] = None
    complexityScore: int
    upstreamCount: int
    downstreamCount: int
    upstreamDependencies: List[DependencyRef] = Field(default_factory=list)
    downstreamDependencies: List[DependencyRef] = Field(default_factory=list)
    notes: Optional[str] = None


class AssessmentItem(BaseModel):
    id: str
    objectId: str
    objectName: str
    objectType: ObjectType
    tier: AssessmentTier
    confidenceScore: int
    ruleMatched: str
    reason: str
    powerBiEquivalent: str
    isBlocker: bool
    blockerDetails: Optional[str] = None
    proposedAction: ProposedAction
    reviewDecisionId: Optional[str] = None


# --------------------------------------------------------------------------
# Projects / Applications
# --------------------------------------------------------------------------

class Project(BaseModel):
    id: str
    name: str
    code: str
    description: str
    targetWorkspace: str
    sourceSpotfireVersion: str
    targetPowerBIMode: Literal[
        "Import",
        "DirectQuery",
        "Composite",
        "Fabric DirectQuery",
    ]
    appCount: int
    userRole: str
    createdAt: str
    status: str


class ObjectStats(BaseModel):
    tables: int
    columns: int
    calculations: int
    scripts: int
    visuals: int
    parameters: int


class Application(BaseModel):
    id: str
    projectId: str
    name: str
    spotfireFileName: str
    spotfireFileSize: str
    department: str
    criticality: str
    status: str
    coveragePct: float
    objectStats: ObjectStats
    latestRunId: Optional[str] = None
    latestRunStatus: str
    activeDecisionCount: int
    certificationStatus: str
    lastUpdated: str


# --------------------------------------------------------------------------
# Runs / Pipeline
# --------------------------------------------------------------------------

class PipelineStage(BaseModel):
    id: str
    name: str
    order: int
    status: Literal[
        "PENDING",
        "RUNNING",
        "COMPLETED",
        "FAILED",
    ]
    durationSeconds: Optional[int] = None
    summary: Optional[str] = None
    artifactUrl: Optional[str] = None


class RunEventLog(BaseModel):
    id: str
    timestamp: str
    level: Literal[
        "INFO",
        "WARN",
        "ERROR",
        "DEBUG",
    ]
    stage: str
    message: str


class RunSummary(BaseModel):
    totalMetrics: int
    passedMetrics: int
    failedMetrics: int
    inconclusiveMetrics: int
    blockedMetrics: int
    passRate: float


class MigrationRun(BaseModel):
    id: str
    applicationId: str
    runNumber: int
    triggeredBy: str
    triggerType: str
    status: str
    startedAt: str
    currentStage: str
    summary: RunSummary
    stages: List[PipelineStage]
    eventLogs: List[RunEventLog]


class CreateRunRequest(BaseModel):
    applicationId: str
    triggeredBy: str = "Dr. A. Vance (Lead Assurance Architect)"
    triggerType: str = "MANUAL"
    snapshotId: Optional[str] = None


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

GateStatus = Literal[
    "PASS",
    "FAIL",
    "BLOCKED",
    "INCONCLUSIVE",
]


class ValidationMetric(BaseModel):
    id: str
    runId: str
    metricName: str
    category: str
    sliceContext: str
    sourceValue: str
    targetValue: str
    absoluteDiff: float
    relativeDiffPct: float
    tolerancePct: float
    status: GateStatus
    evidenceId: str
    notes: Optional[str] = None


# --------------------------------------------------------------------------
# Journeys
# --------------------------------------------------------------------------

class JourneyStep(BaseModel):
    stepNumber: int
    actionType: str
    description: str
    expectedState: str
    actualState: str
    status: Literal[
        "PASS",
        "FAIL",
        "BLOCKED",
        "INCONCLUSIVE",
    ]
    durationMs: int
    traceSnapshotId: str


class UserJourney(BaseModel):
    id: str
    runId: str
    name: str
    persona: str
    description: str
    totalSteps: int
    passedSteps: int
    status: Literal[
        "PASS",
        "FAIL",
        "BLOCKED",
        "INCONCLUSIVE",
    ]
    executionTimeSec: float
    steps: List[JourneyStep]

# --------------------------------------------------------------------------
# Reviews
# --------------------------------------------------------------------------

class AuditEntry(BaseModel):
    timestamp: str
    actor: str
    action: str
    comment: str


class ReviewDecision(BaseModel):
    id: str
    applicationId: str
    objectName: str
    objectType: str
    category: str
    status: Literal[
        "PENDING",
        "APPROVED",
        "REJECTED",
        "RETURNED",
    ]
    sourceLanguage: str
    sourceCode: str
    targetLanguage: str
    targetCode: str
    aiRationale: str
    riskAssessment: str
    affectedVisuals: List[str]
    reviewer: str
    reviewDate: Optional[str] = None
    justification: Optional[str] = None
    auditTrail: List[AuditEntry]
    version: int = 1


class SubmitDecisionRequest(BaseModel):
    action: Literal[
        "APPROVED",
        "REJECTED",
        "RETURNED",
    ]
    justification: str
    reviewer: str
    expectedVersion: Optional[int] = None


# --------------------------------------------------------------------------
# Human Review
# --------------------------------------------------------------------------

HumanReviewStatus = Literal[
    "Pending Review",
    "Approved",
    "Rejected",
    "Manual Handling Required",
]


class HumanReviewItem(BaseModel):
    reviewId: str
    assessmentId: str
    objectName: str
    objectType: str
    spotfireFunctionality: str
    proposedPowerBIEquivalent: str
    reason: str
    blocker: bool = False
    proposedAction: Literal[
        "AUTO_TRANSPILE",
        "DAX_MEASURE_MAPPING",
        "MANUAL_REDESIGN",
    ]
    reviewStatus: HumanReviewStatus
    reviewerComment: Optional[str] = None
    reviewedBy: Optional[str] = None
    reviewedAt: Optional[str] = None


class HumanReviewDecisionRequest(BaseModel):
    reviewStatus: HumanReviewStatus
    reviewerComment: Optional[str] = None
    reviewedBy: str = "Dr. A. Vance"


# --------------------------------------------------------------------------
# Certification
# --------------------------------------------------------------------------

class CertificationGate(BaseModel):
    id: str
    name: str
    code: str
    description: str
    isMandatory: bool
    status: Literal[
        "PASS",
        "FAIL",
        "PENDING",
    ]
    scorePct: float
    thresholdPct: float
    owner: str
    signedOffBy: Optional[str] = None
    signedOffAt: Optional[str] = None
    failureReason: Optional[str] = None
    evidenceRef: str
