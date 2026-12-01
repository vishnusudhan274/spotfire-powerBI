// Thin client for the run-oracle API. The ONLY place that knows about URLs, auth and headers.
// If your app already has an http helper (auth token, X-Tenant-Id), call configureRunOracleApi once at
// start-up and return its headers from getHeaders - nothing else in this folder needs to change.
import type {
  DefectDecision, FormulaCheck, KpiSource, ResultsPage, ResultsQuery, RunChoice, RunCtx, RunOracleState,
  Signoff, UploadReport, UploadRequest, VerifyCheck, VerifyRequest, WriteResult,
} from './types';

interface ApiConfig {
  baseUrl: string;
  getHeaders: () => Record<string, string> | Promise<Record<string, string>>;
}

// AssureBI calls the backend through the /api proxy and sends these headers in every other form.
let config: ApiConfig = {
  baseUrl: '/api',
  getHeaders: () => ({ 'x-user-role': 'admin', 'x-user-name': 'Lakshna' }),
};

export function configureRunOracleApi(next: Partial<ApiConfig>): void {
  config = { ...config, ...next };
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const root = (c: RunCtx) =>
  `${config.baseUrl}/v1/projects/${encodeURIComponent(c.projectId)}/apps/${encodeURIComponent(
    c.applicationId)}/runs/${encodeURIComponent(c.runId)}/run-oracle`;

async function request(c: RunCtx, path: string, init: RequestInit = {}): Promise<Response> {
  const headers: Record<string, string> = { ...(await config.getHeaders()) };
  if (init.body) headers['Content-Type'] = 'application/json';
  const res = await fetch(root(c) + path, { credentials: 'include', ...init, headers: { ...headers, ...(init.headers as object) } });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') msg = body.detail;
      else if (Array.isArray(body?.detail)) msg = body.detail.map((d: { msg?: string }) => d.msg).join('; ');
    } catch { /* keep the status text */ }
    throw new ApiError(res.status, msg);
  }
  return res;
}

const json = async <T,>(c: RunCtx, path: string, init?: RequestInit): Promise<T> =>
  (await request(c, path, init)).json() as Promise<T>;

const post = <T,>(c: RunCtx, path: string, body: unknown) =>
  json<T>(c, path, { method: 'POST', body: JSON.stringify(body) });

export const runOracleApi = {
  state: (c: RunCtx) => json<RunOracleState>(c, ''),

  decide: (c: RunCtx, choice: RunChoice, role: string, note: string) =>
    post<WriteResult>(c, '/decision', { choice, role, note }),

  /** displayName: leave it out to keep the KPI's name; '' removes a business name; text sets one (FORMULA only). */
  setSource: (c: RunCtx, itemId: string, body: {
    source: KpiSource; formula?: string; owner?: string; critical?: boolean; displayName?: string;
  }) => post<WriteResult>(c, `/kpis/${encodeURIComponent(itemId)}/source`, body),

  /** forCorrection: the formula is meant to correct a legacy defect, so it is also held against the value the owner entered. */
  checkFormula: (c: RunCtx, itemId: string, formula: string, forCorrection = false) =>
    post<FormulaCheck>(c, '/formula/check', { itemId, formula, forCorrection }),

  /** Check a value (and formula) without saving anything. */
  checkValue: (c: RunCtx, itemId: string, body: VerifyRequest) =>
    post<VerifyCheck>(c, `/kpis/${encodeURIComponent(itemId)}/verify`, { ...body, preview: true }),

  /** Save the value and the formula together, or nothing at all (the server answers 422 and stores nothing). */
  commitValue: (c: RunCtx, itemId: string, body: VerifyRequest) =>
    post<WriteResult>(c, `/kpis/${encodeURIComponent(itemId)}/verify`, { ...body, preview: false }),

  upload: (c: RunCtx, body: UploadRequest) => post<UploadReport & WriteResult>(c, '/upload', body),

  /** kpiName is only used together with CORRECT: the business name of the KPI under the corrected formula. */
  decideDefect: (c: RunCtx, itemId: string, decision: DefectDecision, note: string, correctedFormula?: string,
                 kpiName?: string) =>
    post<WriteResult>(c, `/defects/${encodeURIComponent(itemId)}`, { decision, note, correctedFormula, kpiName }),

  results: (c: RunCtx, q: ResultsQuery = {}) => {
    const p = new URLSearchParams();
    if (q.status) p.set('status', q.status);
    if (q.evidence) p.set('evidence', q.evidence);
    if (q.item) p.set('item', q.item);
    if (q.q) p.set('q', q.q);
    p.set('page', String(q.page ?? 1));
    p.set('page_size', String(q.pageSize ?? 50));
    return json<ResultsPage>(c, `/results?${p.toString()}`);
  },

  signoff: (c: RunCtx) => json<Signoff>(c, '/signoff'),

  /** Compare again on the Power BI results that are stored for the run. */
  retest: (c: RunCtx) => post<WriteResult>(c, '/retest', {}),

  /** Downloads the Excel request pack (KPI + slice names, blank value / source / owner columns). */
  async downloadRequestPack(c: RunCtx): Promise<void> {
    const blob = await (await request(c, '/request-pack')).blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'assurebi-reference-request.xlsx';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
};

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(new Error('The file could not be read.'));
    r.onload = () => resolve(String(r.result).split(',', 2)[1] ?? '');
    r.readAsDataURL(file);
  });
}