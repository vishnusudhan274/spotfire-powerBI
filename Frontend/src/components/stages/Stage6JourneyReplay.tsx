import React, { useEffect, useState } from 'react';
import { ArrowLeft, Check, Clock, User, X, AlertTriangle, HelpCircle, Ban } from 'lucide-react';
import { JourneyDefinitionForm } from './JourneyDefinitionForm';
import { SpotfireScriptPanel } from './SpotfireScriptPanel';
import { EvidenceBadge, parseMetricLines, stepNarrative } from '../runOracle';
import type { DefectState, Evidence } from '../runOracle';

interface Stage6JourneyReplayProps {
  projectId: string | null | undefined;
  applicationId: string | null | undefined;
  runId: string | null | undefined;
  onCompleteStage: () => void;
  onNextStage: () => void;
  onNavigateStage?: (stage: number) => void;
}

type Status = 'PASS' | 'FAIL' | 'BLOCKED' | 'INCONCLUSIVE';

interface JourneyStep {
  stepNumber: number;
  actionType: string;
  description: string;
  expectedState: string;
  actualState: string;
  status: Status;
  durationMs: number;
  traceSnapshotId: string;
}

interface UserJourney {
  id: string;
  runId: string;
  name: string;
  persona: string;
  description: string;
  totalSteps: number;
  passedSteps: number;
  status: Status;
  executionTimeSec: number;
  steps: JourneyStep[];
}

const API_BASE = '/api';

interface DefinitionStatus {
  planBuilt: boolean;
  defined: boolean;
  resultsReceived: boolean;
  ready: boolean;
  steps: number;
}

/* Only the word and its icon are coloured: green PASS, red FAIL, amber INCONCLUSIVE. */
const STATUS_STYLE: Record<Status, { box: string; text: string; icon: React.ReactNode }> = {
  PASS: {
    box: 'text-emerald-700 bg-white border-slate-200',
    text: 'PASS',
    icon: <Check className="w-3 h-3 stroke-[3]" />,
  },
  FAIL: {
    box: 'text-red-700 bg-white border-slate-200',
    text: 'FAIL',
    icon: <X className="w-3 h-3 stroke-[3]" />,
  },
  BLOCKED: {
    box: 'text-slate-500 bg-white border-slate-200',
    text: 'NOT RUN',
    icon: <Ban className="w-3 h-3" />,
  },
  INCONCLUSIVE: {
    box: 'text-amber-700 bg-white border-slate-200',
    text: 'INCONCLUSIVE',
    icon: <HelpCircle className="w-3 h-3" />,
  },
};

