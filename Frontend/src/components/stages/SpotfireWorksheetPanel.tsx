import React, { useCallback, useEffect, useState } from 'react';
import { Download, FolderInput, RefreshCw, CheckCircle2, Clock, AlertTriangle } from 'lucide-react';

interface SpotfireStatus {
  inbox: string;
  outbox: string;
  worksheetReady: boolean;
  planReady: boolean;
  requireExcel: boolean;
  powerBiResultsReceived: boolean;
  fileFound: boolean;
  fileName?: string;
  modified?: string;
  filled?: number;
  total?: number;
  steps: number;
  problems?: string[];
  lastIngested?: { at?: string; status?: string; summary?: string; file?: string | null } | null;
}

const API_BASE = '/api';

/**
 * Spotfire side of the journey comparison: download the worksheet, send it to the Spotfire team,
 * drop the filled file into the inbox folder. The comparison then runs by itself (or on demand).
 */
export const SpotfireWorksheetPanel: React.FC<{ runId: string; onCompared?: () => void }> = ({ runId, onCompared }) => {
  const [st, setSt] = useState<SpotfireStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const base = `${API_BASE}/v1/desktop/runs/${encodeURIComponent(runId)}/spotfire`;

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${base}/status`);
      if (r.ok) setSt((await r.json()) as SpotfireStatus);
    } catch {
      /* keep the last state */
    }
  }, [base]);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(t);
  }, [load]);

  async function compareNow() {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch(`${base}/compare`, {
        method: 'POST',
        headers: { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' },
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Failed (${r.status})`);
      setMsg(body.message || 'Compared.');
      await load();
      onCompared?.();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : 'Compare failed.');
    } finally {
      setBusy(false);
    }
  }

  if (!st) return null;
  const done = st.fileFound && (st.filled ?? 0) > 0;
  const rows: { ok: boolean; text: React.ReactNode }[] = [
    {
      ok: st.planReady,
      text: (
        <>
          Download the worksheet ({st.steps} step/metric rows, Spotfire value left blank) and send it to the Spotfire
          team.
        </>
      ),
    },
    {
      ok: st.fileFound,
      text: (
        <>
          Drop the filled <code>.xlsx</code> into <code className="break-all">{st.inbox}</code>
          {st.fileFound ? ` — found ${st.fileName}` : ' — nothing found yet'}.
        </>
      ),
    },
    {
      ok: done && st.powerBiResultsReceived,
      text: st.powerBiResultsReceived
        ? 'The comparison runs automatically when a new or changed file appears (or press Compare now).'
        : 'Waiting for the Power BI Desktop results; the worksheet will be used as soon as they arrive.',
    },
  ];

  return (
    <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 space-y-3">
      <div>
        <div className="text-xs font-bold text-slate-900">Spotfire values (worksheet)</div>
        <div className="text-xs text-slate-500 mt-1">
          The Spotfire team runs each step in Spotfire and fills in the value. Those numbers are compared with Power BI
          and the Journey Oracle.
          {st.requireExcel
            ? ' Without a filled worksheet every step stays INCONCLUSIVE.'
            : ' Until a filled worksheet arrives, the Spotfire value is computed from the source rows and labelled as such.'}
        </div>
      </div>

      <ol className="space-y-1.5 text-xs">
        {rows.map((r, i) => (
          <li key={i} className="flex items-start gap-2">
            {r.ok ? (
              <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
            ) : (
              <Clock className="w-4 h-4 text-slate-400 shrink-0" />
            )}
            <span className="text-slate-700">
              {i + 1}. {r.text}
            </span>
          </li>
        ))}
      </ol>

      <div className="flex flex-wrap items-center gap-3">
        <a
          href={`${base}/worksheet`}
          className="flex items-center gap-2 px-3 py-1.5 text-xs font-semibold text-white bg-[#0070D2] hover:bg-blue-700 rounded shadow-xs"
        >
          <Download className="w-4 h-4" />
          Download Spotfire worksheet
        </a>
        <button
          onClick={() => void compareNow()}
          disabled={busy || !st.powerBiResultsReceived}
          className="flex items-center gap-2 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs disabled:opacity-50"
        >
          <RefreshCw className={`w-4 h-4 ${busy ? 'animate-spin' : ''}`} />
          Compare now
        </button>
        <span className="flex items-center gap-1.5 text-[11px] text-slate-500">
          <FolderInput className="w-3.5 h-3.5" />
          Inbox: {st.inbox}
        </span>
      </div>

      {st.fileFound && (
        <div className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded p-2.5">
          {st.fileName}: {st.filled} of {st.total} Spotfire values filled
          {st.modified ? ` (saved ${st.modified})` : ''}. Blank cells stay INCONCLUSIVE.
        </div>
      )}
      {st.lastIngested?.summary && (
        <div className="text-[11px] text-slate-600 bg-slate-50 border border-slate-200 rounded p-2.5">
          Last comparison {st.lastIngested.at}: {st.lastIngested.summary}
        </div>
      )}
      {(st.problems?.length ?? 0) > 0 && (
        <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded p-2.5 space-y-1">
          <div className="flex items-center gap-1 font-semibold">
            <AlertTriangle className="w-3.5 h-3.5" /> Problems in the worksheet
          </div>
          {st.problems!.slice(0, 8).map((p, i) => (
            <div key={i}>{p}</div>
          ))}
        </div>
      )}
      {msg && <div className="text-xs text-slate-700 bg-slate-50 border border-slate-200 rounded p-2.5">{msg}</div>}
    </div>
  );
};
