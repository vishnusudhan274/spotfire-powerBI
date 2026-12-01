export interface BackendInventoryObject {
  id: string;
  extractorObjectId?: string | null;
  name?: string | null;
  type?: string | null;
  subType?: string | null;
  sourceContainer?: string | null;
  sourceLocator?: string | null;
  expressionOrCode?: string | null;
  complexityScore?: number | null;
  upstreamCount?: number | null;
  downstreamCount?: number | null;
  upstreamDependencies?: string[];
  downstreamDependencies?: string[];
  extractorUpstreamDependencies?: string[];
  extractorDownstreamDependencies?: string[];
  notes?: string | null;
}

export interface BackendAssessmentItem {
  objectId?: string | null;
  id?: string | null;

  objectName?: string | null;
  name?: string | null;

  objectType?: string | null;
  type?: string | null;

  classification?: string | null;
  risk?: string | null;
  riskLevel?: string | null;

  confidence?: number | null;
  confidencePct?: number | null;

  ruleId?: string | null;
  matchedRule?: string | null;

  explanation?: string | null;
  reason?: string | null;

  proposedRoute?: string | null;
  powerBiEquivalent?: string | null;
  proposedAction?: string | null;

  actionType?: string | null;
  actionLabel?: string | null;

  isBlocker?: boolean | null;
  blockerDetails?: string | null;

  notes?: string | null;

  tier?: string | null;
  confidenceScore?: number | null;
  ruleMatched?: string | null;

  _extractorObjectId?: string | null;
  _sourceType?: string | null;
  _sourceSubType?: string | null;
  _sourceLocator?: string | null;
  _expressionOrCode?: string | null;
}

export interface BackendAssessmentResponse {
  applicationId: string;
  projectId: string;
  snapshotId: string;
  snapshotVersion: number;
  totalObjects: number;
  overallComplexity: string;
  averageComplexityScore: number;
  migrationReadinessScorePct: number;

  categoryCounts: {
    GREEN?: number;
    AMBER?: number;
    RED?: number;
    [key: string]: number | undefined;
  };

  assessments: BackendAssessmentItem[];
}

export interface BackendRunResponse {
  runId?: string;
  id?: string;

  applicationId?: string;
  projectId?: string;
  snapshotId?: string | null;

  status?: string | null;
  currentStage?: string | null;

  [key: string]: unknown;
}

/*
 * --------------------------------------------------------------------------
 * Migration state
 * --------------------------------------------------------------------------
 *
 * This represents the persisted UI/workflow state for an application.
 *
 * Important:
 * - RunRecord stores pipeline stage information.
 * - migration_state stores the Migration Workbench Stage 1-7 state.
 * - PostgreSQL is therefore the source of truth after browser refresh.
 */

export type MigrationRunStatus =
  | 'IN_RUN'
  | 'PAUSED'
  | 'CANCELLED'
  | 'COMPLETED'
  | 'BLOCKED'
  | 'FAILED';

export type MigrationView =
  | 'projects'
  | 'catalog'
  | 'workspace';

export interface MigrationStageResult {
  id: string;
  name: string;
  order: number;
  status: string;
  durationSeconds?: number | null;
  duration?: string | null;
  summary?: string | null;
  artifactUrl?: string | null;
}

export interface MigrationSnapshotState {
  id: string;
  version: number;
  isCurrent: boolean;
  sealedAt?: string | null;
  extractedCount: number;
}

export interface MigrationStateResponse {
  projectId: string;
  applicationId: string;

  currentStage: number;
  currentView: MigrationView;

  sourceFileName: string | null;
  sourceFileSize: number | null;

  snapshot: MigrationSnapshotState | null;

  activeRunId: string | null;
  runStatus: MigrationRunStatus;

  completedStages: number[];

  stageResults: MigrationStageResult[];
}

export interface MigrationStateUpdate {
  currentStage?: number | null;
  currentView?: MigrationView | null;

  snapshotId?: string | null;
  sourceFileName?: string | null;
  sourceFileSize?: number | null;

  activeRunId?: string | null;
  runStatus?: MigrationRunStatus | null;

  completedStages?: number[] | null;
}

/*
 * Real backend project.
 *
 * The backend may expose additional fields, so the optional
 * properties allow the UI to remain compatible with the API.
 */
export interface BackendProject {
  id: string;
  name: string;

  role?: string | null;
  workspace?: string | null;
  source?: string | null;
  mode?: string | null;
  workbooksCount?: number | null;
  description?: string | null;
  lead?: string | null;
  lastSync?: string | null;
}

/*
 * Real backend application.
 */
