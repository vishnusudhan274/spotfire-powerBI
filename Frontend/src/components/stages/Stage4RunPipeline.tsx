import React, { useEffect, useMemo, useState } from 'react';
import {
  Table2,
  UserCheck2,
  XCircle,
  Check,
  Terminal,
  RotateCw,
} from 'lucide-react';
import { DesktopRunPanel } from './DesktopRunPanel';

interface Stage4RunPipelineProps {
  projectId: string | null | undefined;
  applicationId: string | null | undefined;
  onCompleteStage: () => void;
  onNextStage: () => void;
  onNavigateStage?: (stage: number) => void;

  /*
   * Snapshot created by Stage 1.
   * This is required when creating a backend assurance run.
   */
  snapshotId: string | null;

  /*
   * Run created by this frontend session.
   */
  activeRunId: string | null;

  /*
   * Notify App.tsx when the backend creates a run.
   */
  onRunCreated: (runId: string) => void;
}

interface BackendStage {
  id: string;
  name: string;
  order: number;
  status: string;
  durationSeconds?: number | null;
  duration?: string | null;
  summary?: string | null;
  artifactUrl?: string | null;
}

interface BackendRunLog {
  id?: string;
  time?: string;
  timestamp?: string;
  level?: string;
  stage?: string;
  message?: string;
}

interface BackendRunMetrics {
  totalEvaluatedSlices?: number;
  passedParity?: number;
  failedDiscrepancies?: number;
  blockedDependencies?: number;
  inconclusiveMetrics?: number;
  currentPassRate?: string;
  targetSla?: string;
}

interface BackendRun {
  runId: string | null;
  runNumber?: number | null;
  projectId: string;
  applicationId: string;
  snapshotId?: string | null;
  status: string;
  currentStage?: string | null;
  triggerType?: string | null;
  triggeredBy?: string | null;
  triggeredAt?: string | null;
  stages: BackendStage[];
  metrics: BackendRunMetrics;
  logs: BackendRunLog[];
}

const API_BASE = '/api';

const DISPLAY_PHASES = [
  {
    key: 'generate',
    name: 'Generate',
    fallbackDetail: 'TMDL Model & DAX Synthesis',
    matches: ['discover', 'assess', 'generate'],
  },
  {
    key: 'build',
    name: 'Build',
    fallbackDetail: 'PBIP Bundle Compilation',
    matches: ['build', 'compile', 'package'],
  },
  {
    key: 'deploy',
    name: 'Deploy',
    fallbackDetail: 'Fabric Workspace Deployment',
    matches: ['deploy', 'publish', 'build'],
  },
  {
    key: 'refresh',
    name: 'Refresh',
    fallbackDetail: 'VertiPaq Dataset Ingestion',
    matches: ['refresh'],
  },
] as const;

async function getRun(
  projectId: string,
  applicationId: string,
  runId: string,
): Promise<BackendRun> {
  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      projectId,
    )}/apps/${encodeURIComponent(applicationId)}/runs/${encodeURIComponent(
      runId,
    )}`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
    },
  );

  if (!response.ok) {
    const message = await response.text();

    throw new Error(
      `Run API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  return (await response.json()) as BackendRun;
}

async function startMigrationRun(
  projectId: string,
  applicationId: string,
  snapshotId: string,
): Promise<BackendRun> {
  const requestBody = {
    applicationId,
    triggeredBy: 'Lakshna',
    triggerType: 'MANUAL',
    snapshotId,
  };

  const response = await fetch(
    `${API_BASE}/v1/projects/${encodeURIComponent(
      projectId,
    )}/apps/${encodeURIComponent(applicationId)}/runs`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'x-user-role': 'admin',
        'x-user-name': 'Lakshna',
      },
      body: JSON.stringify(requestBody),
    },
  );

  if (!response.ok) {
    const message = await response.text();

    throw new Error(
      `Start run API failed (${response.status}): ${
        message || response.statusText
      }`,
    );
  }

  return (await response.json()) as BackendRun;
}

function normalizeStatus(status?: string | null): string {
  return String(status ?? '')
    .trim()
    .toUpperCase()
    .replace(/[\s-]+/g, '_');
}

