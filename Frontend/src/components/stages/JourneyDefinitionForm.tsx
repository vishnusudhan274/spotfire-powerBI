import React, { useEffect, useRef, useState } from 'react';
import { Download, FileUp, Plus, RotateCcw, Trash2, X } from 'lucide-react';

type FilterOp = 'eq' | 'in' | 'between';
interface DefFilter {
  field: string;
  op?: FilterOp;          // missing = equals
  value?: string;         // equals
  values?: string[];      // in-list
  min?: string;           // range, both ends included
  max?: string;
}
interface DefStep {
  label: string;
  clear: boolean;
  filters: DefFilter[];
  metrics: string[];
  expected: Record<string, string>;
  tolerance_pct: string;
}
interface DefJourney {
  journey_id: string;
  name: string;
  role_case: string;
  persona: string;
  table: string;
  steps: DefStep[];
}
interface Catalog {
  [table: string]: {
    columns: Record<string, string[]>;                       // text columns and their values
    numeric?: Record<string, { min: string; max: string }>;  // numeric columns (offered as ranges)
    measures: string[];
  };
}

const API_BASE = '/api';
const HEADERS = { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' };
const ROLES = ['analyst', 'manager', 'approved_viewer'];

const inputClass =
  'w-full px-2 py-1.5 text-[11px] border border-slate-300 rounded bg-white text-slate-800 focus:outline-none focus:border-[#0B6EBD]';
const smallBtn =
  'flex items-center gap-1 px-2 py-1 text-[11px] font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded';

interface Props {
  projectId: string;
  applicationId: string;
  runId: string;
  onClose: () => void;
  onSaved?: () => void;
}

/**
 * Journey definitions: who (role) does what (ordered steps) in the report.
 * Filters are cumulative: a step keeps the earlier filters unless "clear filters first" is ticked.
 * Leaving every metric unticked reads all calculations of the table.
 * JSON import / export is optional and uses the guide's technology-neutral journey format.
 */
const withDefaults = (js: DefJourney[]): DefJourney[] =>
  js.map((j) => ({
    ...j,
    steps: j.steps.map((st) => ({ ...st, expected: st.expected ?? {}, tolerance_pct: st.tolerance_pct ?? '' })),
  }));

export const JourneyDefinitionForm: React.FC<Props> = ({ projectId, applicationId, runId, onClose, onSaved }) => {
  const [journeys, setJourneys] = useState<DefJourney[]>([]);
  const [catalog, setCatalog] = useState<Catalog>({});
  const [saved, setSaved] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [proposal, setProposal] = useState<{ kind: string; notes: string[] }>({ kind: 'saved', notes: [] });
  const fileRef = useRef<HTMLInputElement>(null);

  const base = `${API_BASE}/v1/projects/${encodeURIComponent(projectId)}/apps/${encodeURIComponent(
    applicationId,
  )}/runs/${encodeURIComponent(runId)}/journey-definitions`;

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await fetch(base, { headers: { Accept: 'application/json', ...HEADERS } });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Could not load (HTTP ${r.status}).`);
      setJourneys(withDefaults(body.journeys ?? []));
      setCatalog(body.catalog ?? {});
      setSaved(Boolean(body.saved));
      setProposal({ kind: String(body.proposal ?? 'saved'), notes: Array.isArray(body.proposalNotes) ? body.proposalNotes : [] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load the journeys.');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const tables = Object.keys(catalog);

  function patchJourney(i: number, patch: Partial<DefJourney>) {
    setJourneys((js) => js.map((j, k) => (k === i ? { ...j, ...patch } : j)));
  }
  function patchStep(i: number, s: number, patch: Partial<DefStep>) {
    setJourneys((js) =>
      js.map((j, k) => (k === i ? { ...j, steps: j.steps.map((st, n) => (n === s ? { ...st, ...patch } : st)) } : j)),
    );
  }

  function addJourney() {
    const table = tables[0] ?? '';
    setJourneys((js) => [
      ...js,
      {
        journey_id: '',
        name: `Journey ${js.length + 1}`,
        role_case: 'analyst',
        persona: '',
        table,
        steps: [{ label: '', clear: false, filters: [], metrics: [], expected: {}, tolerance_pct: '' }],
      },
    ]);
  }

  async function post(path: string, body: unknown) {
    const r = await fetch(`${base}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...HEADERS },
      body: JSON.stringify(body),
    });
    return r;
  }

  async function save() {
    setBusy(true);
    setError(null);
    setNote(null);
    setWarnings([]);
    try {
      const r = await post('', { journeys });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Saving failed (HTTP ${r.status}).`);
      setSaved(true);
      setNote(`${body.note} (${body.journeys} journeys, ${body.steps} steps)`);
      setWarnings(Array.isArray(body.warnings) ? body.warnings : []);
      onSaved?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Saving failed.');
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    setBusy(true);
    setError(null);
    try {
      await fetch(base, { method: 'DELETE', headers: HEADERS });
      await load();
      setNote('Back to the automatically proposed journeys.');
    } finally {
      setBusy(false);
    }
  }

  async function exportJson() {
    setError(null);
    const r = await post('/export', { journeys });
    if (!r.ok) {
      const body = await r.json().catch(() => ({}));
      setError(typeof body.detail === 'string' ? body.detail : `Export failed (HTTP ${r.status}).`);
      return;
    }
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement('a');
    a.href = url;
    a.download = `journeys_${applicationId}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function importJson(file: File) {
    setError(null);
    setNote(null);
    let doc: unknown;
    try {
      doc = JSON.parse(await file.text());
    } catch {
      setError('That file is not valid JSON.');
      return;
    }
    const r = await post('/import', doc);
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      setError(typeof body.detail === 'string' ? body.detail : `Import failed (HTTP ${r.status}).`);
      return;
    }
    setJourneys(withDefaults(body.journeys));
    setNote('Imported into the form. Check it, then press Save.');
  }

  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-start justify-center overflow-y-auto p-6">
      <div className="bg-white rounded-lg shadow-xl w-full max-w-5xl">
        <div className="flex items-start justify-between p-4 border-b border-slate-200">
          <div>
            <h2 className="text-base font-bold text-slate-900">Define user journeys</h2>
            <p className="text-[11px] text-slate-500 mt-0.5">
              Pick a role and add the steps that person performs. Filters stack from step to step. For each step,
              tick the calculations to read and type the value you expect. When you save, Power BI runs these same
              steps automatically, and the comparison appears on this page.
            </p>
          </div>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-900">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <button onClick={addJourney} className={smallBtn} disabled={tables.length === 0}>
              <Plus className="w-3 h-3" /> Add journey
            </button>
            <button onClick={() => fileRef.current?.click()} className={smallBtn}>
              <FileUp className="w-3 h-3" /> Import JSON (optional)
            </button>
            <input
              ref={fileRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void importJson(f);
                e.target.value = '';
              }}
            />
            <button onClick={() => void exportJson()} className={smallBtn} disabled={journeys.length === 0}>
              <Download className="w-3 h-3" /> Export JSON (optional)
            </button>
            {saved && (
              <button onClick={() => void reset()} className={smallBtn} disabled={busy}>
                <RotateCcw className="w-3 h-3" /> Use automatic proposals again
              </button>
            )}
            <span className="text-[11px] text-slate-500 ml-auto">
              {saved ? 'Showing your saved journeys.' : 'Showing automatic proposals. Nothing is saved yet.'}
            </span>
          </div>

          {!saved && proposal.kind === 'dxp' && (
            <div className="bg-sky-50 border border-sky-200 rounded p-3 text-[11px] text-sky-900 space-y-1">
              <div className="font-semibold">Proposed from the filters in your Spotfire file</div>
              <div>
                Each journey applies the Spotfire filters one after another. The test values below were chosen from
                the data, not by the business. Check them, enter the values you expect, then save.
              </div>
              <details>
                <summary className="cursor-pointer">How each value was chosen</summary>
                <ul className="list-disc pl-5 mt-1">
                  {proposal.notes.map((t: string, k: number) => (
                    <li key={k}>{t}</li>
                  ))}
                </ul>
              </details>
            </div>
          )}
          {!saved && proposal.kind === 'auto' && (
            <div className="bg-slate-50 border border-slate-200 rounded p-3 text-[11px] text-slate-700">
              No usable filters were found in the Spotfire file, so these journeys were proposed from the data (the most
              frequent value of each text column). {proposal.notes[proposal.notes.length - 1] ?? ''}
            </div>
          )}

          {loading && <div className="text-xs text-slate-500">Loading…</div>}

          {journeys.map((j, i) => {
            const cat = catalog[j.table];
            const cols = cat ? Object.keys(cat.columns) : [];
            return (
              <div key={i} className="border border-slate-300 rounded-lg">
                <div className="grid grid-cols-1 md:grid-cols-5 gap-2 p-3 bg-slate-50 rounded-t-lg">
                  <label className="text-[11px] text-slate-600 md:col-span-2">
                    Journey name
                    <input className={inputClass} value={j.name} onChange={(e) => patchJourney(i, { name: e.target.value })} />
                  </label>
                  <label className="text-[11px] text-slate-600">
                    Role
                    <input
                      list="journey-roles"
                      className={inputClass}
                      value={j.role_case}
                      onChange={(e) => patchJourney(i, { role_case: e.target.value })}
                    />
                  </label>
                  <label className="text-[11px] text-slate-600">
                    Persona (optional)
                    <input className={inputClass} value={j.persona} onChange={(e) => patchJourney(i, { persona: e.target.value })} />
                  </label>
                  <label className="text-[11px] text-slate-600">
                    Table
                    <select
                      className={inputClass}
                      value={j.table}
                      onChange={(e) =>
                        patchJourney(i, {
                          table: e.target.value,
                          steps: j.steps.map((s) => ({ ...s, filters: [], metrics: [], expected: {}, tolerance_pct: s.tolerance_pct })),
                        })
                      }
                    >
                      {tables.map((t) => (
                        <option key={t}>{t}</option>
                      ))}
                    </select>
                  </label>
                </div>

                <div className="p-3 space-y-2">
                  {j.steps.map((s, n) => (
                    <div key={n} className="border border-slate-200 rounded p-2 space-y-2">
                      <div className="flex items-center gap-2">
                        <span className="text-[11px] font-bold text-slate-700 w-14">Step {n + 1}</span>
                        <input
                          className={inputClass}
                          placeholder="What the person does (optional, e.g. Select APAC)"
                          value={s.label}
                          onChange={(e) => patchStep(i, n, { label: e.target.value })}
                        />
                        <label className="flex items-center gap-1 text-[11px] text-slate-600 whitespace-nowrap">
                          <input type="checkbox" checked={s.clear} onChange={(e) => patchStep(i, n, { clear: e.target.checked })} />
                          Clear filters first
                        </label>
                        <button
                          className="text-slate-400 hover:text-red-600"
                          title="Remove step"
                          onClick={() =>
                            patchJourney(i, { steps: j.steps.filter((_, k) => k !== n) })
                          }
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>

                      {s.filters.map((f, fi) => {
                        const numericInfo = cat?.numeric?.[f.field];
                        const textValues = cat?.columns[f.field] ?? [];
                        const op: FilterOp = f.op ?? 'eq';
                        const setFilter = (patch: Partial<DefFilter>) =>
                          patchStep(i, n, { filters: s.filters.map((x, k) => (k === fi ? { ...x, ...patch } : x)) });
                        return (
                          <div key={fi} className="flex flex-wrap items-center gap-2 pl-16">
                            <span className="text-[11px] text-slate-500 w-16">Filter</span>
                            <select
                              className={`${inputClass} !w-56`}
                              value={f.field}
                              onChange={(e) => {
                                const field = e.target.value;
                                const num = cat?.numeric?.[field];
                                patchStep(i, n, {
                                  filters: s.filters.map((x, k) =>
                                    k === fi
                                      ? num
                                        ? { field, op: 'between' as FilterOp, min: num.min, max: num.max }
                                        : { field, op: 'eq' as FilterOp, value: '' }
                                      : x,
                                  ),
                                });
                              }}
                            >
                              <option value="">Column…</option>
                              {cols.length > 0 && (
                                <optgroup label="Text columns">
                                  {cols.map((c) => (
                                    <option key={c}>{c}</option>
                                  ))}
                                </optgroup>
                              )}
                              {Object.keys(cat?.numeric ?? {}).length > 0 && (
                                <optgroup label="Numeric columns (range)">
                                  {Object.keys(cat?.numeric ?? {}).map((c) => (
                                    <option key={c}>{c}</option>
                                  ))}
                                </optgroup>
                              )}
                            </select>

                            {f.field && !numericInfo && (
                              <select
                                className={`${inputClass} !w-28`}
                                value={op}
                                onChange={(e) =>
                                  setFilter(
                                    e.target.value === 'in'
                                      ? { op: 'in', values: f.value ? [f.value] : [], value: undefined }
                                      : { op: 'eq', value: f.values?.[0] ?? '', values: undefined },
                                  )
                                }
                              >
                                <option value="eq">is</option>
                                <option value="in">is one of</option>
                              </select>
                            )}

                            {numericInfo && (
                              <>
                                <span className="text-[11px] text-slate-500">between</span>
                                <input
                                  inputMode="decimal"
                                  className={`${inputClass} !w-24`}
                                  value={f.min ?? ''}
                                  onChange={(e) => setFilter({ op: 'between', min: e.target.value })}
                                />
                                <span className="text-[11px] text-slate-500">and</span>
                                <input
                                  inputMode="decimal"
                                  className={`${inputClass} !w-24`}
                                  value={f.max ?? ''}
                                  onChange={(e) => setFilter({ op: 'between', max: e.target.value })}
                                />
                                <span className="text-[10px] text-slate-400">
                                  both ends included · data runs from {numericInfo.min} to {numericInfo.max}
                                </span>
                              </>
                            )}

                            {f.field && !numericInfo && op === 'eq' && (
                              <select
                                className={`${inputClass} !w-44`}
                                value={f.value ?? ''}
                                onChange={(e) => setFilter({ value: e.target.value })}
                              >
                                <option value="">Value…</option>
                                {textValues.map((v) => (
                                  <option key={v}>{v}</option>
                                ))}
                              </select>
                            )}

                            {f.field && !numericInfo && op === 'in' && (
                              <div className="flex flex-wrap gap-x-3 gap-y-1 max-h-24 overflow-y-auto border border-slate-200 rounded px-2 py-1">
                                {textValues.map((v) => (
                                  <label key={v} className="flex items-center gap-1 text-[11px] text-slate-700">
                                    <input
                                      type="checkbox"
                                      checked={(f.values ?? []).includes(v)}
                                      onChange={(e) =>
                                        setFilter({
                                          values: e.target.checked
                                            ? [...(f.values ?? []), v]
                                            : (f.values ?? []).filter((x) => x !== v),
                                        })
                                      }
                                    />
                                    {v}
                                  </label>
                                ))}
                              </div>
                            )}

                            <button
                              className="text-slate-400 hover:text-red-600"
                              onClick={() => patchStep(i, n, { filters: s.filters.filter((_, k) => k !== fi) })}
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        );
                      })}
                      <div className="pl-16">
                        <button
                          className={smallBtn}
                          onClick={() => patchStep(i, n, { filters: [...s.filters, { field: '', op: 'eq', value: '' }] })}
                        >
                          <Plus className="w-3 h-3" /> Add filter
                        </button>
                      </div>

                      <div className="pl-16 flex flex-wrap items-center gap-x-4 gap-y-1">
                        <span className="text-[11px] text-slate-500">Read:</span>
                        {(cat?.measures ?? []).map((m) => (
                          <label key={m} className="flex items-center gap-1 text-[11px] text-slate-700">
                            <input
                              type="checkbox"
                              checked={s.metrics.includes(m)}
                              onChange={(e) =>
                                patchStep(i, n, {
                                  metrics: e.target.checked ? [...s.metrics, m] : s.metrics.filter((x) => x !== m),
                                  expected: e.target.checked
                                    ? s.expected
                                    : Object.fromEntries(Object.entries(s.expected).filter(([k]) => k !== m)),
                                })
                              }
                            />
                            {m}
                          </label>
                        ))}
                        <span className="text-[10px] text-slate-400">(none ticked = all calculations)</span>
                      </div>

                      <div className="pl-16 flex flex-wrap items-center gap-x-4 gap-y-1">
                        <span className="text-[11px] text-slate-500">Expected value:</span>
                        {s.metrics.length === 0 && (
                          <span className="text-[10px] text-slate-400">
                            Tick the calculations you want to read to enter their expected values.
                          </span>
                        )}
                        {s.metrics.map((m) => (
                          <label key={m} className="flex items-center gap-1 text-[11px] text-slate-700">
                            {m}
                            <input
                              inputMode="decimal"
                              placeholder="number"
                              className="w-28 px-2 py-1 text-[11px] border border-slate-300 rounded bg-white focus:outline-none focus:border-[#0B6EBD]"
                              value={s.expected[m] ?? ''}
                              onChange={(e) => patchStep(i, n, { expected: { ...s.expected, [m]: e.target.value } })}
                            />
                          </label>
                        ))}
                        {s.metrics.length > 0 && (
                          <label className="flex items-center gap-1 text-[11px] text-slate-700">
                            Allowed variance %
                            <input
                              inputMode="decimal"
                              placeholder="0"
                              className="w-16 px-2 py-1 text-[11px] border border-slate-300 rounded bg-white focus:outline-none focus:border-[#0B6EBD]"
                              value={s.tolerance_pct}
                              onChange={(e) => patchStep(i, n, { tolerance_pct: e.target.value })}
                            />
                          </label>
                        )}
                      </div>
                    </div>
                  ))}
                  <div className="flex items-center gap-2">
                    <button
                      className={smallBtn}
                      onClick={() =>
                        patchJourney(i, {
                          steps: [...j.steps, { label: '', clear: false, filters: [], metrics: [], expected: {}, tolerance_pct: '' }],
                        })
                      }
                    >
                      <Plus className="w-3 h-3" /> Add step
                    </button>
                    <button
                      className="ml-auto text-[11px] text-red-600 hover:underline"
                      onClick={() => setJourneys((js) => js.filter((_, k) => k !== i))}
                    >
                      Remove journey
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
          <datalist id="journey-roles">
            {ROLES.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>

          {error && <div className="bg-red-50 border border-red-200 rounded p-3 text-xs text-red-800">{error}</div>}
          {note && <div className="bg-emerald-50 border border-emerald-200 rounded p-3 text-xs text-emerald-800">{note}</div>}
          {warnings.length > 0 && (
            <div className="bg-amber-50 border border-amber-200 rounded p-3 text-xs text-amber-900 space-y-1">
              <div className="font-semibold">Check these steps</div>
              <ul className="list-disc pl-5">
                {warnings.map((w: string, k: number) => (
                  <li key={k}>{w}</li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="flex justify-end gap-2 p-4 border-t border-slate-200">
          <button onClick={onClose} className={smallBtn}>
            Close
          </button>
          <button
            onClick={() => void save()}
            disabled={busy || journeys.length === 0}
            className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B6EBD] hover:bg-[#095a9c] rounded disabled:opacity-50"
          >
            {busy ? 'Saving…' : 'Save journeys'}
          </button>
        </div>
      </div>
    </div>
  );
};