export interface BackendApplication {
  id: string;
  projectId: string;

  name: string;

  spotfireFileName?: string | null;
  spotfireFileSize?: string | number | null;

  department?: string | null;
  criticality?: string | null;

  status?: string | null;
  coveragePct?: number | null;

  objectStats?: {
    tables?: number | null;
    columns?: number | null;
    calculations?: number | null;
    scripts?: number | null;
    visuals?: number | null;
    parameters?: number | null;
  } | null;

  latestRunId?: string | null;
  latestRunStatus?: string | null;

  activeDecisionCount?: number | null;
  certificationStatus?: string | null;

  lastUpdated?: string | null;

  [key: string]: unknown;
}

export const API_BASE = '/api';

/* -------------------------------------------------------------------------- */
/* Internal helpers                                                           */
/* -------------------------------------------------------------------------- */

async function readErrorMessage(
  response: Response,
): Promise<string> {
  const message = await response.text();

  return message || response.statusText;
}

function requireId(
  value: string,
  fieldName: string,
): string {
  const normalized = value.trim();

  if (!normalized) {
    throw new Error(
      `${fieldName} is required.`,
    );
  }

  return normalized;
}

/* -------------------------------------------------------------------------- */
/* Projects                                                                   */
/* -------------------------------------------------------------------------- */

export async function getProjects(): Promise<BackendProject[]> {
  const response = await fetch(
    `${API_BASE}/v1/projects`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Projects API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  const payload = await response.json();

  /*
   * Support either:
   *
   * [
   *   {...}
   * ]
   *
   * or:
   *
   * {
   *   projects: [...]
   * }
   */
  const projects = Array.isArray(payload)
    ? payload
    : Array.isArray(payload?.projects)
      ? payload.projects
      : null;

  if (!projects) {
    throw new Error(
      'Projects API returned an unexpected response format.',
    );
  }

  return projects as BackendProject[];
}

/* -------------------------------------------------------------------------- */
/* Applications                                                               */
/* -------------------------------------------------------------------------- */

export async function getApplications(
  projectId: string,
): Promise<BackendApplication[]> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Applications API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  const payload = await response.json();

  const applications = Array.isArray(payload)
    ? payload
    : Array.isArray(payload?.applications)
      ? payload.applications
      : Array.isArray(payload?.items)
        ? payload.items
        : null;

  if (!applications) {
    throw new Error(
      'Applications API returned an unexpected response format.',
    );
  }

  return applications as BackendApplication[];
}

/* -------------------------------------------------------------------------- */
/* Migration state                                                            */
/* -------------------------------------------------------------------------- */

/**
 * Load the persisted Migration Workbench state.
 *
 * This is the API used after browser refresh and when reopening
 * an existing application from the Catalog.
 */
export async function getMigrationState(
  projectId: string,
  applicationId: string,
): Promise<MigrationStateResponse> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const normalizedApplicationId =
    requireId(
      applicationId,
      'applicationId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps/${encodeURIComponent(
      normalizedApplicationId,
    )}/migration-state`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Migration state API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  return (
    await response.json()
  ) as MigrationStateResponse;
}

/**
 * Persist only the migration-state fields supplied by the caller.
 *
 * This is intentionally a PATCH-style update implemented through PUT.
 * The backend must preserve fields that are omitted from the request.
 *
 * Explicit null is meaningful:
 *
 * snapshotId: null
 * activeRunId: null
 * sourceFileName: null
 *
 * means clear that state.
 */
export async function updateMigrationState(
  projectId: string,
  applicationId: string,
  update: MigrationStateUpdate,
): Promise<MigrationStateResponse> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const normalizedApplicationId =
    requireId(
      applicationId,
      'applicationId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps/${encodeURIComponent(
      normalizedApplicationId,
    )}/migration-state`,
    {
      method: 'PUT',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(update),
      keepalive: true,
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Migration state update failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  return (
    await response.json()
  ) as MigrationStateResponse;
}

/* -------------------------------------------------------------------------- */
/* Inventory                                                                  */
/* -------------------------------------------------------------------------- */

