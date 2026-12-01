import React, { useEffect, useMemo, useState } from 'react';
import { Check, X } from 'lucide-react';

interface FormMetric {
  spotfire?: string | null;
  metricId: string;
  measure: string;
  expression: string;
  expected: string;
  tolerancePct: string | number;
  approvalStatus: string;
  kpiId: string;
  businessMeaning: string;
  owner: string;
  unit: string;
}

interface FormStep {
  stepNumber: number;
  label: string;
  filters: { column: string; value: string }[];
  metrics: FormMetric[];
}

interface FormJourney {
  id: string;
  name: string;
  table: string;
  steps: FormStep[];
}

interface FormResponse {
  ready: boolean;
  reason?: string;
  snapshotId?: string | null;
  version?: number | null;
  journeys: FormJourney[];
  measureCount?: number;
  blocked?: { name?: string; kind?: string; reason?: string; expression?: string }[];
}

/** ok = reviewer agreed with the Spotfire value, typed = reviewer entered a value, saved = stored earlier. */
interface Answer {
  mode: 'ok' | 'typed' | 'saved' | 'editing';
  value: string;
  draft: string;
  error: string;
}

const API_BASE = '/api';
const HEADERS = { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' };

const keyOf = (journeyId: string, step: number, metricId: string) => `${journeyId}|${step}|${metricId}`;

const inputClass =
  'w-full px-2 py-1.5 text-xs border border-slate-300 rounded bg-white text-slate-800 focus:outline-none focus:border-[#0B6EBD]';

/** Accepts 1,250,000  $1.25M  12.5k  (3,200). Returns a plain number string, '' for blank, null if not a number. */
function cleanNumber(raw: string): string | null {
  let s = raw.trim();
  if (!s) return '';
  let neg = false;
  if (/^\(.*\)$/.test(s)) {
    neg = true;
    s = s.slice(1, -1);
  }
  s = s.replace(/[\s,$€£₹]/g, '');
  const m = s.match(/^(-?\d*\.?\d+)([kmb])?$/i);
  if (!m) return null;
  let n = parseFloat(m[1]);
  const mult = ({ k: 1e3, m: 1e6, b: 1e9 } as Record<string, number>)[(m[2] || '').toLowerCase()];
  if (mult) n *= mult;
  if (neg) n = -n;
  return String(Number(n.toPrecision(15)));
}

const show = (v: string | null | undefined) => {
  if (v == null || v === '') return 'No data';
  const n = Number(v);
  return Number.isFinite(n) ? n.toLocaleString(undefined, { maximumFractionDigits: 4 }) : v;
};

interface Props {
  projectId: string;
  applicationId: string;
  runId: string;
  onClose: () => void;
  onSaved: () => void;
}

/**
 * Journey Oracle as review and confirm:
 *   - the screen shows what Spotfire gives for each key check;
 *   - the business taps "Correct", or "Different" and types the right value;
 *   - allowed difference and reviewer are entered once for the whole sheet.
 * Key checks = the first and last step of each journey (switch to "All steps" for the rest).
 * Every saved value records whether it was confirmed against Spotfire or typed by the reviewer.
 */
export const JourneyOracleForm: React.FC<Props> = ({ projectId, applicationId, runId, onClose, onSaved }) => {
  const [form, setForm] = useState<FormResponse | null>(null);
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [variance, setVariance] = useState('');
  const [reviewer, setReviewer] = useState('');
  const [allSteps, setAllSteps] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const base = `${API_BASE}/v1/projects/${encodeURIComponent(projectId)}/apps/${encodeURIComponent(
    applicationId,
  )}/runs/${encodeURIComponent(runId)}/journey-oracle`;

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const r = await fetch(base, { headers: { Accept: 'application/json', ...HEADERS } });
        if (!r.ok) throw new Error(`Could not load the journey steps (HTTP ${r.status}).`);
        const data = (await r.json()) as FormResponse;
        if (cancelled) return;
        const initial: Record<string, Answer> = {};
        let tol = '';
        let own = '';
        for (const j of data.journeys) {
          for (const s of j.steps) {
            for (const m of s.metrics) {
              if (m.expected) {
                initial[keyOf(j.id, s.stepNumber, m.metricId)] = { mode: 'saved', value: String(m.expected), draft: '', error: '' };
              }
              if (!tol && m.tolerancePct !== '' && m.tolerancePct != null) tol = String(m.tolerancePct);
              if (!own && m.owner) own = m.owner;
            }
          }
        }
        setAnswers(initial);
        setVariance(tol);
        setReviewer(own);
        setForm(data);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the journey steps.');
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const rows = useMemo(() => {
    const out: { journey: FormJourney; step: FormStep; metric: FormMetric; key: string }[] = [];
    for (const j of form?.journeys ?? []) {
      const nums = j.steps.map((s) => s.stepNumber);
      const first = Math.min(...nums);
      const last = Math.max(...nums);
      for (const s of j.steps) {
        if (!allSteps && s.stepNumber !== first && s.stepNumber !== last) continue;
        for (const m of s.metrics) out.push({ journey: j, step: s, metric: m, key: keyOf(j.id, s.stepNumber, m.metricId) });
      }
    }
    return out;
  }, [form, allSteps]);

  const done = (a?: Answer) => !!a && a.mode !== 'editing';
  const reviewed = rows.filter((r) => done(answers[r.key])).length;
  const confirmable = rows.filter((r) => !answers[r.key] && r.metric.spotfire != null && r.metric.spotfire !== '');
  const anyAnswered = Object.values(answers).some((a) => done(a));

  const setAnswer = (key: string, a: Answer | null) =>
    setAnswers((p) => {
      const next = { ...p };
      if (a) next[key] = a;
      else delete next[key];
      return next;
    });

  function saveTyped(key: string) {
    const a = answers[key];
    const num = cleanNumber(a?.draft ?? '');
    if (num === null || num === '') {
      setAnswer(key, { ...a, error: 'Enter a number first' });
      return;
    }
    setAnswer(key, { mode: 'typed', value: num, draft: '', error: '' });
  }

  function confirmAll() {
    setAnswers((p) => {
      const next = { ...p };
      for (const r of confirmable) next[r.key] = { mode: 'ok', value: String(r.metric.spotfire), draft: '', error: '' };
      return next;
    });
  }

  async function apply() {
    if (!form) return;
    setError(null);
    const tol = variance.trim();
    if (tol && (!Number.isFinite(Number(tol)) || Number(tol) < 0)) {
      setError('Allowed difference must be a number of 0 or more.');
      return;
    }
    const entries: Record<string, unknown>[] = [];
    for (const j of form.journeys) {
      for (const s of j.steps) {
        for (const m of s.metrics) {
          const a = answers[keyOf(j.id, s.stepNumber, m.metricId)];
          if (!a || a.mode === 'editing') continue;
          const num = cleanNumber(a.value);
          if (!num) continue;
          entries.push({
            journey_id: j.id,
            step_number: s.stepNumber,
            metric_id: m.metricId,
            metric: m.measure,
            filter_state: s.filters.map((f) => `${f.column}=${f.value}`).join(', ') || 'All',
            expected_value: num,
            tolerance_pct: tol,
            unit: m.unit ?? '',
            kpi_id: m.kpiId ?? '',
            business_meaning:
              a.mode === 'ok'
                ? 'Confirmed by reviewer against the Spotfire value'
                : a.mode === 'typed'
                  ? 'Entered by reviewer'
                  : m.businessMeaning ?? '',
            owner: reviewer.trim(),
            approval_status: 'APPROVED',
          });
        }
      }
    }
    if (entries.length === 0) {
      setError('Review at least one check first.');
      return;
    }
    try {
      setSaving(true);
      const r = await fetch(base, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...HEADERS },
        body: JSON.stringify({ entries }),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Saving failed (HTTP ${r.status}).`);
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Saving failed.');
    } finally {
      setSaving(false);
    }
  }

  const multiStep = (form?.journeys ?? []).some((j) => j.steps.length > 2);
  const pct = rows.length ? Math.round((reviewed / rows.length) * 100) : 0;

  return (
    <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
      <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-2xl w-full max-h-[90vh] flex flex-col">
        <div className="flex items-start justify-between px-5 pt-5 pb-3 border-b border-slate-100">
          <div>
            <h3 className="text-sm font-bold text-slate-900">Review key checks</h3>
            <p className="text-[11px] text-slate-500 mt-0.5 max-w-md">
              Each card shows what Spotfire gives. Tap Correct if it is right, or Different and type the right value.
            </p>
          </div>
          <button type="button" onClick={onClose} className="text-slate-400 hover:text-slate-600 shrink-0 ml-3">
            <X className="w-4 h-4" />
          </button>
        </div>

        {form?.ready && form.journeys.length > 0 && (
          <div className="px-5 py-3 border-b border-slate-100 bg-slate-50/60 space-y-3">
            <div className="flex items-center gap-3">
              <div className="flex-1 h-1.5 bg-slate-200 rounded">
                <div className="h-1.5 bg-[#0B1B33] rounded" style={{ width: `${pct}%` }} />
              </div>
              <span className="text-[11px] font-semibold text-slate-700 whitespace-nowrap">
                {reviewed} of {rows.length} reviewed
              </span>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <div className="text-[10px] font-semibold text-slate-700 mb-0.5">Allowed difference (± %)</div>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={variance}
                  onChange={(e) => setVariance(e.target.value)}
                  placeholder="Blank = run default"
                  className={inputClass}
                />
              </label>
              <label className="block">
                <div className="text-[10px] font-semibold text-slate-700 mb-0.5">Reviewed by</div>
                <input
                  type="text"
                  value={reviewer}
                  onChange={(e) => setReviewer(e.target.value)}
                  placeholder="Name or team"
                  className={inputClass}
                />
              </label>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              {confirmable.length > 0 && (
                <button
                  type="button"
                  onClick={confirmAll}
                  className="px-2.5 py-1 text-[11px] font-semibold text-slate-700 bg-white border border-slate-300 rounded hover:bg-slate-50"
                >
                  Confirm all remaining ({confirmable.length})
                </button>
              )}
              {multiStep && (
                <label className="flex items-center gap-1.5 text-[11px] text-slate-700">
                  <input type="checkbox" checked={allSteps} onChange={(e) => setAllSteps(e.target.checked)} />
                  Show all steps, not just key checks
                </label>
              )}
            </div>
          </div>
        )}

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-3 text-xs text-slate-600">
          {loading && <div className="py-6 text-center text-slate-500">Loading journey steps…</div>}

          {!loading && form && !form.ready && (
            <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-6 text-center text-slate-500">
              <div className="font-semibold text-slate-700">Journey steps are not available yet</div>
              <div className="text-[11px] mt-1">{form.reason}</div>
            </div>
          )}

          {!loading && form?.ready && form.journeys.length === 0 && (
            <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-6 text-center text-slate-500">
              <div className="font-semibold text-slate-700">
                No journeys could be generated for this run, because it has no translated measures.
              </div>
            </div>
          )}

          {form?.ready &&
            form.journeys.map((j) => {
              const jr = rows.filter((r) => r.journey.id === j.id);
              if (!jr.length) return null;
              return (
                <div key={j.id} className="space-y-2">
                  <div className="text-[11px] font-bold text-slate-900 pt-1">{j.name}</div>
                  {jr.map((r) => {
                    const a = answers[r.key];
                    const finished = done(a);
                    const hasValue = r.metric.spotfire != null && r.metric.spotfire !== '';
                    const filterText = r.step.filters.length
                      ? r.step.filters.map((f) => `${f.column} = ${f.value}`).join(', ')
                      : r.step.label;
                    return (
                      <div
                        key={r.key}
                        className={`rounded-lg border border-slate-200 p-3 ${finished ? 'bg-slate-50' : 'bg-white'}`}
                      >
                        <div className="font-semibold text-slate-900 text-[13px]">{r.metric.measure}</div>
                        <div className="text-[11px] text-slate-500 mb-2">
                          Step {r.step.stepNumber}: {filterText}
                        </div>

                        <div className="bg-slate-50 rounded px-3 py-2 mb-2 border border-slate-100">
                          <div className="text-[10px] text-slate-500">Spotfire shows</div>
                          <div className="text-base font-semibold text-slate-900 tabular-nums">{show(r.metric.spotfire)}</div>
                        </div>

                        {!a && (
                          <div className="flex gap-2">
                            <button
                              type="button"
                              disabled={!hasValue}
                              onClick={() => setAnswer(r.key, { mode: 'ok', value: String(r.metric.spotfire), draft: '', error: '' })}
                              className="flex-1 flex items-center justify-center gap-1.5 py-2 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded disabled:opacity-40"
                            >
                              <Check className="w-3.5 h-3.5" /> Correct
                            </button>
                            <button
                              type="button"
                              onClick={() => setAnswer(r.key, { mode: 'editing', value: '', draft: '', error: '' })}
                              className="flex-1 py-2 text-xs font-semibold text-slate-700 bg-white border border-slate-300 hover:bg-slate-50 rounded"
                            >
                              Different
                            </button>
                          </div>
                        )}

                        {a?.mode === 'editing' && (
                          <div>
                            <div className="flex gap-2">
                              <input
                                type="text"
                                inputMode="decimal"
                                autoFocus
                                value={a.draft}
                                onChange={(e) => setAnswer(r.key, { ...a, draft: e.target.value, error: '' })}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') saveTyped(r.key);
                                }}
                                placeholder="Right value, e.g. 1,250"
                                className={inputClass}
                              />
                              <button
                                type="button"
                                onClick={() => saveTyped(r.key)}
                                className="px-3 text-xs font-semibold text-white bg-[#0B1B33] rounded"
                              >
                                Save
                              </button>
                              <button
                                type="button"
                                onClick={() => setAnswer(r.key, null)}
                                className="px-3 text-xs font-semibold text-slate-700 bg-white border border-slate-300 rounded"
                              >
                                Cancel
                              </button>
                            </div>
                            {a.error && <div className="text-[11px] text-slate-800 mt-1">{a.error}</div>}
                          </div>
                        )}

                        {a && a.mode !== 'editing' && (
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 text-[11px] text-slate-700">
                              <Check className="w-3.5 h-3.5" />
                              <span className="font-semibold">
                                {a.mode === 'ok' ? 'Confirmed' : a.mode === 'typed' ? `You entered ${show(a.value)}` : `Saved: ${show(a.value)}`}
                              </span>
                              <span className="border border-slate-300 rounded px-1.5 text-[10px] text-slate-500">
                                {a.mode === 'ok' ? 'Business confirmed' : a.mode === 'typed' ? 'Business entered' : 'Saved earlier'}
                              </span>
                            </div>
                            <button
                              type="button"
                              onClick={() => setAnswer(r.key, null)}
                              className="text-[11px] font-semibold text-slate-600 hover:text-slate-900 underline"
                            >
                              Change
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })}

          {error && <div className="rounded-md border border-slate-300 bg-slate-50 px-3 py-2 text-slate-800">{error}</div>}
        </div>

        <div className="flex items-center justify-between gap-3 px-5 py-3 border-t border-slate-100">
          <div className="text-[11px] text-slate-500">Saving applies your answers and compares the journeys again.</div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-1.5 text-xs font-semibold text-slate-700 bg-white border border-slate-300 rounded hover:bg-slate-50"
            >
              Close
            </button>
            <button
              type="button"
              disabled={!anyAnswered || saving}
              onClick={() => void apply()}
              className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded disabled:opacity-50"
            >
              {saving ? 'Saving…' : 'Save and compare'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};