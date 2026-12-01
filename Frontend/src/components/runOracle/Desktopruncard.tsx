import { useEffect, useRef } from 'react';
import { runOracleApi } from './api';
import type { RunCtx } from './types';
import type { RunOracleHook } from './useRunOracle';

/** Where the Power BI side of the run stands, and the Retest button.
 *  After a legacy defect is corrected the measure is rebuilt and the run is queued for Power BI Desktop:
 *  this card says so, checks again every 10 seconds, and refreshes the results by itself when they arrive. */
export function DesktopRunCard({ ctx, hook }: { ctx: RunCtx; hook: RunOracleHook }) {
  const { state, write, busy, reload, bump, lastWrite } = hook;
  const d = state?.desktop;
  const waiting = !!d && d.packageBuilt && !d.resultsReceived;
  const was = useRef(false);

  useEffect(() => {
    if (!waiting) return undefined;
    const t = setInterval(() => { void reload(); }, 10000);
    return () => clearInterval(t);
  }, [waiting, reload]);

  useEffect(() => {
    if (was.current && d?.resultsReceived) bump();      // results arrived while this page was open
    was.current = waiting;
  }, [waiting, d?.resultsReceived]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return null;
  return (
    <section className="ro-card" aria-label="Power BI run">
      <div className="ro-head">
        <div>
          <h3>Power BI run</h3>
          {waiting ? (
            <p className="ro-muted" style={{ margin: 0 }}>
              Waiting for Power BI Desktop. The watcher runs the queries by itself; the comparison starts automatically
              when the results arrive. This page checks every 10 seconds.
            </p>
          ) : (
            <p className="ro-muted" style={{ margin: 0 }}>
              Power BI results are in. Retest compares Spotfire, Power BI and the oracle again on them.
            </p>
          )}
          {!waiting && lastWrite?.recompared && typeof lastWrite.compareSummary === 'string' ? (
            <p className="ro-note">{lastWrite.compareSummary}</p>
          ) : null}
        </div>
        <div className="ro-actions">
          {waiting ? (
            <button type="button" className="ro-btn" disabled={busy} onClick={() => void reload()}>Check again</button>
          ) : (
            <button type="button" className="ro-btn ro-primary" disabled={busy}
                    onClick={() => void write(() => runOracleApi.retest(ctx))}>
              {busy ? 'Comparing…' : 'Retest'}
            </button>
          )}
        </div>
      </div>
    </section>
  );
}