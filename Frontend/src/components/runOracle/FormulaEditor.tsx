import { useState } from 'react';
import { runOracleApi } from './api';
import type { FormulaCheck, RunCtx } from './types';

/** The check result, plus the reason a correction cannot be saved (set by the server when the formula does not give the entered value). */
type CheckResult = FormulaCheck & { problem?: string | null };

/** Pre-filled with the Spotfire expression; the owner confirms or edits. The server evaluates it.
 *  With `allowRename` the owner can also change the KPI's name, for a formula that measures something else
 *  than the original KPI (for example a total instead of an average). The original name is kept in the background. */
export function FormulaEditor(props: {
  ctx: RunCtx; itemId: string; initial: string; saveLabel: string; busy: boolean;
  onSave: (formula: string, kpiName?: string) => void | Promise<void>;
  onCancel?: () => void;
  /** show the "KPI name" field */
  allowRename?: boolean;
  /** the name currently shown for this KPI */
  initialName?: string;
  /** the original Spotfire name, offered as "Use original name" when the shown name differs */
  originalName?: string;
  /** the formula corrects a legacy defect: it must give the value the owner entered */
  forCorrection?: boolean;
}) {
  const [formula, setFormula] = useState(props.initial);
  const [name, setName] = useState(props.initialName ?? '');
  const [check, setCheck] = useState<CheckResult | null>(null);
  const [checking, setChecking] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function run() {
    setChecking(true);
    setErr(null);
    try {
      setCheck(await runOracleApi.checkFormula(props.ctx, props.itemId, formula, Boolean(props.forCorrection)));
    } catch (e) {
      setCheck(null);
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setChecking(false);
    }
  }

  const supported = check?.supported === true;
  const problem = supported ? check?.problem ?? null : null;
  const nameMissing = Boolean(props.allowRename) && !name.trim();
  return (
    <div className="ro-formula">
      {props.allowRename ? (
        <label className="ro-field">KPI name
          <input value={name} aria-label="KPI name" onChange={(e) => setName(e.target.value)} />
          <small className="ro-muted">
            Change the name if this formula measures something different from the original KPI
            (for example a total instead of an average). The original name is kept as a reference.
            {props.originalName && props.originalName !== name.trim() ? (
              <> <button type="button" className="ro-link" onClick={() => setName(props.originalName ?? '')}>
                Use original name ({props.originalName})
              </button></>
            ) : null}
          </small>
        </label>
      ) : null}
      <textarea
        rows={2} value={formula} spellCheck={false} aria-label="Business formula"
        onChange={(e) => { setFormula(e.target.value); setCheck(null); }}
      />
      <div className="ro-actions">
        <button type="button" className="ro-btn" onClick={run} disabled={checking || !formula.trim()}>
          {checking ? 'Checking…' : 'Check formula'}
        </button>
        <button type="button" className="ro-btn ro-primary" disabled={!supported || Boolean(problem) || props.busy || nameMissing}
                title={!supported ? 'Check the formula first' : problem ? 'Change the formula first' : nameMissing ? 'Give the KPI a name' : ''}
                onClick={() => void props.onSave(formula.trim(), props.allowRename ? name.trim() : undefined)}>
          {props.saveLabel}
        </button>
        {props.onCancel ? <button type="button" className="ro-btn" onClick={props.onCancel}>Cancel</button> : null}
      </div>
      {problem ? <p className="ro-note" role="alert"><strong>{problem}</strong></p> : null}
      {supported ? (
        <p className="ro-note">Can be evaluated. Total on the source rows: <strong>{check?.total ?? 'no value'}</strong>.
          {check?.warning ? <> <em>{check.warning}</em></> : null}</p>
      ) : null}
      {supported && check?.dax ? (
        <p className="ro-note">Power BI will calculate this as: <span className="ro-code">{check.dax}</span></p>
      ) : null}
      {supported && check?.daxNote ? <p className="ro-note">{check.daxNote}</p> : null}
      {check && !supported ? (
        <p className="ro-note">{check.label ?? 'Not supported: this KPI stays on the Spotfire baseline.'} {check.reason}</p>
      ) : null}
      {err ? <p className="ro-note" role="alert">{err}</p> : null}
    </div>
  );
}