function isCompletedStatus(status?: string | null): boolean {
  const normalized = normalizeStatus(status);

  return ['COMPLETED', 'COMPLETE', 'SUCCESS', 'SUCCEEDED', 'PASSED'].includes(
    normalized,
  );
}

function isActiveStatus(status?: string | null): boolean {
  const normalized = normalizeStatus(status);

  return ['RUNNING', 'IN_PROGRESS', 'ACTIVE', 'PROCESSING'].includes(
    normalized,
  );
}

function isBlockedStatus(status?: string | null): boolean {
  const normalized = normalizeStatus(status);

  return [
    'BLOCKED',
    'WAITING',
    'PAUSED',
    'PENDING_USER',
    'ONGOING',
    'NOT_STARTED',
  ].includes(normalized);
}

function isFailedStatus(status?: string | null): boolean {
  const normalized = normalizeStatus(status);

  return ['FAILED', 'ERROR'].includes(normalized);
}

function formatTriggeredAt(value?: string | null): string {
  if (!value) return '—';

  const date = new Date(value);

  if (Number.isNaN(date.getTime())) {
    return value;
  }

  return date.toLocaleString();
}

function findBackendStage(
  stages: BackendStage[],
  phaseMatches: readonly string[],
): BackendStage | undefined {
  return stages.find((stage) => {
    const key = String(stage.id ?? '').toLowerCase();
    const name = String(stage.name ?? '').toLowerCase();

    return phaseMatches.some(
      (match) => key.includes(match) || name.includes(match),
    );
  });
}

function getPhaseStatus(
  stage?: BackendStage,
): 'completed' | 'active' | 'pending' | 'failed' | 'ongoing' {
  if (!stage) return 'pending';

  if (isCompletedStatus(stage.status)) {
    return 'completed';
  }

  if (isBlockedStatus(stage.status)) {
    return 'ongoing';
  }

  if (isFailedStatus(stage.status)) {
    return 'failed';
  }

  if (isActiveStatus(stage.status)) {
    return 'active';
  }

  return 'pending';
}

function formatDuration(stage?: BackendStage, active = false): string {
  if (!stage) return '-';

  if (
    typeof stage.durationSeconds === 'number' &&
    Number.isFinite(stage.durationSeconds)
  ) {
    return active
      ? `${stage.durationSeconds}s (Active)`
      : `${stage.durationSeconds}s`;
  }

  if (stage.duration) {
    return active ? `${stage.duration} (Active)` : stage.duration;
  }

  return active ? 'Active' : '-';
}

