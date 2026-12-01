import React, { useEffect, useRef, useState } from 'react';
import { Download, Upload, CheckCircle2, Clock } from 'lucide-react';

interface DesktopState {
  runId: string;
  packageBuilt: boolean;
  packageUrl: string | null;
  resultsReceived: boolean;
  capturedAt?: string | null;
  queries: number;
  queriesOk: number;
  refresh?: { status?: string; error?: string } | null;
}

const API_BASE = '/api';

/**
 * Guides the person through the Power BI Desktop steps of Approach A.
 * Renders nothing when the backend is not running in Desktop mode.
 */
export const DesktopRunPanel: React.FC<{ runId: string | null | undefined }> = ({ runId }) => {
  const [state, setState] = useState<DesktopState | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!runId) return;
    let cancelled = false;

    async function poll() {
      try {
        const r = await fetch(`${API_BASE}/v1/desktop/runs/${encodeURIComponent(runId as string)}`);
        if (!r.ok) {
          if (!cancelled) setState(null);
          return;
        }
        const data = (await r.json()) as DesktopState;
        if (!cancelled) setState(data);
      } catch {
        if (!cancelled) setState(null);
      }
    }

    void poll();
    const timer = window.setInterval(() => void poll(), 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [runId]);

  if (!runId || !state) return null;

  async function uploadManual(file: File) {
    setBusy(true);
    setMessage(null);
    try {
      const payload = JSON.parse(await file.text());
      const r = await fetch(`${API_BASE}/v1/desktop/runs/${encodeURIComponent(runId as string)}/results/manual`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-user-role': 'admin', 'x-user-name': 'Lakshna' },
        body: JSON.stringify(payload),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `Upload failed (${r.status})`);
      setMessage(body.summary || 'Results accepted. The run is continuing.');
    } catch (e) {
      setMessage(e instanceof Error ? e.message : 'Upload failed.');
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  }

  const steps: { label: string; done: boolean }[] = [
    { label: 'Package built', done: state.packageBuilt },
    { label: 'Open the .pbip in Power BI Desktop and click Refresh', done: state.resultsReceived },
    { label: 'Run assurebi\\run_agent.bat (uploads the results)', done: state.resultsReceived },
  ];

  return (
    <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-5 space-y-4">
      <div>
        <div className="text-xs font-bold text-slate-900">Power BI Desktop validation (Approach A)</div>
        <div className="text-xs text-slate-500 mt-1">
          Nothing is published. These steps are done on the machine that has Power BI Desktop. The run continues
          automatically once the results arrive.
        </div>
      </div>

      <ol className="space-y-1.5 text-xs">
        {steps.map((s, i) => (
          <li key={i} className="flex items-center gap-2">
            {s.done ? (
              <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
            ) : (
              <Clock className="w-4 h-4 text-slate-400 shrink-0" />
            )}
            <span className={s.done ? 'text-slate-800' : 'text-slate-600'}>
              {i + 1}. {s.label}
            </span>
          </li>
        ))}
      </ol>

      <div className="flex flex-wrap items-center gap-3">
        {state.packageBuilt && state.packageUrl && (
          <a
            href={`${API_BASE}${state.packageUrl}`}
            className="flex items-center gap-2 px-3 py-1.5 text-xs font-semibold text-white bg-[#0070D2] hover:bg-blue-700 rounded shadow-xs"
          >
            <Download className="w-4 h-4" />
            Download Power BI package
          </a>
        )}

        <label
          className={`flex items-center gap-2 px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs cursor-pointer ${
            busy ? 'opacity-50 pointer-events-none' : ''
          }`}
        >
          <Upload className="w-4 h-4" />
          Upload powerbi_results.json (if the agent could not upload)
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void uploadManual(f);
            }}
          />
        </label>
      </div>

      {state.resultsReceived && (
        <div className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded p-2.5">
          Results received{state.capturedAt ? ` (${state.capturedAt})` : ''}: {state.queriesOk} of {state.queries}{' '}
          queries succeeded.
          {state.refresh?.status ? ` Refresh status: ${state.refresh.status}.` : ''}
        </div>
      )}

      {message && <div className="text-xs text-slate-700 bg-slate-50 border border-slate-200 rounded p-2.5">{message}</div>}
    </div>
  );
};
