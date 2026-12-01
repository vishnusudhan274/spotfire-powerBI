import { Fragment, useEffect, useMemo, useState } from 'react';
import { runOracleApi } from './api';
import { DefectBadge, EvidenceBadge } from './EvidenceBadge';
import { resultLabel, resultTone } from './labels';
import type { ResultRow, ResultsPage, RunCtx } from './types';

const PAGE = 50;

/** 4H: summary first, failures first (the server orders them), neutral styling, difference shown in numbers,
 *  evidence and decision on every row, server-side paging for hundreds of rows. */
export function ResultsTable({ ctx, revision, refreshKey, onShowDefects }: {
  ctx: RunCtx; revision: number; refreshKey?: number; onShowDefects?: () => void;
}) {
  const [data, setData] = useState<ResultsPage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState('');
  const [evidence, setEvidence] = useState('');
  const [q, setQ] = useState('');
  const [qLive, setQLive] = useState('');
  const [grouped, setGrouped] = useState(false);
  const [openRow, setOpenRow] = useState<string | null>(null);

  useEffect(() => { const t = setTimeout(() => { setQ(qLive); setPage(1); }, 300); return () => clearTimeout(t); }, [qLive]);
  useEffect(() => {
    let alive = true;
    runOracleApi.results(ctx, { status, evidence, q, page, pageSize: PAGE })
      .then((d) => { if (alive) { setData(d); setErr(null); } })
      .catch((e) => { if (alive) setErr(e instanceof Error ? e.message : String(e)); });
    return () => { alive = false; };
  }, [ctx.projectId, ctx.applicationId, ctx.runId, status, evidence, q, page, revision, refreshKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const groups = useMemo(() => {
    const m = new Map<string, ResultRow[]>();
    for (const r of data?.rows ?? []) m.set(r.item, [...(m.get(r.item) ?? []), r]);
    return [...m.entries()];
  }, [data]);

  const pages = data ? Math.max(1, Math.ceil(data.matching / data.pageSize)) : 1;

  const line = (r: ResultRow) => (
    <tr key={r.id} className={r.status === 'FAIL' ? 'ro-row-differs' : resultTone(r) === 'pending' && r.defectState ? 'ro-row-pending' : undefined}>
      <td>
        <div>{r.name}</div>
        {r.context ? <div className="ro-muted">{r.context}</div> : null}
      </td>
      <td className="ro-num">{r.spotfire ?? '–'}</td>
      <td className="ro-num">{r.powerbi ?? '–'}</td>
      <td>
        <strong className={`ro-res ro-res-${resultTone(r)}`}>{resultLabel(r)}</strong>
        {r.difference && r.status === 'FAIL' ? <div className="ro-diff">{r.difference}</div> : null}
        <DefectBadge state={r.defectState} />
        {r.defectState && onShowDefects ? (
          <div><button type="button" className="ro-link" onClick={onShowDefects}>Review</button></div>
        ) : null}
      </td>
      <td><EvidenceBadge evidence={r.evidence ?? ((r.status === 'PASS' || r.status === 'FAIL') ? 'BASELINE' : undefined)} /></td>
      <td>
        <button type="button" className="ro-link" aria-expanded={openRow === r.id} onClick={() => setOpenRow(openRow === r.id ? null : r.id)}>Why</button>
        {openRow === r.id ? <div className="ro-why">{r.reason}</div> : null}
      </td>
    </tr>
  );

  return (
    <section className="ro-card" aria-label="Results">
      <h3>Results</h3>

      <div className="ro-row">
        <label className="ro-field">Show
          <select value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">All results</option>
            <option value="FAIL">Fails to fix</option>
            <option value="INCONCLUSIVE">Pending or not verified</option>
            <option value="BLOCKED">Blocked</option>
            <option value="PASS">Passed</option>
          </select>
        </label>
        <label className="ro-field ro-grow">Search KPI
          <input value={qLive} onChange={(e) => setQLive(e.target.value)} />
        </label>
        <label className="ro-inline"><input type="checkbox" checked={grouped} onChange={(e) => setGrouped(e.target.checked)} /> Group by KPI</label>
      </div>

      {err ? <p className="ro-note" role="alert">{err}</p> : null}
      <div className="ro-scroll">
        <table className="ro-table">
          <thead><tr><th>KPI / slice</th><th className="ro-num">Spotfire</th><th className="ro-num">Power BI</th><th>Result</th><th>Evidence</th><th /></tr></thead>
          <tbody>
            {data && data.rows.length === 0 ? <tr><td colSpan={6} className="ro-muted">No results match.</td></tr> : null}
            {grouped
              ? groups.map(([item, rows]) => (
                  <Fragment key={item}>
                    <tr className="ro-group"><td colSpan={6}>
                      <strong>{rows[0].name.replace(/ \[.*\]$/, '')}</strong>{' '}
                      <span className="ro-muted">{rows.length} on this page · {rows.filter((r) => r.status === 'FAIL').length} differ</span>
                    </td></tr>
                    {rows.map(line)}
                  </Fragment>
                ))
              : (data?.rows ?? []).map(line)}
          </tbody>
        </table>
      </div>
      {data ? (
        <div className="ro-pager">
          <button type="button" className="ro-btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
          <span>Page {page} of {pages} · {data.matching} result(s)</span>
          <button type="button" className="ro-btn" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
        </div>
      ) : null}
    </section>
  );
}