export const Stage4RunPipeline: React.FC<Stage4RunPipelineProps> = ({
  projectId,
  applicationId,
  onCompleteStage,
  onNextStage,
  onNavigateStage,
  snapshotId,
  activeRunId,
  onRunCreated,
}) => {
  const [run, setRun] = useState<BackendRun | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isStarting, setIsStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [logFilter, setLogFilter] = useState<
    'ALL' | 'INFO' | 'WARN' | 'ERROR'
  >('ALL');

  const [isCancellationRequested, setIsCancellationRequested] =
    useState(false);

  /*
   * Load the exact active run when App.tsx already knows its ID.
   *
   * Otherwise load the latest backend run, but only use it when:
   * - there is no current snapshot, OR
   * - the backend run belongs to the current uploaded snapshot.
   */
  useEffect(() => {
    let cancelled = false;

    const loadRun = async () => {
      /*
       * A null activeRunId means "new run". Never fall back to /runs/latest,
       * otherwise a previous run will reappear on the screen.
       */
      if (!activeRunId) {
        setRun(null);
        setError(null);
        setIsLoading(false);
        return;
      }

      if (!projectId || !applicationId) {
        setRun(null);
        setError('Project/application context is missing.');
        setIsLoading(false);
        return;
      }

      try {
        setIsLoading(true);
        setError(null);

        const loadedRun = await getRun(
          projectId,
          applicationId,
          activeRunId,
        );

        if (cancelled) return;

        if (
          snapshotId &&
          loadedRun.snapshotId &&
          loadedRun.snapshotId !== snapshotId
        ) {
          setRun(null);
          setError(
            'The selected run belongs to a different DXP snapshot. Start a new run for the current snapshot.',
          );
          return;
        }

        setRun(loadedRun);

        if (loadedRun.runId) {
          onRunCreated(loadedRun.runId);
        }
      } catch (err) {
        if (!cancelled) {
          setRun(null);
          setError(
            err instanceof Error
              ? err.message
              : 'Unable to load migration run.',
          );
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    void loadRun();

    return () => {
      cancelled = true;
    };
  }, [
    activeRunId,
    applicationId,
    onRunCreated,
    projectId,
    snapshotId,
  ]);

  /*
   * Poll the exact active backend run.
   */
  useEffect(() => {
    if (!run?.runId) {
      return;
    }

    /*
     * A Desktop run sits in BLOCKED while it waits for Power BI Desktop; the run resumes by itself
     * when the agent uploads its results, so keep polling through BLOCKED too.
     */
    if (!isActiveStatus(run.status) && normalizeStatus(run.status) !== 'BLOCKED') {
      return;
    }

    const interval = window.setInterval(async () => {
      try {
        if (!projectId || !applicationId) {
          return;
        }

        const latest = await getRun(
          projectId,
          applicationId,
          run.runId as string,
        );

        setRun(latest);

        if (latest.runId) {
          onRunCreated(latest.runId);
        }
      } catch {
        /*
         * Keep the last known run state if a polling request
         * temporarily fails.
         */
      }
    }, 2000);

    return () => {
      window.clearInterval(interval);
    };
  }, [
    applicationId,
    onRunCreated,
    projectId,
    run?.runId,
    run?.status,
  ]);

  /*
   * Start a backend migration assurance run using
   * the snapshot produced by Stage 1.
   */
  const handleStartRun = async () => {
    if (!snapshotId) {
      setError(
        'No uploaded DXP snapshot is available. Return to Stage 1 and upload the workbook before starting the migration run.',
      );
      return;
    }

    try {
      setIsStarting(true);
      setError(null);
      setIsCancellationRequested(false);

      if (!projectId || !applicationId) {
        throw new Error(
          'Project/application context is missing. Cannot start the migration run.',
        );
      }

      const started = await startMigrationRun(
        projectId,
        applicationId,
        snapshotId,
      );

      setRun(started);

      if (started.runId) {
        onRunCreated(started.runId);
      }

      onCompleteStage();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : 'Unable to start migration run.',
      );
    } finally {
      setIsStarting(false);
    }
  };

  const backendStatus = normalizeStatus(run?.status);

  const displayStatus = isCancellationRequested
    ? 'CANCEL REQUESTED'
    : backendStatus === 'IDLE'
      ? 'IDLE'
      : backendStatus === 'COMPLETED'
        ? 'COMPLETED'
        : backendStatus === 'FAILED'
          ? 'FAILED'
          : backendStatus === 'BLOCKED'
            ? 'BLOCKED'
            : isActiveStatus(run?.status)
              ? 'IN PROGRESS'
              : backendStatus || 'UNKNOWN';

  const displayRunNumber =
    run?.runNumber != null ? `#${run.runNumber}` : '—';

  const displayRunId = run?.runId ?? 'No run started';

  const displayTrigger = run?.triggeredBy ?? '—';

  const displayTriggerType = run?.triggerType ?? '—';

  const pipelineSteps = useMemo(() => {
    return DISPLAY_PHASES.map((phase) => {
      const backendStage = findBackendStage(run?.stages ?? [], phase.matches);

      const status = getPhaseStatus(backendStage);

      const isActive = status === 'active';

      return {
        key: phase.key,
        name: phase.name,
        duration: formatDuration(backendStage, isActive),
        status,
        detail: backendStage?.summary ?? phase.fallbackDetail,
      };
    });
  }, [run?.stages]);

  /*
   * How each pipeline node looks.
   * - Before a run starts nothing is shown as working: every node is a plain idle circle.
   * - Refresh is the slow step, so once the earlier steps are done and the run is still going
   *   (running, or waiting for Power BI Desktop to upload its results) it shows the spinner.
   * - When the backend reports the step (or the whole run) as completed, it shows the tick.
   */
  const runIsGoing =
    !!run?.runId &&
    (isActiveStatus(run?.status) || normalizeStatus(run?.status) === 'BLOCKED');

  const nodeStates = pipelineSteps.map((st, idx) => {
    const earlier = pipelineSteps.slice(0, idx);
    const isRefresh = st.key === 'refresh';

    const isFailed = st.status === 'failed';

    const isDone =
      st.status === 'completed' ||
      (isRefresh && backendStatus === 'COMPLETED' && !isFailed);

    const earlierDone = earlier.some((p) => p.status === 'completed');
    const earlierBusy = earlier.some((p) => p.status === 'active');

    const isWorking =
      !isDone &&
      !isFailed &&
      runIsGoing &&
      (isRefresh
        ? earlierDone && !earlierBusy
        : st.status === 'active');

    return { isDone, isFailed, isWorking };
  });

  const metrics = run?.metrics ?? {
    totalEvaluatedSlices: 0,
    passedParity: 0,
    failedDiscrepancies: 0,
    blockedDependencies: 0,
    inconclusiveMetrics: 0,
    currentPassRate: '0%',
    targetSla: '99.9%',
  };

  const logs = run?.logs ?? [];

  const filteredLogs = logs.filter((log) => {
    if (logFilter === 'ALL') {
      return true;
    }

    return String(log.level ?? '').toUpperCase() === logFilter;
  });

  const isRealRunActive = isActiveStatus(run?.status);

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">
              Migration Execution Run {displayRunNumber}
            </h1>

            <span
              className={`px-2 py-0.5 text-xs font-semibold rounded flex items-center gap-1 ${
                isRealRunActive
                  ? 'text-[#0070D2] bg-blue-50 border border-blue-200'
                  : backendStatus === 'COMPLETED'
                    ? 'text-emerald-700 bg-emerald-50 border border-emerald-200'
                    : backendStatus === 'FAILED'
                      ? 'text-red-700 bg-red-50 border border-red-200'
                      : backendStatus === 'BLOCKED'
                        ? 'text-purple-700 bg-purple-50 border border-purple-200'
                        : 'text-slate-600 bg-slate-100 border border-slate-200'
              }`}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  isRealRunActive
                    ? 'bg-[#0070D2] animate-pulse'
                    : backendStatus === 'COMPLETED'
                      ? 'bg-emerald-500'
                      : backendStatus === 'FAILED'
                        ? 'bg-red-500'
                        : backendStatus === 'BLOCKED'
                          ? 'bg-purple-500'
                          : 'bg-slate-400'
                }`}
              />

              {displayStatus}
            </span>

            {run?.triggerType && (
              <span className="px-2 py-0.5 text-xs font-bold text-slate-600 bg-slate-100 rounded">
                {displayTriggerType}
              </span>
            )}
          </div>

          <p className="text-xs text-slate-500 mt-1">
            Run ID:{' '}
            <span className="font-mono font-medium text-slate-700">
              {displayRunId}
            </span>{' '}
            • Triggered by:{' '}
            <span className="font-medium text-slate-700">
              {displayTrigger}
            </span>{' '}
            at{' '}
            <span className="font-medium text-slate-700">
              {formatTriggeredAt(run?.triggeredAt)}
            </span>
          </p>

          {run?.snapshotId && (
            <p className="text-[11px] text-slate-400 mt-1 font-mono">
              Snapshot: {run.snapshotId}
            </p>
          )}

          {error && (
            <div className="mt-2 text-xs text-red-600">
              {error}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={() =>
              onNavigateStage ? onNavigateStage(5) : onNextStage()
            }
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors cursor-pointer"
          >
            <Table2 className="w-4 h-4 text-slate-600" />
            <span>Metric Parity Validation</span>
          </button>

          <button
            onClick={() =>
              onNavigateStage ? onNavigateStage(6) : onNextStage()
            }
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors cursor-pointer"
          >
            <UserCheck2 className="w-4 h-4 text-slate-600" />
            <span>User Journey Replay</span>
          </button>

          <button
            onClick={() => {
              /*
               * There is no backend cancellation endpoint.
               * This only changes the UI request state.
               */
              setIsCancellationRequested(!isCancellationRequested);
            }}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-white bg-[#D93025] hover:bg-red-700 rounded shadow-xs transition-colors cursor-pointer"
          >
            <XCircle className="w-4 h-4 text-white" />

            <span>
              {isCancellationRequested ? 'Resume Run' : 'Cancel Run'}
            </span>
          </button>
        </div>
      </div>

      {/* Power BI Desktop steps (renders only in Desktop mode) */}
      <DesktopRunPanel runId={run?.runId} />

      {/* Snapshot status */}
      {!snapshotId && !run?.runId && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 text-xs text-amber-800">
          <div className="font-bold">DXP snapshot required</div>

          <div className="mt-1">
            Upload the Spotfire workbook in Stage 1 before starting a migration
            assurance run.
          </div>
        </div>
      )}

      {/* Start / loading state */}
      {!isLoading && !run?.runId && !isStarting && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 flex items-center justify-between">
          <div>
            <div className="text-xs font-bold text-slate-900">
              No migration run started
            </div>

            <div className="text-xs text-slate-500 mt-1">
              Start the backend migration assurance run using the snapshot
              created during Stage 1.
            </div>
          </div>

          <button
            onClick={() => void handleStartRun()}
            disabled={!snapshotId}
            className="flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-[#0070D2] hover:bg-blue-700 rounded shadow-xs transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <RotateCw className="w-4 h-4" />
            Start Migration Run
          </button>
        </div>
      )}

      {isStarting && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 flex items-center gap-3">
          <RotateCw className="w-4 h-4 text-[#0070D2] animate-spin" />

          <div>
            <div className="text-xs font-bold text-slate-900">
              Starting migration run...
            </div>

            <div className="text-xs text-slate-500 mt-1">
              Creating the backend run using the uploaded DXP snapshot and
              starting the assurance pipeline.
            </div>
          </div>
        </div>
      )}

      {/* 4-Step Pipeline */}
      <div className="bg-white p-6 rounded-lg border border-[#E3E8EF] shadow-xs space-y-4">
        <div className="flex items-center justify-between">
          <div className="text-xs font-bold text-slate-900">
            Pipeline Mechanism: Generate → Build → Deploy → Refresh
          </div>

          <span className="text-[11px] font-mono text-slate-400">
            Target: Backend Assurance Pipeline
          </span>
        </div>

        <div className="pt-2 pb-2 px-4">
          <div className="flex items-start justify-between relative">
            {pipelineSteps.map((st, idx) => {
              const isLast = idx === pipelineSteps.length - 1;

              const { isDone, isFailed, isWorking } = nodeStates[idx];

              return (
                <React.Fragment key={st.name}>
                  <div className="flex flex-col items-center relative z-10 min-w-[100px]">
                    <div
                      className={`w-9 h-9 rounded-full flex items-center justify-center text-xs font-bold transition-all shadow-xs ${
                        isDone
                          ? 'bg-emerald-50 text-emerald-700 border-2 border-emerald-500'
                          : isFailed
                            ? 'bg-red-50 text-red-700 border-2 border-red-500'
                            : isWorking
                              ? 'bg-blue-50 text-[#0070D2] border-2 border-[#0070D2] ring-4 ring-blue-100 ring-offset-1'
                              : 'bg-white text-slate-400 border-2 border-slate-300'
                      }`}
                      title={st.detail}
                    >
                      {isDone ? (
                        <Check className="w-4 h-4 stroke-[3]" />
                      ) : isFailed ? (
                        <XCircle className="w-4 h-4" />
                      ) : isWorking ? (
                        <RotateCw className="w-4 h-4 stroke-[2.5] animate-spin" />
                      ) : (
                        <span className="w-2 h-2 rounded-full bg-slate-300" />
                      )}
                    </div>

                    <div className="text-xs font-bold mt-2 text-center text-slate-900">
                      {st.name}
                    </div>

                    <div
                      className={`text-[11px] font-mono ${
                        isWorking
                          ? 'text-[#0070D2] font-bold'
                          : isFailed
                            ? 'text-red-600 font-bold'
                            : 'text-slate-500'
                      }`}
                    >
                      {isWorking && st.duration === '-' ? 'In progress' : st.duration}
                    </div>
                  </div>

                  {!isLast && (
                    <div className="flex-1 px-2 mt-4">
                      <div
                        className={`h-1 w-full rounded-full ${
                          nodeStates[idx + 1]?.isDone
                            ? 'bg-emerald-500'
                            : nodeStates[idx + 1]?.isWorking
                              ? 'bg-[#0070D2]'
                              : 'bg-slate-200'
                        }`}
                      />
                    </div>
                  )}
                </React.Fragment>
              );
            })}
          </div>
        </div>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            TOTAL EVALUATED SLICES
          </div>

          <div className="text-2xl font-bold text-slate-900 tabular-nums mt-1">
            {metrics.totalEvaluatedSlices ?? 0}
          </div>

          <div className="text-[11px] text-slate-400 mt-1">
            Formula & aggregate checks
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-emerald-400 shadow-xs">
          <div className="text-[11px] font-semibold text-emerald-700 uppercase tracking-wider">
            PASSED PARITY
          </div>

          <div className="text-2xl font-bold text-emerald-600 tabular-nums mt-1">
            {metrics.passedParity ?? 0}
          </div>

          <div className="text-[11px] text-slate-400 mt-1">
            Within defined tolerance
          </div>
        </div>

        <div className="bg-red-50/60 p-4 rounded-lg border border-red-200 shadow-xs">
          <div className="text-[11px] font-semibold text-[#D93025] uppercase tracking-wider">
            FAILED DISCREPANCIES
          </div>

          <div className="text-2xl font-bold text-[#D93025] tabular-nums mt-1">
            {metrics.failedDiscrepancies ?? 0}
          </div>

          <div className="text-[11px] text-slate-400 mt-1">
            Breached tolerance threshold
          </div>
        </div>

        <div className="bg-purple-50/60 p-4 rounded-lg border border-purple-200 shadow-xs">
          <div className="text-[11px] font-semibold text-purple-700 uppercase tracking-wider">
            BLOCKED DEPENDENCIES
          </div>

          <div className="text-2xl font-bold text-purple-700 tabular-nums mt-1">
            {metrics.blockedDependencies ?? 0}
          </div>

          <div className="text-[11px] text-slate-400 mt-1">
            Awaiting human review
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            CURRENT PASS RATE
          </div>

          <div className="text-2xl font-bold text-[#E08A00] tabular-nums mt-1">
            {metrics.currentPassRate ?? '0%'}
          </div>

          <div className="text-[11px] text-slate-400 mt-1">
            Target SLA: {metrics.targetSla ?? '99.9%'}
          </div>
        </div>
      </div>

      {/* Live Pipeline Event Log */}
      <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 space-y-4">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-slate-700" />

            <h3 className="text-xs font-bold text-slate-900">
              Live Pipeline Event Log & Diagnostic Stream
            </h3>
          </div>

          <div className="flex items-center gap-1">
            {(['ALL', 'INFO', 'WARN', 'ERROR'] as const).map((filter) => (
              <button
                key={filter}
                onClick={() => setLogFilter(filter)}
                className={`px-2.5 py-1 text-[11px] font-semibold rounded transition-colors ${
                  logFilter === filter
                    ? 'bg-[#0070D2] text-white'
                    : 'bg-white text-slate-600 border border-slate-200 hover:bg-slate-50'
                }`}
              >
                {filter}
              </button>
            ))}
          </div>
        </div>

        <div className="bg-[#0B1528] rounded-lg p-4 font-mono text-xs text-slate-200 space-y-2 overflow-x-auto shadow-inner border border-slate-800 leading-relaxed">
          {filteredLogs.length === 0 ? (
            <div className="text-slate-500">
              No pipeline events recorded yet.
            </div>
          ) : (
            filteredLogs.map((log, idx) => (
              <div key={log.id ?? idx} className="flex items-start gap-3">
                <span className="text-slate-400 shrink-0">
                  {log.time ?? log.timestamp ?? '—'}
                </span>

                <span
                  className={`font-bold shrink-0 ${
                    String(log.level).toUpperCase() === 'WARN'
                      ? 'text-[#E08A00]'
                      : String(log.level).toUpperCase() === 'ERROR'
                        ? 'text-[#D93025]'
                        : 'text-[#0070D2]'
                  }`}
                >
                  {String(log.level ?? 'INFO').toUpperCase()}
                </span>

                <span className="text-slate-400 shrink-0">
                  /{log.stage ?? 'pipeline'}
                </span>

                <span className="text-slate-100 flex-1">
                  {log.message ?? 'Pipeline event'}
                </span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};