export async function getInventory(
  projectId: string,
  applicationId: string,
  snapshotId: string,
): Promise<BackendInventoryObject[]> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const normalizedApplicationId =
    requireId(
      applicationId,
      'applicationId',
    );

  const normalizedSnapshotId =
    requireId(
      snapshotId,
      'snapshotId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps/${encodeURIComponent(
      normalizedApplicationId,
    )}/inventory`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Inventory API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  const payload = await response.json();

  if (
    payload?.snapshotId &&
    payload.snapshotId !== normalizedSnapshotId
  ) {
    throw new Error(
      'Inventory data does not belong to the current uploaded DXP snapshot.',
    );
  }

  if (Array.isArray(payload)) {
    return payload;
  }

  if (Array.isArray(payload?.items)) {
    return payload.items;
  }

  if (Array.isArray(payload?.objects)) {
    return payload.objects;
  }

  throw new Error(
    'Inventory API returned an unexpected response format.',
  );
}

/* -------------------------------------------------------------------------- */
/* Assessment                                                                 */
/* -------------------------------------------------------------------------- */

function normalizeAssessmentItem(
  item: BackendAssessmentItem,
): BackendAssessmentItem {
  const tier = String(
    item.tier ?? '',
  )
    .trim()
    .toUpperCase();

  let classification:
    | string
    | null = null;

  if (tier === 'GREEN') {
    classification = 'GREEN';
  } else if (tier === 'AMBER') {
    classification = 'AMBER';
  } else if (tier === 'RED') {
    classification = 'RED';
  }

  const confidence =
    typeof item.confidenceScore === 'number'
      ? item.confidenceScore
      : null;

  const ruleId =
    item.ruleMatched &&
    String(
      item.ruleMatched,
    ).trim().length > 0
      ? item.ruleMatched
      : null;

  const explanation =
    item.reason &&
    String(
      item.reason,
    ).trim().length > 0
      ? item.reason
      : null;

  const proposedAction =
    item.proposedAction &&
    String(
      item.proposedAction,
    ).trim().length > 0
      ? item.proposedAction
      : null;

  let proposedRoute:
    | string
    | null = null;

  switch (
    String(
      proposedAction ?? '',
    ).toUpperCase()
  ) {
    case 'DAX_MEASURE_MAPPING':
      proposedRoute = 'DAX measure';
      break;

    case 'MANUAL_REDESIGN':
      proposedRoute =
        'Manual Intervention';
      break;

    case 'AUTO_TRANSPILE':
      proposedRoute =
        'Power Query (M)';
      break;

    default:
      proposedRoute = null;
  }

  return {
    ...item,

    classification,
    risk: classification,
    riskLevel: classification,

    confidence,
    confidencePct: confidence,

    ruleId,
    matchedRule: ruleId,

    explanation,
    reason: explanation,

    proposedAction,
    actionType: proposedAction,
    actionLabel: proposedAction,

    proposedRoute,

    isBlocker:
      typeof item.isBlocker === 'boolean'
        ? item.isBlocker
        : false,

    blockerDetails:
      item.blockerDetails ?? null,

    objectId:
      item.objectId ??
      item.id ??
      null,

    objectName:
      item.objectName ??
      item.name ??
      'Unnamed',

    objectType:
      item.objectType ??
      item.type ??
      null,
  };
}

export async function getAssessment(
  projectId: string,
  applicationId: string,
  snapshotId: string,
): Promise<BackendAssessmentResponse> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const normalizedApplicationId =
    requireId(
      applicationId,
      'applicationId',
    );

  const normalizedSnapshotId =
    requireId(
      snapshotId,
      'snapshotId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps/${encodeURIComponent(
      normalizedApplicationId,
    )}/assessment`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Assessment API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  const payload =
    await response.json();

  if (
    !payload ||
    !Array.isArray(
      payload.assessments,
    ) ||
    typeof payload.totalObjects !==
      'number'
  ) {
    throw new Error(
      'Assessment API returned an unexpected response format.',
    );
  }

  if (
    payload.snapshotId &&
    payload.snapshotId !==
      normalizedSnapshotId
  ) {
    throw new Error(
      'Assessment data does not belong to the current uploaded DXP snapshot.',
    );
  }

  const normalizedAssessments =
    payload.assessments.map(
      (
        item: BackendAssessmentItem,
      ) =>
        normalizeAssessmentItem(
          item,
        ),
    );

  return {
    applicationId:
      payload.applicationId,

    projectId:
      payload.projectId,

    snapshotId:
      payload.snapshotId,

    snapshotVersion:
      payload.snapshotVersion,

    totalObjects:
      payload.totalObjects,

    overallComplexity:
      payload.overallComplexity,

    averageComplexityScore:
      payload.averageComplexityScore,

    migrationReadinessScorePct:
      payload.migrationReadinessScorePct,

    categoryCounts: {
      GREEN:
        payload.categoryCounts?.GREEN ??
        0,

      AMBER:
        payload.categoryCounts?.AMBER ??
        0,

      RED:
        payload.categoryCounts?.RED ??
        0,
    },

    assessments:
      normalizedAssessments,
  };
}

