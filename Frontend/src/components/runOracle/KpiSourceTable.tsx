import { useMemo, useState } from 'react';
import { runOracleApi } from './api';
import { FormulaEditor } from './FormulaEditor';
import type { KpiRow, KpiSource, RunCtx } from './types';
import type { RunOracleHook } from './useRunOracle';

const SOURCE_TEXT: Record<KpiSource, string> = {
  BASELINE: 'Spotfire baseline',
  REFERENCE: 'Reference value',
  FORMULA: 'Business formula',
};

/** 4B: choose a source per KPI (default Baseline). Signals are facts to weigh; the owner ticks "verify". */
export function KpiSourceTable(props: {
  ctx: RunCtx; hook: RunOracleHook; onAddReferences: (itemId?: string) => void;
}) {
  const { ctx, hook } = props;
  const { state, write, busy } = hook;
  const [editing, setEditing] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const [onlyTicked, setOnlyTicked] = useState(false);

  const kpis = state?.kpis ?? [];
  const shown = useMemo(() => kpis.filter((k) =>
    (!filter || k.name.toLowerCase().includes(filter.toLowerCase())) &&
    (!onlyTicked || k.critical)), [kpis, filter, onlyTicked]);

  if (!state) return null;
  if (state.choice !== 'VERIFY') {
    return (
      <section className="ro-card" aria-label="KPI sources">
        <h3>KPI sources</h3>
        <p className="ro-muted">
          {state.choice === 'BASELINE'
            ? 'This run continues with the Spotfire baseline, so every KPI is checked against what Spotfire shows. Nothing to enter. Change the run decision above to verify KPIs independently.'
            : 'Make the run decision above first.'}
        </p>
      </section>
    );
  }

  const set = (k: KpiRow, source: KpiSource,
               extra: { formula?: string; owner?: string; critical?: boolean; displayName?: string } = {}) =>
    write(() => runOracleApi.setSource(ctx, k.itemId, { source, ...extra }));

  return (
    <section className="ro-card" aria-label="KPI sources">
      <div className="ro-head">
        <h3>What should each KPI be checked against?</h3>
        <div className="ro-actions">
          <button type="button" className="ro-btn ro-primary" onClick={() => props.onAddReferences()}>
            Upload or paste values…
          </button>
        </div>
      </div>
      <p className="ro-muted">
        Tick “Verify” for the KPIs that matter to your business and pick what to check them against. KPIs you leave alone
        are checked against the Spotfire baseline.
      </p>
      <div className="ro-row">
        <input className="ro-search" placeholder="Find a KPI" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <label className="ro-inline">
          <input type="checkbox" checked={onlyTicked} onChange={(e) => setOnlyTicked(e.target.checked)} /> Only ticked KPIs
        </label>
        <span className="ro-muted">{shown.length} of {kpis.length}</span>
      </div>
      <div className="ro-scroll">
        <table className="ro-table">
          <thead><tr><th>Verify</th><th>KPI</th><th>Checked against</th><th>Detail</th></tr></thead>
          <tbody>
            {shown.map((k) => {
              const unsupported = k.supported === false;
              const renamed = Boolean(k.originalName) && k.originalName !== k.name;
              return (
                <tr key={k.itemId}>
                  <td>
                    <input type="checkbox" aria-label={`Verify ${k.name}`} disabled={unsupported || busy}
                           checked={Boolean(k.critical)}
                           onChange={(e) => set(k, k.source, { formula: k.formula ?? undefined, critical: e.target.checked })} />
                  </td>
                  <td>
                    <strong>{k.name}</strong>
                    {renamed ? <div className="ro-muted">Originally: {k.originalName}</div> : null}
                    <div className="ro-code">{k.expression}</div>
                  </td>
                  <td>
                    {unsupported ? <span className="ro-muted">{k.notSupportedReason}</span> : (
                      <select value={k.source} disabled={busy} aria-label={`Source for ${k.name}`}
                              onChange={(e) => {
                                const s = e.target.value as KpiSource;
                                if (s === 'BASELINE') void set(k, s);
                                else if (s === 'FORMULA') setEditing(k.itemId);
                                else props.onAddReferences(k.itemId);
                              }}>
                        {(Object.keys(SOURCE_TEXT) as KpiSource[]).map((s) => <option key={s} value={s}>{SOURCE_TEXT[s]}</option>)}
                      </select>
                    )}
                  </td>
                  <td>
                    {editing === k.itemId ? (
                      <FormulaEditor ctx={ctx} itemId={k.itemId} initial={k.formula || k.expression || ''} busy={busy}
                                     saveLabel="Use this formula"
                                     allowRename initialName={k.name} originalName={k.originalName ?? k.name}
                                     onCancel={() => setEditing(null)}
                                     onSave={async (f, n) => {
                                       if (await set(k, 'FORMULA', { formula: f, displayName: n })) setEditing(null);
                                     }} />
                    ) : k.source === 'REFERENCE' ? (
                      <span>{k.referenceValue ? <>Value <strong>{k.referenceValue}</strong> · </> : null}
                        {k.referenceCount ?? 0} reference value(s){k.provenance?.document ? ` from ${k.provenance.document}` : ''}
                        {k.provenance?.owner ? ` · ${k.provenance.owner}` : ''}{' '}
                        {/* always available: the drop-down cannot re-pick the entry that is already selected */}
                        <button type="button" className="ro-link" onClick={() => props.onAddReferences(k.itemId)}>Change</button>
                      </span>
                    ) : k.source === 'FORMULA' ? (
                      <span>
                        <span className="ro-code">{k.formula}</span>{k.corrected ? ' (corrected after a legacy defect)' : ''}
                        {k.corrected && k.referenceValue ? <> · value <strong>{k.referenceValue}</strong></> : null}{' '}
                        {k.corrected ? (
                          // a correction is a value and a formula that belong together: edit both in one dialog
                          <button type="button" className="ro-link" onClick={() => props.onAddReferences(k.itemId)}>Change value or formula</button>
                        ) : (
                          <>
                            <button type="button" className="ro-link" onClick={() => setEditing(k.itemId)}>Edit</button>{' '}
                            <button type="button" className="ro-link" onClick={() => props.onAddReferences(k.itemId)}>Add a value</button>
                          </>
                        )}
                      </span>
                    ) : <span className="ro-muted">Power BI must match Spotfire</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}