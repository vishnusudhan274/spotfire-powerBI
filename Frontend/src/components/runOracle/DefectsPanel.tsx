import { useEffect, useState } from 'react';
import { runOracleApi } from './api';
import { KpiValueForm } from './KpiValueDialog';
import { when } from './labels';
import type { Defect, DefectDecision, KpiRow, RunCtx } from './types';
import type { RunOracleHook } from './useRunOracle';

const DECISION_TEXT: Record<DefectDecision, string> = {
  ACCEPT: 'Accept the deviation',
  CORRECT: 'Correct it',
  LATER: 'Decide later',
};
const DECISION_HELP: Record<DefectDecision, string> = {
  ACCEPT: 'Power BI keeps reproducing Spotfire. It is listed as a documented exception.',
  CORRECT: 'Your business formula becomes the expected value and the results are compared again.',
  LATER: 'The run carries on. Results for this KPI show “Pending decision”.',
};

function DefectCard({ ctx, hook, d, kpi }: { ctx: RunCtx; hook: RunOracleHook; d: Defect; kpi?: KpiRow }) {
  const [open, setOpen] = useState(d.decision === null || d.decision === 'LATER');
  const [choice, setChoice] = useState<DefectDecision>(d.decision ?? 'ACCEPT');
  const [note, setNote] = useState(d.note ?? '');
  const fv = d.first_value;
  const decide = (decision: DefectDecision) =>
    hook.write(() => runOracleApi.decideDefect(ctx, d.item_id, decision, note.trim()))
      .then((out) => { if (out) setOpen(false); });

  return (
    <article className="ro-defect-card">
      <h4>{d.name}</h4>
      <p style={{ margin: 0 }}>Spotfire and Power BI agree with each other, but not with your independent value.</p>
      <div className="ro-values">
        <div className="ro-value"><small>Spotfire and Power BI</small><b>{fv?.spotfire ?? '–'}</b></div>
        <div className="ro-value ro-value-ref"><small>Your independent value</small><b>{fv?.reference ?? '–'}</b></div>
      </div>
      <p className="ro-muted" style={{ margin: '0 0 6px' }}>
        First seen {when(d.first_seen)} · {d.scopes.length} place(s): {d.scopes.slice(0, 2).join('; ')}
        {d.scopes.length > 2 ? `; and ${d.scopes.length - 2} more` : ''}
      </p>

      {d.decision && !open ? (
        <p>
          <strong>{DECISION_TEXT[d.decision]}.</strong> {d.decided_by} on {when(d.decided_at)}.
          {d.note ? <> “{d.note}”</> : null}{' '}
          <button type="button" className="ro-link" onClick={() => setOpen(true)}>Change</button>
        </p>
      ) : (
        <div>
          <div className="ro-options" role="radiogroup" aria-label={`Decision for ${d.name}`}>
            {(Object.keys(DECISION_TEXT) as DefectDecision[]).map((k) => (
              <label key={k} className={choice === k ? 'ro-option on' : 'ro-option'}>
                <input type="radio" name={`def-${d.item_id}`} checked={choice === k} onChange={() => setChoice(k)} />
                <span><strong>{DECISION_TEXT[k]}</strong><small>{DECISION_HELP[k]}</small></span>
              </label>
            ))}
          </div>
          <label className="ro-field">Reason (kept with the decision)
            <input value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          {choice === 'CORRECT' ? (
            kpi ? (
              // value and formula are edited together and saved together; Cancel keeps everything as it was
              <KpiValueForm ctx={ctx} hook={hook} kpi={kpi} mode="correction"
                            initialValue={kpi.referenceValue ?? fv?.reference}
                            initialFormula={d.corrected_formula ?? kpi.expression}
                            initialTolerance={kpi.referenceTolerance}
                            note={note.trim()}
                            onDone={() => setOpen(false)}
                            onCancel={() => setChoice(d.decision ?? 'ACCEPT')} />
            ) : <p className="ro-muted">This KPI is not available for correction.</p>
          ) : (
            <div className="ro-actions">
              <button type="button" className="ro-btn ro-primary" disabled={hook.busy} onClick={() => void decide(choice)}>Record decision</button>
            </div>
          )}
        </div>
      )}
    </article>
  );
}

/** Legacy defects as a pop-up. It opens by itself when a defect has no answer yet and goes away once every one
 *  has one (including "Decide later"). `reviewAll` reopens it from the Results tile to change an earlier answer. */
export function DefectsDialog({ ctx, hook, reviewAll, onClose }: {
  ctx: RunCtx; hook: RunOracleHook; reviewAll: boolean; onClose: () => void;
}) {
  const defects = hook.state?.defects ?? [];
  const shown = reviewAll ? defects : defects.filter((d) => d.decision === null);
  const kpiOf = (id: string) => hook.state?.kpis.find((k) => k.itemId === id);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  if (shown.length === 0) return null;

  return (
    <div className="ro-overlay" role="dialog" aria-modal="true" aria-label="Legacy defect">
      <div className="ro-dialog ro-dialog-narrow">
        <span className="ro-dialog-flag">⚑ Legacy defect found</span>
        <h3>{shown.length === 1 ? 'One KPI needs your decision' : `${shown.length} KPIs need your decision`}</h3>
        <p className="ro-muted" style={{ margin: '4px 0 0' }}>The run is not stopped. Pick what should happen next.</p>
        {/* Errors and messages from the save are shown here, because the pop-up covers the page behind it. */}
        {hook.error ? <p className="ro-note" role="alert">{hook.error}</p> : null}
        {hook.lastWrite?.note ? <p className="ro-note">{hook.lastWrite.note}</p> : null}
        {shown.map((d) => (
          <DefectCard key={d.item_id + d.first_seen + d.decision + (d.decided_at ?? '')} ctx={ctx} hook={hook} d={d} kpi={kpiOf(d.item_id)} />
        ))}
        <div className="ro-actions" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="ro-btn" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}