/* -------------------------------------------------------------------------- */
/* Cancel run                                                                 */
/* -------------------------------------------------------------------------- */

/**
 * Cancel a real persisted backend migration run.
 *
 * The backend endpoint updates RunRecord.status to CANCELLED.
 * The pipeline orchestrator then observes that persisted state.
 */
export async function cancelRun(
  projectId: string,
  applicationId: string,
  runId: string,
): Promise<BackendRunResponse> {
  const normalizedProjectId =
    requireId(
      projectId,
      'projectId',
    );

  const normalizedApplicationId =
    requireId(
      applicationId,
      'applicationId',
    );

  const normalizedRunId =
    requireId(
      runId,
      'runId',
    );

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      normalizedProjectId,
    )}/apps/${encodeURIComponent(
      normalizedApplicationId,
    )}/runs/${encodeURIComponent(
      normalizedRunId,
    )}/cancel`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message =
      await readErrorMessage(response);

    throw new Error(
      `Cancel run API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  return (
    await response.json()
  ) as BackendRunResponse;
}
/* -------------------------------------------------------------------------- */
/* Certification (Stage 7)                                                    */
/* -------------------------------------------------------------------------- */

export interface BackendCertificationGate {
  id: string;
  code: string;
  name: string;
  description: string;
  isMandatory: boolean;
  status: 'PASS' | 'FAIL' | 'PENDING';
  scorePct: number;
  thresholdPct: number;
  owner: string;
  signedOffBy?: string | null;
  signedOffAt?: string | null;
  failureReason?: string | null;
  evidenceRef: string;
  /* Optional: which workflow stage this gate checks, and how long that check took. */
  stageName?: string | null;
  durationSeconds?: number | null;
  checkedAt?: string | null;
}

export interface BackendCertificationSummary {
  totalGates: number;
  passedGates: number;
  failedGates: number;
  pendingGates: number;
  mandatoryNotPassed: number;
  canRelease: boolean;
}

export interface BackendReleaseRecord {
  releaseId: string;
  runId: string;
  releasedBy: string;
  releasedAt: string;
  gateManifestSha256: string;
  published: boolean;
  note: string;
  alreadyReleased?: boolean;
}

export interface BackendCertification {
  runId: string;
  gates: BackendCertificationGate[];
  summary: BackendCertificationSummary;
  release: BackendReleaseRecord | null;
}

/*
 * Error that keeps the HTTP status so the UI can react to 409 / 412
 * (gates changed, duplicate request) differently from other failures.
 */
export class CertificationApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'CertificationApiError';
    this.status = status;
  }
}

export function newIdempotencyKey(): string {
  if (
    typeof crypto !== 'undefined' &&
    typeof crypto.randomUUID === 'function'
  ) {
    return crypto.randomUUID();
  }

  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function readCertificationError(
  response: Response,
  label: string,
): Promise<string> {
  const raw = await readErrorMessage(response);
  let detail: string = raw;

  try {
    const parsed = JSON.parse(raw);
    const d = parsed?.detail;

    if (typeof d === 'string') {
      detail = d;
    } else if (d && typeof d === 'object') {
      const blocking = Array.isArray(d.blocking)
        ? d.blocking
            .map(
              (b: { name?: string; status?: string; reason?: string }) =>
                `${b.name} (${b.status})${b.reason ? `: ${b.reason}` : ''}`,
            )
            .join(' | ')
        : '';

      detail = [d.message, blocking].filter(Boolean).join(' ');
    }
  } catch {
    /* not JSON: keep the raw text */
  }

  return `${label} (${response.status}): ${detail || response.statusText}`;
}

export async function getCertification(
  projectId: string,
  applicationId: string,
  runId: string,
): Promise<BackendCertification> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      requireId(projectId, 'projectId'),
    )}/apps/${encodeURIComponent(
      requireId(applicationId, 'applicationId'),
    )}/certification?run_id=${encodeURIComponent(
      requireId(runId, 'runId'),
    )}`,
    {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store', /* never show a cached copy of the gates */
    },
  );

  if (!response.ok) {
    throw new Error(
      await readCertificationError(response, 'Certification API failed'),
    );
  }

  return (await response.json()) as BackendCertification;
}

/*
 * DEMO AUTH: the backend currently reads the role from the X-User-Role header
 * (app/auth.py). Release needs "release_manager"; the default role "admin" is
 * deliberately NOT allowed to release. Replace this with the real signed-in
 * user's role when real authentication exists.
 *
 * The same idempotencyKey must be reused if the same click is retried, so one
 * logical approval can never be recorded twice.
 */
export async function releaseCertification(
  projectId: string,
  applicationId: string,
  runId: string,
  options?: { rationale?: string; idempotencyKey?: string },
): Promise<BackendReleaseRecord> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      requireId(projectId, 'projectId'),
    )}/apps/${encodeURIComponent(
      requireId(applicationId, 'applicationId'),
    )}/certification/release?run_id=${encodeURIComponent(
      requireId(runId, 'runId'),
    )}`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-User-Role': 'release_manager',
        'Idempotency-Key': options?.idempotencyKey ?? newIdempotencyKey(),
      },
      body: JSON.stringify({
        rationale: options?.rationale ?? '',
      }),
    },
  );

  if (!response.ok) {
    throw new CertificationApiError(
      await readCertificationError(response, 'Release failed'),
      response.status,
    );
  }

  return (await response.json()) as BackendReleaseRecord;
}

