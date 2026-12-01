import { useState } from 'react';
import { runOracleApi } from './api';
import { when } from './labels';
import type { RunCtx, RunChoice } from './types';
import type { RunOracleHook } from './useRunOracle';

/** The one decision every run needs. Baseline needs no values. Who decided and when is recorded by the server. */
export function RunDecisionCard({ ctx, hook }: { ctx: RunCtx; hook: RunOracleHook }) {
  const { state, write, busy } = hook;
  const rec = state?.decision;
  const current: RunChoice | null = state?.choice ?? null;
  const [editing, setEditing] = useState(!state?.decided);
  const [choice, setChoice] = useState<RunChoice | ''>(current ?? '');
  const [role, setRole] = useState(rec?.role ?? '');
  const [note, setNote] = useState(rec?.note ?? '');
  const ready = choice !== '' && role.trim().length > 0;

  async function save() {
    if (!choice) return;
    const out = await write(() => runOracleApi.decide(ctx, choice, role.trim(), note.trim()));
    if (out) setEditing(false);
  }

  if (state?.decided && !editing) {
    return (
      <section className="ro-card" aria-label="Run decision">
        <div className="ro-head">
          <div>
            <h3>Run decision</h3>
            <span className={`ro-pill ${current === 'BASELINE' ? 'ro-pill-baseline' : 'ro-pill-verify'}`}>
              {current === 'BASELINE' ? 'Continue with Spotfire baseline' : 'Verify with independent values'}
            </span>
            {rec?.legacy ? (
              <p className="ro-muted">Taken from the earlier Oracle forms. Confirm it to record who decided.</p>
            ) : (
              <p className="ro-muted" style={{ margin: '6px 0 0' }}>
                Decided by {rec?.decided_by} ({rec?.role}) on {when(rec?.decided_at)}
                {rec?.note ? <> · “{rec.note}”</> : null}
              </p>
            )}
          </div>
          <button type="button" className="ro-btn" onClick={() => setEditing(true)}>Change decision</button>
        </div>
      </section>
    );
  }

  return (
    <section className="ro-card" aria-label="Run decision">
      <h3>How should this run be judged?</h3>
      <p className="ro-muted" style={{ margin: 0 }}>Choose once per run. It applies to the comparison and to the journeys.</p>
      <div className="ro-options" role="radiogroup" aria-label="Run decision">
        <label className={choice === 'BASELINE' ? 'ro-option on' : 'ro-option'}>
          <input type="radio" name="ro-choice" checked={choice === 'BASELINE'} onChange={() => setChoice('BASELINE')} />
          <span>
            <strong>Continue with Spotfire baseline</strong>
            <small>Power BI must show what Spotfire shows today. Nothing to type.</small>
          </span>
        </label>
        <label className={choice === 'VERIFY' ? 'ro-option on' : 'ro-option'}>
          <input type="radio" name="ro-choice" checked={choice === 'VERIFY'} onChange={() => setChoice('VERIFY')} />
          <span>
            <strong>Verify with independent values</strong>
            <small>Check the KPIs you pick against your own figures or a business formula. This is how legacy defects are found.</small>
          </span>
        </label>
      </div>
      <div className="ro-row">
        <label className="ro-field">Your role
          <input value={role} onChange={(e) => setRole(e.target.value)} placeholder="e.g. Finance report owner" />
        </label>
        <label className="ro-field ro-grow">Note (optional)
          <input value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
      </div>
      <div className="ro-actions">
        <button type="button" className="ro-btn ro-primary" disabled={!ready || busy} onClick={save}>
          {busy ? 'Saving…' : 'Record decision'}
        </button>
        {state?.decided ? <button type="button" className="ro-btn" onClick={() => setEditing(false)}>Cancel</button> : null}
      </div>
    </section>
  );
}