const StatusBadge: React.FC<{ status: Status }> = ({ status }) => {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.INCONCLUSIVE;
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 text-xs font-bold border rounded ${s.box}`}>
      {s.icon}
      {s.text}
    </span>
  );
};

interface MetricRow {
  name: string;
  spotfire: string;
  oracle: string;
  powerbi: string;
  status: Status;
  absDiff: string;
  relDiff: string;
  reason: string;
  evidence: Evidence | null;
  diffText: string;
  defectState: DefectState | null;
}

const fmt = (v: string) => {
  if (v === '' || v == null) return '—';
  const n = Number(v);
  return Number.isFinite(n) ? n.toLocaleString(undefined, { maximumFractionDigits: 4 }) : v;
};

/** One row per metric, read from the "@@M|..." lines the backend adds to the step text. */
function metricRows(step: JourneyStep): MetricRow[] {
  return parseMetricLines(step.actualState).map((m) => {
    const st = (m.status || 'INCONCLUSIVE').toUpperCase() as Status;
    return {
      name: m.metric || step.description,
      spotfire: m.spotfire,
      oracle: m.reference,
      powerbi: m.powerbi,
      status: STATUS_STYLE[st] ? st : 'INCONCLUSIVE',
      absDiff: m.absDiff,
      relDiff: m.relPct,
      reason: m.reason,
      evidence: m.evidence,
      diffText: m.diffText,
      defectState: m.defectState,
    };
  });
}

/** The reference column is shown only when at least one step in this journey has a reference value. */
const journeyHasReference = (j: UserJourney): boolean =>
  j.steps.some((st) => metricRows(st).some((r) => r.oracle !== ''));

/** The result in words and numbers, no colours: "Differs by 2 (1.3%)". */
function resultText(r: MetricRow): string {
  if (r.defectState === 'UNDECIDED' || r.defectState === 'DEFERRED') return 'Pending decision';
  if (r.status === 'PASS') return 'Matches';
  if (r.status === 'FAIL' && r.diffText) return r.diffText;
  if (r.status === 'FAIL') {
    const abs = Number(r.absDiff);
    const rel = Number(r.relDiff);
    if (Number.isFinite(abs) && abs !== 0) {
      const pct = Number.isFinite(rel)
        ? ` (${Math.abs(rel).toLocaleString(undefined, { maximumFractionDigits: 2 })}%)`
        : '';
      return `Differs by ${Math.abs(abs).toLocaleString(undefined, { maximumFractionDigits: 4 })}${pct}`;
    }
    return 'Does not match';
  }
  if (r.status === 'BLOCKED') return 'Not run (an earlier step failed)';
  return 'Not enough data to decide';
}

/** Where the Spotfire values came from ("Spotfire values: 3 computed from the source data ..."). */
const sourceNote = (j: UserJourney): string =>
  Array.from(
    new Set(
      j.steps
        .flatMap((s) => (s.expectedState || '').split('\n'))
        .filter((l) => l.startsWith('Spotfire values:'))
        .map((l) => l.trim()),
    ),
  ).join(' · ');

export const Stage6JourneyReplay: React.FC<Stage6JourneyReplayProps> = ({
  projectId,
  applicationId,
  runId,
  onNextStage,
  onNavigateStage,
}) => {
  const [journeys, setJourneys] = useState<UserJourney[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<DefinitionStatus | null>(null);
  const [showDefine, setShowDefine] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  // Spotfire script is optional: off = nothing to run or upload, the Spotfire value is computed from the source rows.
  const [useScript, setUseScript] = useState<boolean>(() => {
    try {
      return localStorage.getItem('assurebi.useSpotfireScript') === '1';
    } catch {
      return false;
    }
  });
  function toggleScript(on: boolean) {
    setUseScript(on);
    try {
      localStorage.setItem('assurebi.useSpotfireScript', on ? '1' : '0');
    } catch {
      /* storage blocked: the toggle still works for this visit */
    }
  }

  useEffect(() => {
    if (!projectId || !applicationId || !runId) {
      setIsLoading(false);
      return;
    }
    let cancelled = false;

    async function load() {
      try {
        const base = `${API_BASE}/v1/projects/${encodeURIComponent(projectId as string)}/apps/${encodeURIComponent(
          applicationId as string,
        )}/runs/${encodeURIComponent(runId as string)}`;
        const sr = await fetch(`${base}/journey-definitions/status`, { headers: { Accept: 'application/json' } });
        if (!sr.ok) throw new Error(`Journey status failed (${sr.status}): ${await sr.text()}`);
        const st = (await sr.json()) as DefinitionStatus;
        if (!cancelled) setStatus(st);
        if (!st.ready) {
          if (!cancelled) {
            setJourneys([]);
            setError(null);
          }
          return;                       // nothing is shown until journeys are defined and Power BI has run them
        }
        const response = await fetch(
          `${API_BASE}/v1/projects/${encodeURIComponent(projectId as string)}/apps/${encodeURIComponent(
            applicationId as string,
          )}/runs/${encodeURIComponent(runId as string)}/journeys`,
          { headers: { Accept: 'application/json' } },
        );
        if (!response.ok) {
          throw new Error(`Journey API failed (${response.status}): ${await response.text()}`);
        }
        const data = (await response.json()) as UserJourney[];
        if (!cancelled) {
          setJourneys(data);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load journeys.');
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    }

    void load();
    // The replay runs in the background after the agent uploads its results, so keep
    // checking until journeys appear.
    const timer = window.setInterval(() => void load(), 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [projectId, applicationId, runId, reloadKey]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <button
            onClick={() => (onNavigateStage ? onNavigateStage(4) : onNextStage())}
            className="flex items-center gap-1 text-xs text-slate-500 hover:text-slate-900 mb-1"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Run Pipeline</span>
          </button>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">User Journey Replay</h1>
            {runId && (
              <span className="px-2 py-0.5 text-xs font-bold text-white bg-[#0B1B33] rounded">{runId}</span>
            )}
          </div>
          <p className="text-xs text-slate-500 mt-0.5">
            Each step is run as a semantic check (a DAX query under that step's filters) on the model open in Power BI
            Desktop, then compared with the Spotfire values and the journey oracle. It is not a recorded user click.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <label
            className="flex items-center gap-2 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white border border-slate-300 rounded shadow-xs cursor-pointer select-none"
            title="Off: Spotfire values are computed from the source data. On: generate a Spotfire script and upload its results."
          >
            <span>Spotfire script</span>
            <button
              type="button"
              role="switch"
              aria-checked={useScript}
              onClick={() => toggleScript(!useScript)}
              className={`relative inline-flex h-4 w-8 items-center rounded-full transition-colors ${
                useScript ? 'bg-[#0B6EBD]' : 'bg-slate-300'
              }`}
            >
              <span
                className={`inline-block h-3 w-3 transform rounded-full bg-white transition-transform ${
                  useScript ? 'translate-x-4' : 'translate-x-0.5'
                }`}
              />
            </button>
          </label>
          <button
            onClick={() => setShowDefine(true)}
            disabled={!projectId || !applicationId || !runId}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors disabled:opacity-50"
          >
            <span>Define Journeys</span>
          </button>

          <button
            onClick={() => (onNavigateStage ? onNavigateStage(5) : onNextStage())}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors"
          >
            <ArrowLeft className="w-3.5 h-3.5 text-slate-500" />
            <span>View Metric Parity Table</span>
          </button>
        </div>
      </div>

      {showDefine && projectId && applicationId && runId && (
        <JourneyDefinitionForm
          projectId={projectId}
          applicationId={applicationId}
          runId={runId}
          onClose={() => setShowDefine(false)}
          onSaved={() => setReloadKey((k) => k + 1)}
        />
      )}

      {useScript && runId && <SpotfireScriptPanel runId={runId} onCompared={() => setReloadKey((k) => k + 1)} />}

      {error && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4 text-xs text-red-800 flex gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {isLoading && <div className="text-xs text-slate-500">Loading journeys…</div>}

      {!isLoading && status && !status.planBuilt && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] p-6 text-xs text-slate-600 space-y-1">
          <div className="text-sm font-semibold text-slate-800">The Power BI model for this run is not built yet</div>
          <p>Run the pipeline up to Build (Stage 4). Then come back here to define the journeys.</p>
        </div>
      )}

      {!isLoading && status && status.planBuilt && !status.defined && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] p-6 text-xs text-slate-600 space-y-3">
          <div className="text-sm font-semibold text-slate-800">Define the journeys to start</div>
          <p>
            Nothing is run or compared until you define what the user does (filters and the calculations to read) and
            the value you expect for each. After you save, Power BI executes those steps and the comparison appears
            here.
          </p>
          <button
            onClick={() => setShowDefine(true)}
            className="px-3 py-1.5 text-xs font-semibold text-white bg-[#0B6EBD] hover:bg-[#095a9c] rounded"
          >
            Define journeys
          </button>
        </div>
      )}

      {!isLoading && status && status.defined && !status.ready && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] p-6 text-xs text-slate-600 space-y-2">
          <div className="text-sm font-semibold text-slate-800">
            {status.resultsReceived ? 'Comparing the results…' : 'Waiting for Power BI Desktop to run your journeys…'}
          </div>
          <p>
            {status.steps} journey step{status.steps === 1 ? '' : 's'} saved. Power BI runs them automatically while
            the AssureBI watcher is running on the machine with Power BI Desktop. This page refreshes every few
            seconds and shows the comparison as soon as it is ready.
          </p>
        </div>
      )}

      {!isLoading && !error && status?.ready && journeys.length === 0 && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] p-6 text-xs text-slate-600 space-y-2">
          <div className="text-sm font-semibold text-slate-800">No journeys have been replayed for this run</div>
          <p>This usually means one of the following:</p>
          <ul className="list-disc pl-5 space-y-1">
            <li>The Power BI Desktop agent has not uploaded its results yet (see Stage 4).</li>
            <li>The Spotfire file defines no filters or slicers that can be turned into journey steps.</li>
            <li>The replay is still running. This page refreshes every few seconds.</li>
          </ul>
        </div>
      )}

      {journeys.map((j) => (
        <div key={j.id} className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-6 space-y-5">
          <div>
            <div className="flex items-center gap-2.5">
              <h2 className="text-base font-bold text-slate-900">{j.name}</h2>
              <StatusBadge status={j.status} />
            </div>
            {j.description && <p className="text-xs text-slate-600 mt-1">{j.description}</p>}

            <div className="flex flex-wrap items-center gap-4 mt-3 text-xs text-slate-600">
              {j.persona && (
                <span className="flex items-center gap-1.5">
                  <User className="w-3.5 h-3.5 text-slate-500" />
                  <span>
                    Persona: <strong className="text-slate-800">{j.persona}</strong>
                  </span>
                </span>
              )}
              <span className="flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5 text-slate-500" />
                <span>
                  Replay time: <strong className="text-slate-800">{j.executionTimeSec.toFixed(1)}s</strong>
                </span>
              </span>
              <span className="px-2.5 py-0.5 text-[11px] font-bold text-blue-700 bg-blue-50 rounded-full">
                {j.passedSteps} of {j.totalSteps} steps passed
              </span>
            </div>
          </div>

          <div className="pt-3 border-t border-slate-100 space-y-3">
            {j.steps.length === 0 && (
              <div className="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded p-3 space-y-1">
                <div className="font-semibold text-slate-800">There are no journey steps to show</div>
                <div>
                  Journey steps are built from the measures translated into Power BI. This run has none, usually
                  because the workbook&apos;s calculations could not be translated (see the BLOCKED items in Stage 5).
                  Use Define Journeys to write the steps yourself.
                </div>
              </div>
            )}

            {j.steps.length > 0 && (
              <div className="overflow-x-auto border border-[#E3E8EF] rounded-lg">
                <table className="w-full text-xs text-left">
                  <thead className="bg-slate-50 text-slate-600 font-semibold border-b border-[#E3E8EF] whitespace-nowrap">
                    <tr>
                      <th className="py-2 px-3">STEP</th>
                      <th className="py-2 px-3">METRIC</th>
                      <th className="py-2 px-3 text-right">SPOTFIRE</th>
                      {journeyHasReference(j) && <th className="py-2 px-3 text-right">REFERENCE</th>}
                      <th className="py-2 px-3 text-right">POWER BI</th>
                      <th className="py-2 px-3">CHECKED AGAINST</th>
                      <th className="py-2 px-3">RESULT</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#E3E8EF]">
                    {j.steps.flatMap((st) => {
                      const rows = metricRows(st);
                      const list: MetricRow[] = rows.length
                        ? rows
                        : [
                            {
                              name: st.description,
                              spotfire: '',
                              oracle: '',
                              powerbi: '',
                              status: st.status,
                              absDiff: '',
                              relDiff: '',
                              reason: stepNarrative(st.actualState),
                              evidence: null,
                              diffText: '',
                              defectState: null,
                            },
                          ];
                      return list.map((r, i) => (
                        <tr key={`${st.stepNumber}-${i}`} className="align-top">
                          <td className="px-3 py-2 text-slate-700 max-w-[320px]">
                            {i === 0 && (
                              <>
                                <span className="inline-flex items-center justify-center w-5 h-5 mr-1 text-[11px] font-bold text-white bg-[#0B6EBD] rounded-full">{st.stepNumber}</span>{' '}
                                <span className="break-words">{st.description}</span>
                              </>
                            )}
                          </td>
                          <td className="px-3 py-2 font-semibold text-slate-900">{r.name}</td>
                          <td className="px-3 py-2 text-right font-mono tabular-nums text-slate-700">{fmt(r.spotfire)}</td>
                          {journeyHasReference(j) && (
                            <td className="px-3 py-2 text-right font-mono tabular-nums text-indigo-700 font-semibold">{fmt(r.oracle)}</td>
                          )}
                          <td className="px-3 py-2 text-right font-mono tabular-nums text-slate-900">{fmt(r.powerbi)}</td>
                          <td className="px-3 py-2"><EvidenceBadge evidence={r.evidence} /></td>
                          <td className="px-3 py-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <StatusBadge status={r.status} />
                              {(r.status !== 'PASS' || r.defectState) && (
                                <span className={r.status === 'FAIL' ? 'text-red-700' : 'text-amber-700'}>{resultText(r)}</span>
                              )}
                            </div>
                          </td>
                        </tr>
                      ));
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {sourceNote(j) && <div className="text-[11px] text-slate-500">{sourceNote(j)}</div>}
          </div>
        </div>
      ))}
    </div>
  );
};