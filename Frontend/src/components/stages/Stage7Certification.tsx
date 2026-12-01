import React, { useCallback, useEffect, useState } from 'react';
import {
  Lock,
  Unlock,
  RefreshCw,
  Rocket,
  Check,
  X,
  Eye,
  Clock,
  ListChecks,
  FileWarning,
  PenLine,
  AlertTriangle,
} from 'lucide-react';
import {
  getCertification,
  releaseCertification,
  getSignoffs,
  signOffGate,
  recomputeCertification,
  newIdempotencyKey,
  CertificationApiError,
  type BackendCertification,
  type BackendCertificationGate,
  type BackendSignoff,
} from '../../api/migrationApi';
import { runOracleApi } from '../runOracle/api';
import type { Signoff } from '../runOracle/types';

interface Stage7CertificationProps {
  projectId: string | null | undefined;
  applicationId: string | null | undefined;
  runId: string | null | undefined;
  onCompleteStage: () => void;
}

const STATUS_STYLE: Record<string, string> = {
  PASS: 'bg-emerald-50 text-[#1E9E4A] border-emerald-200',
  FAIL: 'bg-red-50 text-[#D93025] border-red-200',
  PENDING: 'bg-amber-50 text-amber-700 border-amber-200',
};

const SCORE_STYLE: Record<string, string> = {
  PASS: 'text-[#1E9E4A]',
  FAIL: 'text-[#D93025]',
  PENDING: 'text-amber-700',
};

/* What happens after the release approval (technical implementation guide, cutover procedure). */
const CUTOVER_STEPS: string[] = [
  'Freeze the approved source, target, oracle and security setup. Any change after this point needs a new certification.',
  'Confirm source retention, backups, gateway and capacity for the production workspace.',
  'Deploy the certified target to the approved production workspace, using only the certified version.',
  'Refresh the model, then test the real user roles and the critical journeys in production.',
  'Switch users over only after the named business release decision.',
  'Keep the previous target and the Spotfire application for the agreed recovery window.',
];

/*
 * Person names are never shown as gate owners, because the real approver is not
 * known in advance. The page shows the responsible ROLE instead. Any owner value
 * that is not a recognised role keyword falls back to a neutral label.
 * Edit this list to match your organisation's roles.
 */
const ROLE_LABELS: Array<{ match: RegExp; label: string }> = [
  { match: /semantic|bi\b|business intelligence/i, label: 'BI semantics reviewer' },
  { match: /release|manager/i, label: 'Release manager' },
  { match: /product\s*owner|business/i, label: 'Business owner' },
  { match: /security|role/i, label: 'Security reviewer' },
  { match: /technical|platform|architect/i, label: 'Technical release owner' },
  { match: /assurance|test|qa/i, label: 'Assurance engineer' },
  { match: /target|generation|engineer/i, label: 'Target engineer' },
];

const DEFAULT_ROLE_LABEL = 'Assigned reviewer';

function responsibleRole(owner: string | null | undefined): string {
  const text = (owner ?? '').trim();
  if (!text) return DEFAULT_ROLE_LABEL;
  const hit = ROLE_LABELS.find((r) => r.match.test(text));
  return hit ? hit.label : DEFAULT_ROLE_LABEL;
}

function formatDuration(seconds: number | null | undefined): string | null {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) {
    return null;
  }
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

const MIN_RATIONALE_LENGTH = 10;
const MIN_SIGNER_NAME_LENGTH = 2;
const MIN_SIGN_COMMENT_LENGTH = 5;

/*
 * Effective sign-off state of one gate.
 *
 * - A sign-off the backend already reports on the gate itself counts as signed.
 * - A sign-off recorded from this page is valid only while the gate is still PASS
 *   and its score has not changed since it was signed. Otherwise it is outdated
 *   and the gate must be signed again.
 */
interface SignState {
  signed: boolean;
  outdated: boolean;
  by: string | null;
  at: string | null;
  comment: string | null;
}

function signStateFor(
  gate: BackendCertificationGate,
  record: BackendSignoff | undefined,
): SignState {
  if (record) {
    const scoreChanged =
      typeof record.scorePct === 'number' &&
      Math.abs(record.scorePct - gate.scorePct) > 0.0001;
    const outdated = gate.status !== 'PASS' || scoreChanged;

    return {
      signed: !outdated,
      outdated,
      by: record.signedBy,
      at: record.signedAt,
      comment: record.comment,
    };
  }

  if (gate.signedOffBy) {
    return {
      signed: true,
      outdated: false,
      by: null /* names from the legacy field are intentionally not shown */,
      at: gate.signedOffAt ?? null,
      comment: null,
    };
  }

  return { signed: false, outdated: false, by: null, at: null, comment: null };
}

