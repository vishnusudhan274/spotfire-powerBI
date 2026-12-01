import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Download, Upload, RefreshCw, CheckCircle2, Clock, AlertTriangle } from 'lucide-react';

interface SpotfireStatus {
  scriptReady: boolean;
  planReady: boolean;
  requireResults: boolean;
  powerBiResultsReceived: boolean;
  fileFound: boolean;
  fileName?: string;
  modified?: string;
  filled?: number;
  total?: number;
  steps: number;
  screens?: { journey: string; step: number | string | null; filters: string; files: string[] }[];
  problems?: string[];
  lastIngested?: { at?: string; status?: string; summary?: string; file?: string | null } | null;
}

const API_BASE = '/api';
const HEADERS = { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' };

const btn =
  'flex items-center gap-2 px-3 py-1.5 text-xs font-semibold rounded shadow-xs disabled:opacity-50 border';
const btnPrimary = `${btn} text-white bg-[#0070D2] hover:bg-blue-700 border-transparent`;
const btnPlain = `${btn} text-slate-700 bg-white hover:bg-slate-50 border-slate-300`;

/**
 * Spotfire values for the journey comparison: download the generated script, upload the results package
 * (values and screenshots) it writes. The comparison runs as soon as the results are uploaded.
 */
export const SpotfireScriptPanel: React.FC<{ runId: string; onCompared?: () => void }> = ({ runId, onCompared }) => {
  const [st, setSt] = useState<SpotfireStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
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

  async function call(path: string, init: RequestInit) {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch(`${base}${path}`, { ...init, headers: { ...HEADERS, ...(init.headers ?? {}) } });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (${r.status}).`);
      setMsg({ ok: body.ok !== false, text: body.message || 'Done.' });
      await load();
      onCompared?.();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Request failed.' });
    } finally {
      setBusy(false);
    }
  }

  async function upload(file: File) {
    await call('/results', {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: await file.arrayBuffer(),
    });
  }

  if (!st) return null;
  const received = st.fileFound && (st.filled ?? 0) > 0;
  const noSteps = st.planReady && st.steps === 0;

  return (
    <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-bold text-slate-900">Spotfire script</div>
        <div className="flex items-center gap-1.5 text-[11px] text-slate-600">
          {received ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-600" />
          ) : (
            <Clock className="w-4 h-4 text-slate-400" />
          )}
          {received ? `${st.filled} of ${st.total} values received` : 'No results uploaded'}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <a
          href={noSteps || !st.planReady ? undefined : `${base}/script`}
          aria-disabled={noSteps || !st.planReady}
          className={`${btnPrimary} ${noSteps || !st.planReady ? 'opacity-50 pointer-events-none' : ''}`}
        >
          <Download className="w-4 h-4" />
          Download script
        </a>
        <button onClick={() => fileRef.current?.click()} disabled={busy || !st.planReady} className={btnPlain}>
          <Upload className="w-4 h-4" />
          Upload results
        </button>
        <input
          ref={fileRef}
          type="file"
          accept=".zip,.json,application/zip,application/json"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) void upload(f);
            e.target.value = '';
          }}
        />
        <button
          onClick={() => void call('/compare', { method: 'POST' })}
          disabled={busy || !st.fileFound || !st.powerBiResultsReceived}
          className={btnPlain}
        >
          <RefreshCw className={`w-4 h-4 ${busy ? 'animate-spin' : ''}`} />
          Compare now
        </button>
      </div>

      {st.fileFound && (
        <div className="text-[11px] text-slate-500">
          {st.fileName}
          {st.modified ? ` · ${new Date(st.modified).toLocaleString()}` : ''}
          {!st.powerBiResultsReceived ? ' · waiting for the Power BI results' : ''}
        </div>
      )}
      {noSteps && <div className="text-[11px] text-slate-500">Define at least one journey step to generate the script.</div>}
      {(st.screens?.length ?? 0) > 0 && (
        <details className="border border-slate-200 rounded">
          <summary className="cursor-pointer px-3 py-2 text-xs font-semibold text-slate-700">
            Spotfire screenshots ({st.screens!.reduce((n, g) => n + g.files.length, 0)})
          </summary>
          <div className="p-3 space-y-3">
            {st.screens!.map((g, i) => (
              <div key={i} className="space-y-1">
                <div className="text-[11px] text-slate-600">
                  <span className="font-semibold text-slate-800">{g.journey}</span> · step {g.step ?? i + 1} · {g.filters}
                </div>
                <div className="flex flex-wrap gap-2">
                  {g.files.map((f) => (
                    <a key={f} href={`${base}/screens/${encodeURIComponent(f)}`} target="_blank" rel="noreferrer">
                      <img
                        src={`${base}/screens/${encodeURIComponent(f)}`}
                        alt={`${g.journey} step ${g.step}`}
                        loading="lazy"
                        className="h-24 w-auto border border-slate-200 rounded bg-white"
                      />
                    </a>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </details>
      )}
      {st.lastIngested?.summary && (
        <div className="text-[11px] text-slate-600 bg-slate-50 border border-slate-200 rounded p-2.5">
          {st.lastIngested.summary}
        </div>
      )}
      {(st.problems?.length ?? 0) > 0 && (
        <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded p-2.5 space-y-1">
          <div className="flex items-center gap-1 font-semibold">
            <AlertTriangle className="w-3.5 h-3.5" /> Results need attention
          </div>
          {st.problems!.slice(0, 8).map((p, i) => (
            <div key={i}>{p}</div>
          ))}
        </div>
      )}
      {msg && (
        <div
          className={`text-xs rounded p-2.5 border ${
            msg.ok ? 'text-slate-700 bg-slate-50 border-slate-200' : 'text-red-800 bg-red-50 border-red-200'
          }`}
        >
          {msg.text}
        </div>
      )}
    </div>
  );
};
