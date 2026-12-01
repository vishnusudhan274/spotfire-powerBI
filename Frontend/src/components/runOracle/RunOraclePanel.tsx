import { useEffect, useState } from 'react';
import { DefectsDialog } from './DefectsPanel';
import { DesktopRunCard } from './Desktopruncard';
import { KpiSourceTable } from './KpiSourceTable';
import { KpiValueDialog } from './KpiValueDialog';
import { ReferenceDialog } from './ReferenceDialog';
import { ResultsTable } from './ResultsTable';
import { RunDecisionCard } from './RunDecisionCard';
import type { RunCtx } from './types';
import { useRunOracle } from './useRunOracle';
import './runOracle.css';

/** The one oracle for a run (Stage 5 and Stage 6 share it). Mount it in Stage 5 in place of the old Oracle modal;
 *  Stage 6 only needs a link to it, because journeys never ask for values. */
export function RunOraclePanel(props: {
  ctx: RunCtx;
  /** called after any write, so the host can refresh its own Stage 5 / 6 data */
  onChanged?: () => void;
  onSignOff?: () => void;
  /** hide the results table when the host already shows its own */
  hideResults?: boolean;
}) {
  const hook = useRunOracle(props.ctx, props.onChanged);
  const [dialog, setDialog] = useState<{ itemId?: string } | null>(null);
  const [closedSig, setClosedSig] = useState('');               // defects the user closed the pop-up on without deciding
  const [reviewAll, setReviewAll] = useState(false);            // reopened from the Results box
  const { state, loading, error, lastWrite } = hook;
  // A defect is identified by its KPI AND the moment it was first seen. A changed value or formula archives the
  // old defect, and a new one (new first_seen) is created if Spotfire and Power BI still disagree with it, so the
  // pop-up opens again even though the KPI is the same one the user dismissed earlier.
  const pendingSig = (state?.defects ?? []).filter((d) => d.decision === null)
    .map((d) => `${d.item_id}@${d.first_seen}`).sort().join(',');
  const defectCount = state?.defects?.length ?? 0;
  const pendingCount = (state?.defects ?? []).filter((d) => d.decision === null || d.decision === 'LATER').length;

  // Once nothing is pending any more, forget which defects the user dismissed.
  useEffect(() => { if (pendingSig === '') setClosedSig(''); }, [pendingSig]);

  const dialogKpi = dialog?.itemId ? state?.kpis.find((k) => k.itemId === dialog.itemId && k.supported !== false) : undefined;

  if (loading && !state) return <p className="ro-muted">Loading the run oracle…</p>;
  return (
    <div className="ro-root">
      {error ? <p className="ro-note" role="alert">{error}</p> : null}
      {lastWrite?.note && (lastWrite.recompared === false || lastWrite.queuedForDesktop)
        ? <p className="ro-note">{lastWrite.note}</p> : null}
      <RunDecisionCard ctx={props.ctx} hook={hook} />
      <DesktopRunCard ctx={props.ctx} hook={hook} />
      <KpiSourceTable ctx={props.ctx} hook={hook} onAddReferences={(itemId) => setDialog({ itemId })} />
      {defectCount > 0 ? (
        <p className="ro-note">
          ⚑ Legacy defects: {pendingCount} waiting for a decision, {defectCount - pendingCount} decided.{' '}
          <button type="button" className="ro-link" onClick={() => setReviewAll(true)}>Review</button>
        </p>
      ) : null}
      {props.hideResults ? null : (
        <ResultsTable ctx={props.ctx} revision={hook.revision}
                      onShowDefects={() => setReviewAll(true)} />
      )}
      {(reviewAll || (pendingSig !== '' && pendingSig !== closedSig)) ? (
        <DefectsDialog ctx={props.ctx} hook={hook} reviewAll={reviewAll}
                       onClose={() => { setReviewAll(false); setClosedSig(pendingSig); }} />
      ) : null}
      {dialog ? (
        // one KPI -> value and formula in one draft; no KPI -> bulk upload / paste. Closing either discards the draft.
        dialogKpi
          ? <KpiValueDialog ctx={props.ctx} hook={hook} kpi={dialogKpi} mode={dialogKpi.corrected ? 'correction' : 'verify'}
                            onClose={() => setDialog(null)} />
          : <ReferenceDialog ctx={props.ctx} hook={hook} focusItemId={dialog.itemId} onClose={() => setDialog(null)} />
      ) : null}
    </div>
  );
}