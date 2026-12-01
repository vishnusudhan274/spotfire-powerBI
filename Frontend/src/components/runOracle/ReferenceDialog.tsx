import { useMemo, useState } from 'react';
import { fileToBase64, runOracleApi } from './api';
import type { Mapping, MappingField, RunCtx, UploadReport, UploadRequest } from './types';
import type { RunOracleHook } from './useRunOracle';

const FIELD_TEXT: Record<MappingField, string> = {
  kpi: 'KPI name', slice: 'Slice (blank = total)', value: 'Value', tolerance: 'Allowed variance %', owner: 'Owner', source: 'Source document',
};
const REQUIRED: MappingField[] = ['kpi', 'value'];
type Tab = 'file' | 'paste';

/** 4B: reference values from an Excel / CSV file or a pasted table. The server reports matched and
 *  unmatched rows before anything is stored; the person maps what did not match. */
export function ReferenceDialog(props: { ctx: RunCtx; hook: RunOracleHook; focusItemId?: string; onClose: () => void }) {
  const { ctx, hook, onClose } = props;
  const kpis = hook.state?.kpis ?? [];
  const [tab, setTab] = useState<Tab>('file');
  const [source, setSource] = useState<UploadRequest | null>(null);
  const [report, setReport] = useState<UploadReport | null>(null);
  const [mapping, setMapping] = useState<Mapping | null>(null);
  const [aliases, setAliases] = useState<Record<string, string>>({});
  const [pasted, setPasted] = useState('');
  const [owner, setOwner] = useState('');
  const [docDate, setDocDate] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const names = useMemo(() => new Map((report?.targets ?? []).map((t) => [t.itemId, t.name])), [report]);

  async function analyse(base: UploadRequest, nextMapping?: Mapping | null, nextAliases?: Record<string, string>) {
    setBusy(true);
    setErr(null);
    try {
      const req: UploadRequest = { ...base, mapping: nextMapping ?? undefined, aliases: nextAliases ?? aliases };
      const rep = await runOracleApi.upload(ctx, req);
      setSource(base);
      setReport(rep);
      setMapping(rep.mapping);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function onFile(file: File | undefined) {
    if (!file) return;
    setAliases({});
    try {
      await analyse({ filename: file.name, contentBase64: await fileToBase64(file) });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function commit() {
    if (!source) return;
    setBusy(true);
    setErr(null);
    try {
      const out = await hook.write(() => runOracleApi.upload(ctx, {
        ...source, mapping: mapping ?? undefined, aliases, commit: true, owner: owner.trim() || undefined,
        documentDate: docDate || undefined,
      }));
      if (out) onClose();
    } finally {
      setBusy(false);
    }
  }

  const missingRequired = mapping ? REQUIRED.filter((f) => !mapping[f]) : [];
  const nameMiss = (report?.unmatched ?? []).filter((u) => /No KPI|Several KPIs/.test(u.reason));
  const otherMiss = (report?.unmatched ?? []).filter((u) => !/No KPI|Several KPIs/.test(u.reason));

  return (
    <div className="ro-overlay" role="dialog" aria-modal="true" aria-label="Reference values">
      <div className="ro-dialog">
        <div className="ro-head">
          <h3>Reference values</h3>
          <button type="button" className="ro-btn" onClick={onClose}>Close</button>
        </div>
        <p className="ro-muted">
          Use figures that do not come from Spotfire: a business report, an Excel pack, a calculation. The tool shows what it
          matched before anything is stored. Values are never shown next to the Spotfire numbers while you enter them.
        </p>

        <div className="ro-tabs" role="tablist">
          {([['file', 'Excel / CSV file'], ['paste', 'Paste a table']] as [Tab, string][]).map(([t, label]) => (
            <button key={t} type="button" role="tab" aria-selected={tab === t} className={tab === t ? 'ro-tab on' : 'ro-tab'}
                    onClick={() => { setTab(t); setReport(null); setErr(null); }}>{label}</button>
          ))}
        </div>

        {tab === 'file' ? (
          <div className="ro-pane">
            <input type="file" accept=".xlsx,.xlsm,.csv,.tsv,.txt" aria-label="Choose a file" onChange={(e) => void onFile(e.target.files?.[0])} />
            <p className="ro-muted">Not sure what to send? <button type="button" className="ro-link"
              onClick={() => runOracleApi.downloadRequestPack(ctx).catch(() => undefined)}>Download the request pack</button>, fill the Value column and upload it back.</p>
            {report && report.sheets.length > 1 && source ? (
              <label className="ro-field">Sheet
                <select value={report.sheet} onChange={(e) => void analyse({ ...source, sheet: e.target.value }, null)}>
                  {report.sheets.map((s) => <option key={s}>{s}</option>)}
                </select>
              </label>
            ) : null}
          </div>
        ) : null}

        {tab === 'paste' ? (
          <div className="ro-pane">
            <textarea rows={6} value={pasted} placeholder={'KPI\tSlice\tValue\nTotal sales\tTotal\t1,250,000'}
                      onChange={(e) => setPasted(e.target.value)} aria-label="Pasted table" />
            <button type="button" className="ro-btn ro-primary" disabled={!pasted.trim() || busy}
                    onClick={() => { setAliases({}); void analyse({ pasted }); }}>Read table</button>
          </div>
        ) : null}

        {err ? <p className="ro-note" role="alert">{err}</p> : null}

        {report && mapping ? (
          <div className="ro-pane">
            <fieldset className="ro-map">
              <legend>Which column is which?</legend>
              {(Object.keys(FIELD_TEXT) as MappingField[]).map((f) => (
                <label key={f} className="ro-field">{FIELD_TEXT[f]}{REQUIRED.includes(f) ? ' *' : ''}
                  <select value={mapping[f] ?? ''} onChange={(e) => {
                    const next = { ...mapping, [f]: e.target.value || null } as Mapping;
                    setMapping(next);
                    if (source && (next.kpi && next.value)) void analyse(source, next);
                  }}>
                    <option value="">{REQUIRED.includes(f) ? 'Choose…' : 'Not in my file'}</option>
                    {report.columns.map((c) => <option key={c}>{c}</option>)}
                  </select>
                </label>
              ))}
            </fieldset>
            {missingRequired.length ? <p className="ro-note">Choose the column for: {missingRequired.map((f) => FIELD_TEXT[f]).join(', ')}.</p> : null}
            {report.truncated ? <p className="ro-note">Only the first 20,000 rows were read.</p> : null}

            <p className="ro-summary">
              <strong>{report.summary.matched}</strong> of {report.summary.rows} rows matched, covering{' '}
              <strong>{report.summary.kpis}</strong> KPI(s). <strong>{report.summary.unmatched}</strong> not matched.
            </p>

            {nameMiss.length ? (
              <div>
                <h4>Match these to a KPI</h4>
                <table className="ro-table">
                  <thead><tr><th>Row</th><th>In your file</th><th>Value</th><th>Use KPI</th></tr></thead>
                  <tbody>
                    {nameMiss.map((u) => (
                      <tr key={u.row}>
                        <td>{u.row}</td><td>{u.kpi || '(blank)'}</td><td>{u.value}</td>
                        <td>
                          <select value={aliases[u.kpi.toLowerCase()] ?? ''} disabled={!u.kpi}
                                  onChange={(e) => {
                                    const next = { ...aliases };
                                    if (e.target.value) next[u.kpi.toLowerCase()] = e.target.value; else delete next[u.kpi.toLowerCase()];
                                    setAliases(next);
                                    if (source) void analyse(source, mapping, next);
                                  }}>
                            <option value="">Leave out</option>
                            {[...new Set([...u.suggestions, ...report.targets.map((t) => t.itemId)])].map((id) => (
                              <option key={id} value={id}>{names.get(id) ?? id}</option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}

            {otherMiss.length ? (
              <details>
                <summary>{otherMiss.length} row(s) cannot be used</summary>
                <ul className="ro-list">{otherMiss.map((u) => <li key={u.row}>Row {u.row}: {u.reason}</li>)}</ul>
              </details>
            ) : null}

            {report.matched.length ? (
              <details open={report.matched.length <= 12}>
                <summary>{report.matched.length} matched value(s)</summary>
                <div className="ro-scroll">
                  <table className="ro-table">
                    <thead><tr><th>Row</th><th>KPI</th><th>Slice</th><th>Value</th><th>Read as</th></tr></thead>
                    <tbody>
                      {report.matched.map((m) => (
                        <tr key={`${m.itemId}|${m.slice}`}>
                          <td>{m.row}</td><td>{m.kpi}</td><td>{m.slice}</td><td>{m.value}</td>
                          <td className="ro-muted">{m.notes.join(', ')}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            ) : null}

            <div className="ro-row">
              <label className="ro-field">Owner of these figures
                <input value={owner} onChange={(e) => setOwner(e.target.value)} placeholder="Name or team" />
              </label>
              <label className="ro-field">Date of the document
                <input type="date" value={docDate} onChange={(e) => setDocDate(e.target.value)} />
              </label>
            </div>
            <div className="ro-actions">
              <button type="button" className="ro-btn ro-primary" disabled={busy || report.matched.length === 0 || missingRequired.length > 0} onClick={commit}>
                {busy ? 'Working…' : `Use ${report.matched.length} value(s)`}
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