/* -------------------------------------------------------------------------- */
/* Certification sign-offs (Stage 7, Part 3)                                  */
/* -------------------------------------------------------------------------- */

export interface BackendSignoff {
  gateId: string;
  signedBy: string;
  role: string;
  comment: string;
  signedAt: string;
  gateStatus?: string | null;
  scorePct?: number | null;
}

export interface SignoffRequest {
  signedBy: string;
  comment: string;
  gateStatus: string;
  scorePct: number;
}

/*
 * Reads every sign-off recorded for one run. Returns an empty list when none exist.
 */
export async function getSignoffs(
  projectId: string,
  applicationId: string,
  runId: string,
): Promise<BackendSignoff[]> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      requireId(projectId, 'projectId'),
    )}/apps/${encodeURIComponent(
      requireId(applicationId, 'applicationId'),
    )}/certification/signoffs?run_id=${encodeURIComponent(
      requireId(runId, 'runId'),
    )}`,
    {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    },
  );

  if (!response.ok) {
    throw new CertificationApiError(
      await readCertificationError(response, 'Sign-off list failed'),
      response.status,
    );
  }

  const payload = await response.json();

  return Array.isArray(payload?.signoffs)
    ? (payload.signoffs as BackendSignoff[])
    : [];
}

/*
 * Records the sign-off of one gate.
 *
 * DEMO AUTH: like release, the backend reads the role from X-User-Role.
 * "reviewer" may sign; "admin" and "release_manager" may not.
 * The same idempotencyKey must be reused when the same click is retried.
 */
export async function signOffGate(
  projectId: string,
  applicationId: string,
  runId: string,
  gateId: string,
  body: SignoffRequest,
  idempotencyKey?: string,
): Promise<BackendSignoff> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      requireId(projectId, 'projectId'),
    )}/apps/${encodeURIComponent(
      requireId(applicationId, 'applicationId'),
    )}/certification/gates/${encodeURIComponent(
      requireId(gateId, 'gateId'),
    )}/signoff?run_id=${encodeURIComponent(requireId(runId, 'runId'))}`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-User-Role': 'reviewer',
        'Idempotency-Key': idempotencyKey ?? newIdempotencyKey(),
      },
      body: JSON.stringify(body),
    },
  );

  if (!response.ok) {
    throw new CertificationApiError(
      await readCertificationError(response, 'Sign-off failed'),
      response.status,
    );
  }

  return (await response.json()) as BackendSignoff;
}

/* -------------------------------------------------------------------------- */
/* Recompute gates (used by "Refresh gates")                                  */
/* -------------------------------------------------------------------------- */

/*
 * Asks the backend to recompute the certification gates from the latest
 * Stage 5 (metric parity) and Stage 6 (journey) results.
 *
 * Returns 'RECOMPUTED' when the backend did it, or 'NOT_AVAILABLE' when the
 * backend has no such endpoint yet (404 / 405). Any other failure throws.
 */
export async function recomputeCertification(
  projectId: string,
  applicationId: string,
  runId: string,
): Promise<'RECOMPUTED' | 'NOT_AVAILABLE'> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      requireId(projectId, 'projectId'),
    )}/apps/${encodeURIComponent(
      requireId(applicationId, 'applicationId'),
    )}/certification/recompute?run_id=${encodeURIComponent(
      requireId(runId, 'runId'),
    )}`,
    {
      method: 'POST',
      headers: { Accept: 'application/json' },
    },
  );

  if (response.status === 404 || response.status === 405) {
    return 'NOT_AVAILABLE';
  }

  if (!response.ok) {
    throw new CertificationApiError(
      await readCertificationError(response, 'Recompute failed'),
      response.status,
    );
  }

  return 'RECOMPUTED';
}