export const Stage7Certification: React.FC<Stage7CertificationProps> = ({
  projectId,
  applicationId,
  runId,
  onCompleteStage,
}) => {
  const [data, setData] = useState<BackendCertification | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [releasing, setReleasing] = useState(false);
  const [releaseError, setReleaseError] = useState<string | null>(null);
  const [selectedGate, setSelectedGate] =
    useState<BackendCertificationGate | null>(null);
  /* The documented exceptions (accepted deviations) from the Stage 5 run oracle. Display only. */
  const [signoff, setSignoff] = useState<Signoff | null>(null);

  /* Gate sign-offs recorded from this page, keyed by gate id */
  const [signoffs, setSignoffs] = useState<Record<string, BackendSignoff>>({});
  const [signoffError, setSignoffError] = useState<string | null>(null);

  /* Refresh gates */
  const [refreshing, setRefreshing] = useState(false);
  const [lastRefreshed, setLastRefreshed] = useState<string | null>(null);
  const [refreshNote, setRefreshNote] = useState<string | null>(null);

  /* Release confirmation dialog */
  const [showConfirm, setShowConfirm] = useState(false);
  const [rationale, setRationale] = useState('');
  const [idempotencyKey, setIdempotencyKey] = useState('');

  /* Gate sign-off dialog */
  const [signTarget, setSignTarget] =
    useState<BackendCertificationGate | null>(null);
  const [signName, setSignName] = useState('');
  const [signComment, setSignComment] = useState('');
  const [signKey, setSignKey] = useState('');
  const [signing, setSigning] = useState(false);
  const [signDialogError, setSignDialogError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!projectId || !applicationId || !runId) {
      setLoading(false);
      return;
    }

    setLoading(true);
    setLoadError(null);

    try {
      setData(await getCertification(projectId, applicationId, runId));
    } catch (err) {
      setData(null);
      setLoadError(
        err instanceof Error ? err.message : 'Certification could not be loaded.',
      );
    } finally {
      setLoading(false);
    }

    try {
      const list = await getSignoffs(projectId, applicationId, runId);
      const byGate: Record<string, BackendSignoff> = {};
      list.forEach((s) => {
        byGate[s.gateId] = s;
      });
      setSignoffs(byGate);
      setSignoffError(null);
    } catch (err) {
      setSignoffs({});
      setSignoffError(
        err instanceof Error
          ? err.message
          : 'Sign-offs could not be loaded.',
      );
    }

    try {
      setSignoff(await runOracleApi.signoff({ projectId, applicationId, runId }));
    } catch {
      setSignoff(null); /* the exceptions panel is optional: hide it when the run oracle is not available */
    }
  }, [projectId, applicationId, runId]);

  useEffect(() => {
    void load();
  }, [load]);

  /*
   * Refresh gates: first ask the backend to recompute the gates from the latest
   * Stage 5 and Stage 6 results, then reload them. If the backend cannot
   * recompute yet, the saved gates are reloaded and the user is told so.
   */
  const handleRefresh = async () => {
    if (!projectId || !applicationId || !runId || refreshing) return;

    setRefreshing(true);
    setRefreshNote(null);
    setReleaseError(null);

    try {
      const outcome = await recomputeCertification(
        projectId,
        applicationId,
        runId,
      );

      if (outcome === 'NOT_AVAILABLE') {
        setRefreshNote(
          'Gates were reloaded from the saved result. The backend does not recompute gates on refresh yet.',
        );
      }
    } catch (err) {
      setRefreshNote(
        `Gates could not be recomputed (${
          err instanceof Error ? err.message : 'unknown error'
        }). Showing the saved result.`,
      );
    }

    await load();
    setLastRefreshed(new Date().toLocaleTimeString());
    setRefreshing(false);
  };

  /* ---------------------------- Gate sign-off ---------------------------- */

  const openSign = (gate: BackendCertificationGate) => {
    setSignDialogError(null);
    setSignName('');
    setSignComment('');
    setSignKey(newIdempotencyKey()); /* one key per dialog opening */
    setSignTarget(gate);
  };

  const signValid =
    signName.trim().length >= MIN_SIGNER_NAME_LENGTH &&
    signComment.trim().length >= MIN_SIGN_COMMENT_LENGTH;

  const confirmSign = async () => {
    if (!projectId || !applicationId || !runId || !signTarget || signing) return;
    if (!signValid) return;

    setSigning(true);
    setSignDialogError(null);

    try {
      await signOffGate(
        projectId,
        applicationId,
        runId,
        signTarget.id,
        {
          signedBy: signName.trim(),
          comment: signComment.trim(),
          gateStatus: signTarget.status,
          scorePct: signTarget.scorePct,
        },
        signKey,
      );
      setSignTarget(null);
      await load();
    } catch (err) {
      const status = err instanceof CertificationApiError ? err.status : null;
      const message =
        err instanceof Error ? err.message : 'Sign-off failed.';

      if (status === 409) {
        /* already signed by someone else, or the state changed: show the truth */
        setSignTarget(null);
        setReleaseError(
          `This gate was already signed or its state changed. The page was reloaded. ${message}`,
        );
        await load();
      } else {
        setSignDialogError(message);
      }
    } finally {
      setSigning(false);
    }
  };

  /* ------------------------------- Release ------------------------------- */

  const openConfirm = () => {
    setReleaseError(null);
    setRationale('');
    setIdempotencyKey(newIdempotencyKey()); /* one key per dialog opening */
    setShowConfirm(true);
  };

  const confirmRelease = async () => {
    if (!projectId || !applicationId || !runId || releasing) return;
    if (rationale.trim().length < MIN_RATIONALE_LENGTH) return;

    setReleasing(true);
    setReleaseError(null);

    try {
      await releaseCertification(projectId, applicationId, runId, {
        rationale: rationale.trim(),
        idempotencyKey,
      });
      setShowConfirm(false);
      await load();
      onCompleteStage();
    } catch (err) {
      setShowConfirm(false);

      const message =
        err instanceof Error ? err.message : 'Release approval failed.';
      const status = err instanceof CertificationApiError ? err.status : null;

      setReleaseError(
        status === 409 || status === 412
          ? `The gates or release state changed since this page was opened. The page was reloaded, so please review the gates and try again. ${message}`
          : message,
      );

      await load(); // the gates may have changed since the page was opened
    } finally {
      setReleasing(false);
    }
  };

  if (!projectId || !applicationId || !runId) {
    return (
      <div className="bg-white rounded-lg border border-[#E3E8EF] p-8 text-center text-xs text-slate-500">
        No migration run is active.
      </div>
    );
  }

  if (loading && !data) {
    return (
      <div className="bg-white rounded-lg border border-[#E3E8EF] p-8 text-center text-xs text-slate-500">
        Loading certification gates...
      </div>
    );
  }

  if (loadError || !data) {
    return (
      <div className="bg-red-50/70 border border-red-200 rounded-lg p-6 text-xs space-y-3">
        <div className="font-bold text-red-950">
          Certification could not be loaded
        </div>
        <div className="text-slate-700 break-words">{loadError}</div>
        <button
          onClick={() => void load()}
          className="px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded"
        >
          Try again
        </button>
      </div>
    );
  }

  const { gates, summary, release } = data;
  const isReleased = release !== null;
  const blocking = gates.filter((g) => g.isMandatory && g.status !== 'PASS');
  const exceptions = signoff?.exceptions ?? [];
  const rationaleValid = rationale.trim().length >= MIN_RATIONALE_LENGTH;

  const signStates: Record<string, SignState> = {};
  gates.forEach((g) => {
    signStates[g.id] = signStateFor(g, signoffs[g.id]);
  });

  /* Mandatory gates that passed their checks but still need a valid sign-off */
  const awaitingSignoff = gates.filter(
    (g) => g.isMandatory && g.status === 'PASS' && !signStates[g.id].signed,
  );
  const outdatedSignoffs = gates.filter((g) => signStates[g.id].outdated);
  const signedCount = gates.filter((g) => signStates[g.id].signed).length;

  const readyToRelease = summary.canRelease && awaitingSignoff.length === 0;
  const canClick = readyToRelease && !isReleased && !releasing;

  let headerLabel = 'RELEASE BLOCKED';
  if (isReleased) headerLabel = 'RELEASE APPROVED';
  else if (readyToRelease) headerLabel = 'RELEASE READY';
  else if (summary.canRelease) headerLabel = 'AWAITING SIGN-OFF';

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">
              Multi-Gate Release Certification
            </h1>
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-0.5 text-xs font-bold rounded border ${
                readyToRelease
                  ? 'bg-emerald-50 text-[#1E9E4A] border-emerald-200'
                  : summary.canRelease
                    ? 'bg-amber-50 text-amber-700 border-amber-200'
                    : 'bg-red-50 text-[#D93025] border-red-200'
              }`}
            >
              {readyToRelease ? (
                <Unlock className="w-3 h-3" />
              ) : summary.canRelease ? (
                <PenLine className="w-3 h-3" />
              ) : (
                <Lock className="w-3 h-3" />
              )}
              <span>{headerLabel}</span>
            </span>
          </div>
          <p className="text-xs text-slate-500 mt-0.5">
            Application:{' '}
            <span className="font-semibold text-slate-700">{applicationId}</span>{' '}
            • Run: <span className="font-mono text-slate-700">{runId}</span>
          </p>
          {lastRefreshed && (
            <p className="text-[11px] text-slate-400 mt-0.5">
              Gates last refreshed at {lastRefreshed}
            </p>
          )}
          {refreshNote && (
            <p className="text-[11px] text-amber-700 mt-0.5 max-w-xl">
              {refreshNote}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={() => void handleRefresh()}
            disabled={loading || refreshing}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors disabled:opacity-60"
          >
            <RefreshCw className={`w-3.5 h-3.5 text-slate-500 ${loading || refreshing ? 'animate-spin' : ''}`} />
            <span>{refreshing ? 'Refreshing...' : 'Refresh gates'}</span>
          </button>

          <button
            disabled={!canClick}
            onClick={openConfirm}
            title={
              readyToRelease
                ? 'Records the business release approval. It does not deploy anything to Power BI.'
                : summary.canRelease
                  ? 'Every mandatory gate must be signed off before release approval.'
                  : 'Every mandatory gate must pass before release approval.'
            }
            className={`flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded shadow-xs transition-colors ${
              canClick
                ? 'bg-[#1E9E4A] hover:bg-[#167d3b] text-white cursor-pointer'
                : 'bg-slate-200 text-slate-400 cursor-not-allowed'
            }`}
          >
            <Rocket className="w-3.5 h-3.5" />
            <span>
              {releasing
                ? 'Checking gates...'
                : isReleased
                  ? 'Release approved'
                  : 'Record release approval'}
            </span>
          </button>
        </div>
      </div>

      {releaseError && (
        <div className="bg-red-50/70 border border-red-200 rounded-lg p-3 text-xs text-red-950 break-words">
          <strong>Not completed:</strong> {releaseError}
        </div>
      )}

      {signoffError && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 text-xs text-amber-900 break-words flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
          <span>
            Sign-offs could not be loaded, so gates may appear unsigned and
            signing is unavailable until this is fixed. {signoffError}
          </span>
        </div>
      )}

      {!summary.canRelease && (
        <div className="bg-red-50/70 border border-red-200 rounded-lg p-4 space-y-2 text-xs">
          <div className="flex items-center gap-2 text-red-950 font-bold">
            <Lock className="w-4 h-4 text-[#D93025]" />
            <span>
              {gates.length === 0
                ? 'Release Blocked: No certification gates exist for this run'
                : `Release Blocked: ${summary.mandatoryNotPassed} mandatory gate(s) have not passed`}
            </span>
          </div>

          <p className="text-slate-700 leading-relaxed pl-6">
            {gates.length === 0
              ? 'Run the Certify stage (Stage 4) to compute the gates from the comparison and journey results.'
              : 'Release is allowed only when every mandatory gate is PASS. Missing, blocked or inconclusive evidence stays PENDING and never counts as a pass.'}
          </p>

          {blocking.length > 0 && (
            <div className="space-y-1 pl-6 pt-1 text-[11px] text-[#D93025] font-medium">
              {blocking.map((g) => (
                <div
                  key={g.id}
                  className="bg-red-100/70 p-1.5 rounded border border-red-200"
                >
                  {g.name} ({g.status}): {g.failureReason || g.description}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {summary.canRelease && !isReleased && awaitingSignoff.length > 0 && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 space-y-2 text-xs">
          <div className="flex items-center gap-2 text-amber-900 font-bold">
            <PenLine className="w-4 h-4" />
            <span>
              Awaiting sign-off: {awaitingSignoff.length} mandatory gate(s)
            </span>
          </div>
          <p className="text-amber-900 leading-relaxed pl-6">
            All checks have passed. Each mandatory gate must now be signed off by
            its responsible role before the release approval can be recorded.
          </p>
          <div className="pl-6 text-[11px] text-amber-900 font-medium space-y-0.5">
            {awaitingSignoff.map((g) => (
              <div key={g.id}>
                {g.name} ({responsibleRole(g.owner)})
                {signStates[g.id].outdated ? ' - previous sign-off outdated' : ''}
              </div>
            ))}
          </div>
        </div>
      )}

      {outdatedSignoffs.length > 0 && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 text-xs text-amber-900 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
          <span>
            {outdatedSignoffs.length} earlier sign-off(s) are outdated because the
            gate result changed after signing. Those gates need a new sign-off.
          </span>
        </div>
      )}

      {release && (
        <div className="bg-emerald-50 border border-emerald-300 rounded-lg p-4 text-xs text-emerald-900 space-y-1">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Check className="w-4 h-4 text-emerald-700 stroke-[3]" />
              <strong>Release approval recorded</strong>
              <span>
                by {release.releasedBy} at {release.releasedAt}
              </span>
            </div>
            <span className="font-mono text-[11px] font-bold">
              Release ID: {release.releaseId}
            </span>
          </div>
          <div className="pl-6 font-mono text-[11px] break-all">
            Gate manifest SHA-256: {release.gateManifestSha256}
          </div>
          <div className="pl-6 text-[11px]">{release.note}</div>
          <div className="pl-6 text-[11px] font-semibold">
            {release.published
              ? 'The certified target has been published to Power BI.'
              : 'Nothing has been deployed to Power BI yet. This is the approval only. Follow the cutover steps below.'}
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="bg-emerald-50/40 p-4 rounded-lg border border-emerald-200 shadow-xs">
          <div className="text-[11px] font-semibold text-[#1E9E4A] uppercase tracking-wider">
            PASSED GATES
          </div>
          <div className="text-3xl font-bold text-[#1E9E4A] tabular-nums mt-1">
            {summary.passedGates} of {summary.totalGates}
          </div>
          <div className="text-[11px] text-slate-500 mt-1">
            Meets the gate threshold
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            FAILED / PENDING
          </div>
          <div className="text-3xl font-bold text-slate-900 tabular-nums mt-1">
            {summary.failedGates} / {summary.pendingGates}
          </div>
          <div className="text-[11px] text-slate-400 mt-1">
            Pending = evidence missing, blocked or inconclusive
          </div>
        </div>

        <div
          className={`${
            awaitingSignoff.length === 0
              ? 'bg-slate-50 border-slate-200'
              : 'bg-amber-50/60 border-amber-200'
          } p-4 rounded-lg border shadow-xs`}
        >
          <div
            className={`text-[11px] font-semibold ${
              awaitingSignoff.length === 0 ? 'text-slate-500' : 'text-amber-700'
            } uppercase tracking-wider`}
          >
            SIGNED OFF
          </div>
          <div
            className={`text-3xl font-bold ${
              awaitingSignoff.length === 0 ? 'text-slate-600' : 'text-amber-700'
            } tabular-nums mt-1`}
          >
            {signedCount} of {summary.totalGates}
          </div>
          <div className="text-[11px] text-slate-400 mt-1">
            Every mandatory gate must be signed
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            RELEASE GATE STATUS
          </div>
          <div
            className={`text-2xl font-bold ${
              readyToRelease
                ? 'text-[#1E9E4A]'
                : summary.canRelease
                  ? 'text-amber-700'
                  : 'text-[#D93025]'
            } mt-1 flex items-center gap-1.5`}
          >
            {readyToRelease ? (
              <Unlock className="w-5 h-5" />
            ) : summary.canRelease ? (
              <PenLine className="w-5 h-5" />
            ) : (
              <Lock className="w-5 h-5" />
            )}
            <span>
              {readyToRelease ? 'READY' : summary.canRelease ? 'SIGN-OFF' : 'LOCKED'}
            </span>
          </div>
          <div className="text-[11px] text-slate-400 mt-1">
            {readyToRelease
              ? 'Passed and signed off'
              : summary.canRelease
                ? 'Waiting for sign-offs'
                : 'Every mandatory gate must pass'}
          </div>
        </div>
      </div>

      <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50/80 border-b border-[#E3E8EF] text-slate-600 font-semibold select-none">
              <tr>
                <th className="py-3 px-4">CERTIFICATION GATE / DESCRIPTION</th>
                <th className="py-3 px-4 text-center">MANDATORY</th>
                <th className="py-3 px-4 text-right">SCORE</th>
                <th className="py-3 px-4 text-center">STATUS</th>
                <th className="py-3 px-4">RESPONSIBLE ROLE & SIGN-OFF</th>
                <th className="py-3 px-4 text-right">EVIDENCE</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E3E8EF]">
              {gates.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-6 px-4 text-center text-slate-500">
                    No gates have been computed for this run yet.
                  </td>
                </tr>
              )}
              {gates.map((g, i) => {
                const ss = signStates[g.id];
                const canSign =
                  g.status === 'PASS' &&
                  !ss.signed &&
                  !isReleased &&
                  !signoffError;

                return (
                  <tr key={g.id} className="hover:bg-slate-50/60 transition-colors">
                    <td className="py-3 px-4 max-w-md">
                      <div className="font-bold text-slate-900 leading-snug">
                        {i + 1}. {g.name}
                      </div>
                      <div className="text-[11px] text-slate-500 mt-0.5 leading-snug">
                        {g.description}
                      </div>
                      {(g.stageName ||
                        formatDuration(g.durationSeconds) ||
                        g.checkedAt) && (
                        <div className="text-[10px] text-slate-400 mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5">
                          {g.stageName && <span>Stage: {g.stageName}</span>}
                          {formatDuration(g.durationSeconds) && (
                            <span className="inline-flex items-center gap-1">
                              <Clock className="w-3 h-3" />
                              {formatDuration(g.durationSeconds)}
                            </span>
                          )}
                          {g.checkedAt && <span>Checked: {g.checkedAt}</span>}
                        </div>
                      )}
                      {g.status !== 'PASS' && g.failureReason && (
                        <div
                          className={`text-[11px] font-semibold mt-1 ${
                            g.status === 'FAIL' ? 'text-[#D93025]' : 'text-amber-700'
                          }`}
                        >
                          {g.failureReason}
                        </div>
                      )}
                    </td>

                    <td className="py-3 px-4 text-center">
                      {g.isMandatory ? (
                        <span className="font-bold text-[10px] text-[#D93025] bg-red-50 border border-red-200 px-1.5 py-0.5 rounded">
                          MANDATORY
                        </span>
                      ) : (
                        <span className="text-[10px] text-slate-400">Optional</span>
                      )}
                    </td>

                    <td className="py-3 px-4 text-right">
                      <div
                        className={`font-bold font-mono text-xs ${
                          SCORE_STYLE[g.status] ?? 'text-slate-600'
                        }`}
                      >
                        {g.scorePct.toFixed(1)}%
                      </div>
                      <div className="text-[10px] text-slate-400 font-mono mt-0.5">
                        Threshold: {g.thresholdPct}%
                      </div>
                    </td>

                    <td className="py-3 px-4 text-center">
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-bold border ${
                          STATUS_STYLE[g.status] ?? STATUS_STYLE.PENDING
                        }`}
                      >
                        {g.status === 'PASS' ? (
                          <Check className="w-3 h-3 stroke-[3]" />
                        ) : g.status === 'FAIL' ? (
                          <X className="w-3 h-3 stroke-[3]" />
                        ) : (
                          <Clock className="w-3 h-3" />
                        )}
                        <span>{g.status}</span>
                      </span>
                    </td>

                    <td className="py-3 px-4">
                      <div className="font-semibold text-slate-800">
                        {responsibleRole(g.owner)}
                      </div>

                      {ss.signed ? (
                        <div className="text-[11px] mt-0.5 font-medium text-[#1E9E4A]">
                          <span className="inline-flex items-center gap-1">
                            <Check className="w-3 h-3 stroke-[3]" />
                            Signed off
                            {ss.by ? ` by ${ss.by}` : ''}
                          </span>
                          {ss.at && (
                            <div className="text-[10px] text-slate-400 font-normal">
                              {ss.at}
                            </div>
                          )}
                        </div>
                      ) : ss.outdated ? (
                        <div className="text-[11px] mt-0.5 font-medium text-amber-700">
                          Previous sign-off outdated
                        </div>
                      ) : (
                        <div className="text-[11px] mt-0.5 font-medium text-slate-400 italic">
                          Awaiting sign-off
                        </div>
                      )}

                      {canSign && (
                        <button
                          onClick={() => openSign(g)}
                          className="mt-1.5 inline-flex items-center gap-1 px-2 py-1 text-[11px] font-semibold text-[#0B6EBD] bg-white hover:bg-slate-50 border border-[#0B6EBD]/40 rounded"
                        >
                          <PenLine className="w-3 h-3" />
                          <span>Sign off</span>
                        </button>
                      )}
                    </td>

                    <td className="py-3 px-4 text-right">
                      <button
                        onClick={() => setSelectedGate(g)}
                        className="text-[#0B6EBD] hover:underline flex items-center gap-1 justify-end ml-auto font-medium"
                      >
                        <Eye className="w-3.5 h-3.5" />
                        <span>Evidence</span>
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {exceptions.length > 0 && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-4 space-y-3">
          <div className="flex items-center gap-2 text-xs font-bold text-slate-900">
            <FileWarning className="w-4 h-4 text-amber-700" />
            <span>Documented exceptions carried by this certification</span>
          </div>
          <p className="text-[11px] text-slate-500">
            These legacy defects were decided by the business owner in Stage 5. They are part of the certificate
            and are not hidden by a passing gate.
          </p>
          <div className="overflow-x-auto border border-[#E3E8EF] rounded">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-600 font-semibold border-b border-[#E3E8EF]">
                <tr>
                  <th className="py-2 px-3">KPI</th>
                  <th className="py-2 px-3">DECISION</th>
                  <th className="py-2 px-3">DECIDED BY</th>
                  <th className="py-2 px-3">REASON</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#E3E8EF]">
                {exceptions.map((e, i) => (
                  <tr key={`${e.kpi}-${i}`} className="align-top">
                    <td className="py-2 px-3 font-semibold text-slate-900">{e.kpi}</td>
                    <td className="py-2 px-3 text-slate-700">{e.decision}</td>
                    <td className="py-2 px-3 text-slate-700">
                      {e.decided_by || '—'}
                      {e.decided_at ? <div className="text-[10px] text-slate-400">{e.decided_at}</div> : null}
                    </td>
                    <td className="py-2 px-3 text-slate-600">{e.note || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {isReleased && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-4 space-y-3">
          <div className="flex items-center gap-2 text-xs font-bold text-slate-900">
            <ListChecks className="w-4 h-4 text-[#0B6EBD]" />
            <span>Next: cutover to production</span>
          </div>
          <p className="text-[11px] text-slate-500">
            A certificate on the sandbox model does not prove that production bindings and roles are correct. Work
            through these steps with the release owner.
          </p>
          <ol className="list-decimal pl-5 space-y-1.5 text-xs text-slate-700">
            {CUTOVER_STEPS.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        </div>
      )}

      {signTarget && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-lg w-full p-6">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <h3 className="text-sm font-bold text-slate-900">
                Sign off: {signTarget.name}
              </h3>
              <button
                onClick={() => !signing && setSignTarget(null)}
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="py-4 space-y-3 text-xs text-slate-600">
              <div className="p-3 bg-slate-50 rounded border border-slate-200 space-y-1">
                <div>
                  Responsible role:{' '}
                  <span className="font-semibold text-slate-800">
                    {responsibleRole(signTarget.owner)}
                  </span>
                </div>
                <div>
                  Result being signed:{' '}
                  <span className="font-semibold text-slate-800">
                    {signTarget.status} ({signTarget.scorePct.toFixed(1)}% vs{' '}
                    {signTarget.thresholdPct}%)
                  </span>
                </div>
              </div>

              <p className="leading-relaxed">
                By signing, you confirm you have reviewed the evidence for this
                gate. If the gate result changes later, this sign-off becomes
                outdated and the gate must be signed again.
              </p>

              <label className="block">
                <span className="font-semibold text-slate-800">
                  Your name (required)
                </span>
                <input
                  value={signName}
                  onChange={(e) => setSignName(e.target.value)}
                  disabled={signing}
                  maxLength={100}
                  className="mt-1 w-full border border-slate-300 rounded p-2 text-xs text-slate-800 focus:outline-none focus:ring-1 focus:ring-[#0B6EBD]"
                  placeholder="Name of the person signing"
                />
              </label>

              <label className="block">
                <span className="font-semibold text-slate-800">
                  Comment (required, at least {MIN_SIGN_COMMENT_LENGTH} characters)
                </span>
                <textarea
                  value={signComment}
                  onChange={(e) => setSignComment(e.target.value)}
                  rows={3}
                  disabled={signing}
                  maxLength={500}
                  className="mt-1 w-full border border-slate-300 rounded p-2 text-xs text-slate-800 focus:outline-none focus:ring-1 focus:ring-[#0B6EBD]"
                  placeholder="e.g. Evidence reviewed; totals and slices match the approved values."
                />
              </label>

              {signDialogError && (
                <div className="bg-red-50/70 border border-red-200 rounded p-2 text-red-950 break-words">
                  {signDialogError}
                </div>
              )}
            </div>

            <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
              <button
                onClick={() => setSignTarget(null)}
                disabled={signing}
                className="px-4 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded disabled:opacity-60"
              >
                Cancel
              </button>
              <button
                onClick={() => void confirmSign()}
                disabled={signing || !signValid}
                className={`px-4 py-1.5 text-xs font-semibold rounded shadow-xs ${
                  signing || !signValid
                    ? 'bg-slate-200 text-slate-400 cursor-not-allowed'
                    : 'bg-[#0B6EBD] hover:bg-[#095a9c] text-white'
                }`}
              >
                {signing ? 'Recording...' : 'Confirm sign-off'}
              </button>
            </div>
          </div>
        </div>
      )}

      {showConfirm && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-lg w-full p-6">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <h3 className="text-sm font-bold text-slate-900">
                Confirm release approval
              </h3>
              <button
                onClick={() => !releasing && setShowConfirm(false)}
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="py-4 space-y-3 text-xs text-slate-600">
              <div className="p-3 bg-slate-50 rounded border border-slate-200 space-y-1">
                <div>
                  Run: <span className="font-mono text-slate-800">{runId}</span>
                </div>
                <div>
                  Gates passed:{' '}
                  <span className="font-semibold text-slate-800">
                    {summary.passedGates} of {summary.totalGates}
                  </span>{' '}
                  (mandatory not passed: {summary.mandatoryNotPassed})
                </div>
                <div>
                  Gates signed off:{' '}
                  <span className="font-semibold text-slate-800">
                    {signedCount} of {summary.totalGates}
                  </span>
                </div>
                <div>
                  Documented exceptions carried:{' '}
                  <span className="font-semibold text-slate-800">
                    {exceptions.length}
                  </span>
                </div>
              </div>

              <p className="leading-relaxed">
                This records the business release approval for the certified
                version only. It does <strong>not</strong> deploy anything to
                Power BI. Any later change to the source, target, oracle or
                tests needs a new certification.
              </p>

              <label className="block">
                <span className="font-semibold text-slate-800">
                  Reason for approval (required, at least {MIN_RATIONALE_LENGTH} characters)
                </span>
                <textarea
                  value={rationale}
                  onChange={(e) => setRationale(e.target.value)}
                  rows={3}
                  disabled={releasing}
                  className="mt-1 w-full border border-slate-300 rounded p-2 text-xs text-slate-800 focus:outline-none focus:ring-1 focus:ring-[#0B6EBD]"
                  placeholder="e.g. All mandatory gates passed and signed; exceptions reviewed and accepted by the business owner."
                />
              </label>
            </div>

            <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
              <button
                onClick={() => setShowConfirm(false)}
                disabled={releasing}
                className="px-4 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded disabled:opacity-60"
              >
                Cancel
              </button>
              <button
                onClick={() => void confirmRelease()}
                disabled={releasing || !rationaleValid}
                className={`px-4 py-1.5 text-xs font-semibold rounded shadow-xs ${
                  releasing || !rationaleValid
                    ? 'bg-slate-200 text-slate-400 cursor-not-allowed'
                    : 'bg-[#1E9E4A] hover:bg-[#167d3b] text-white'
                }`}
              >
                {releasing ? 'Checking gates...' : 'Confirm approval'}
              </button>
            </div>
          </div>
        </div>
      )}

      {selectedGate && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-lg w-full p-6">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <h3 className="text-sm font-bold text-slate-900">
                Evidence: {selectedGate.name}
              </h3>
              <button
                onClick={() => setSelectedGate(null)}
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="py-4 space-y-3 text-xs text-slate-600">
              <p>{selectedGate.description}</p>
              <div className="p-3 bg-slate-50 rounded border border-slate-200 font-mono text-[11px] space-y-1 break-all">
                <div>Gate code: {selectedGate.code}</div>
                <div>
                  Status: {selectedGate.status} ({selectedGate.scorePct.toFixed(1)}% vs{' '}
                  {selectedGate.thresholdPct}%)
                </div>
                {selectedGate.stageName && (
                  <div>Stage: {selectedGate.stageName}</div>
                )}
                {formatDuration(selectedGate.durationSeconds) && (
                  <div>Duration: {formatDuration(selectedGate.durationSeconds)}</div>
                )}
                {selectedGate.checkedAt && (
                  <div>Checked at: {selectedGate.checkedAt}</div>
                )}
                <div>Evidence reference: {selectedGate.evidenceRef}</div>
                <div>Responsible role: {responsibleRole(selectedGate.owner)}</div>
                <div>
                  Sign-off:{' '}
                  {signStates[selectedGate.id]?.signed
                    ? `signed${
                        signStates[selectedGate.id].by
                          ? ` by ${signStates[selectedGate.id].by}`
                          : ''
                      }${
                        signStates[selectedGate.id].at
                          ? ` (${signStates[selectedGate.id].at})`
                          : ''
                      }`
                    : signStates[selectedGate.id]?.outdated
                      ? 'outdated, needs new sign-off'
                      : 'awaiting sign-off'}
                </div>
                {signStates[selectedGate.id]?.comment && (
                  <div>Comment: {signStates[selectedGate.id].comment}</div>
                )}
                {selectedGate.failureReason && (
                  <div>Reason: {selectedGate.failureReason}</div>
                )}
              </div>
            </div>

            <div className="flex justify-end pt-3 border-t border-slate-100">
              <button
                onClick={() => setSelectedGate(null)}
                className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded shadow-xs"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};