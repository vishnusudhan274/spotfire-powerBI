import { useEffect, useState } from 'react';
import { runOracleApi } from './api';
import type { KpiRow, RunCtx, VerifyCheck } from './types';
import type { RunOracleHook } from './useRunOracle';

/** verify     = the owner enters a value (and may add the formula that gives it)
 *  correction = a legacy defect is being corrected: the formula is required and must give the value */
export type ValueMode = 'verify' | 'correction';

/** One draft for one KPI: the value and the formula are edited together.
 *
 *  - "Check" asks the server whether the value and the formula agree. Nothing is stored.
 *  - "Save" is enabled only after a successful check, and stores the value and the formula in ONE write.
 *  - "Cancel" (or closing the dialog) throws the draft away. Nothing has been stored, so nothing changes.
 *  Any edit clears the last check, so what is saved is always exactly what was checked. */
export function KpiValueForm(props: {
  ctx: RunCtx; hook: RunOracleHook; kpi: KpiRow; mode: ValueMode;
  initialValue?: string | null; initialFormula?: string | null; initialTolerance?: string | null;
  /** the reason typed with a defect decision, kept with the correction */
  note?: string;
  onDone: () => void; onCancel: () => void;
}) {
  const { ctx, hook, kpi, mode } = props;
  const correction = mode === 'correction';
  const [value, setValue] = useState(props.initialValue ?? '');
  const [withFormula, setWithFormula] = useState(correction || kpi.source === 'FORMULA');
  const [formula, setFormula] = useState(props.initialFormula || kpi.formula || kpi.expression || '');
  const [tol, setTol] = useState(props.initialTolerance ?? '');
  const [name, setName] = useState(kpi.name);
  const [check, setCheck] = useState<VerifyCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const body = () => ({
    value: value.trim(),
    tolerancePct: tol.trim() || null,
    formula: withFormula ? formula.trim() : null,
    displayName: withFormula ? name.trim() : undefined,
    note: props.note,
    mode,
  });
  const edit = (fn: () => void) => { fn(); setCheck(null); setErr(null); };

  async function runCheck() {
    setChecking(true);
    setErr(null);
    try {
      setCheck(await runOracleApi.checkValue(ctx, kpi.itemId, body()));
    } catch (e) {
      setCheck(null);
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setChecking(false);
    }
  }

  async function save() {
    const out = await hook.write(() => runOracleApi.commitValue(ctx, kpi.itemId, body()));
    if (out) props.onDone();
  }

  const canCheck = !checking && value.trim() !== '' && (!withFormula || formula.trim() !== '');
  const saveLabel = check?.correction ? 'Save value and corrected formula'
    : withFormula ? 'Save value and formula' : 'Save value';
  const nameMissing = withFormula && !name.trim();

  return (
    <div className="ro-formula">
      <label className="ro-field">Your value for {kpi.name} (total)
        <input value={value} inputMode="decimal" aria-label="Your value"
               onChange={(e) => edit(() => setValue(e.target.value))} />
      </label>
      <label className="ro-field">Allowed variance % (optional)
        <input value={tol} inputMode="decimal" aria-label="Allowed variance percent"
               onChange={(e) => edit(() => setTol(e.target.value))} />
      </label>

      {!correction ? (
        <label className="ro-inline">
          <input type="checkbox" checked={withFormula} onChange={(e) => edit(() => setWithFormula(e.target.checked))} />
          {' '}Also give the business formula that produces this value
        </label>
      ) : (
        <p className="ro-muted" style={{ margin: '4px 0' }}>
          Give the formula that produces your value. Either the value or the formula can be changed: they are saved
          together, and only when they agree.
        </p>
      )}

      {withFormula ? (
        <>
          <label className="ro-field">KPI name
            <input value={name} aria-label="KPI name" onChange={(e) => edit(() => setName(e.target.value))} />
            <small className="ro-muted">
              Change the name if this formula measures something different from the original KPI. The original name
              is kept as a reference.
              {kpi.originalName && kpi.originalName !== name.trim() ? (
                <> <button type="button" className="ro-link" onClick={() => edit(() => setName(kpi.originalName ?? ''))}>
                  Use original name ({kpi.originalName})
                </button></>
              ) : null}
            </small>
          </label>
          <textarea rows={2} value={formula} spellCheck={false} aria-label="Business formula"
                    onChange={(e) => edit(() => setFormula(e.target.value))} />
        </>
      ) : null}

      <div className="ro-actions">
        <button type="button" className="ro-btn" onClick={() => void runCheck()} disabled={!canCheck}>
          {checking ? 'Checking…' : 'Check'}
        </button>
        <button type="button" className="ro-btn ro-primary" disabled={!check?.ok || hook.busy || nameMissing}
                title={!check ? 'Check first' : !check.ok ? 'Fix the problem first' : nameMissing ? 'Give the KPI a name' : ''}
                onClick={() => void save()}>
          {hook.busy ? 'Saving…' : saveLabel}
        </button>
        <button type="button" className="ro-btn" onClick={props.onCancel} disabled={hook.busy}>Cancel</button>
      </div>

      {check ? (
        <div>
          {check.spotfire != null ? (
            <p className="ro-note">
              Spotfire shows <strong>{check.spotfire}</strong>. Your value is <strong>{check.value}</strong>
              {check.matchesSpotfire === true ? ': they agree.' : check.matchesSpotfire === false ? ': they differ.' : '.'}
            </p>
          ) : null}
          {withFormula && check.formulaTotal != null ? (
            <p className="ro-note">
              Your formula gives <strong>{check.formulaTotal}</strong>
              {check.formulaMatchesValue === true ? ': it matches your value.'
                : check.formulaMatchesValue === false ? ': it does not match your value.' : '.'}
            </p>
          ) : null}
          {check.problem ? <p className="ro-note" role="alert"><strong>{check.problem}</strong></p> : null}
          {check.warning ? <p className="ro-note"><em>{check.warning}</em></p> : null}
          {check.ok && check.correction ? (
            <p className="ro-note">
              Saving records this as a correction of the legacy defect: Power BI will be rebuilt with your formula.
            </p>
          ) : null}
          {check.ok && !withFormula && check.matchesSpotfire === false ? (
            <p className="ro-note">
              Your value differs from Spotfire. If Power BI shows the same number as Spotfire, this becomes a legacy
              defect and you will be asked what to do with it.
            </p>
          ) : null}
          {check.dax ? <p className="ro-note">Power BI will calculate this as: <span className="ro-code">{check.dax}</span></p> : null}
          {check.daxNote ? <p className="ro-note">{check.daxNote}</p> : null}
        </div>
      ) : null}
      {err ? <p className="ro-note" role="alert">{err}</p> : null}
      {hook.error ? <p className="ro-note" role="alert">{hook.error}</p> : null}
    </div>
  );
}

/** The form as a pop-up. Escape and Close discard the draft: nothing was stored, so nothing changes. */
export function KpiValueDialog(props: {
  ctx: RunCtx; hook: RunOracleHook; kpi: KpiRow; mode: ValueMode; onClose: () => void;
}) {
  const { kpi, onClose } = props;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div className="ro-overlay" role="dialog" aria-modal="true" aria-label={`Value for ${kpi.name}`}>
      <div className="ro-dialog ro-dialog-narrow">
        <div className="ro-head">
          <h3>{props.mode === 'correction' ? 'Correct' : 'Value for'} {kpi.name}</h3>
          <button type="button" className="ro-btn" onClick={onClose}>Close</button>
        </div>
        <p className="ro-muted">
          Nothing is saved until you press Save. Close discards what you typed.
        </p>
        <KpiValueForm ctx={props.ctx} hook={props.hook} kpi={kpi} mode={props.mode}
                      initialValue={kpi.referenceValue} initialFormula={kpi.corrected ? kpi.formula : null}
                      initialTolerance={kpi.referenceTolerance}
                      onDone={onClose} onCancel={onClose} />
      </div>
    </div>
  );
}
