// Types for the run-oracle API (Backend/app/routers/run_oracle.py). Field names match the JSON exactly.

export type RunChoice = 'BASELINE' | 'VERIFY';
export type KpiSource = 'BASELINE' | 'REFERENCE' | 'FORMULA';
export type Evidence = 'INDEPENDENT' | 'BUSINESS_DEFINED' | 'BASELINE' | 'NOT_VERIFIED';
export type DefectDecision = 'ACCEPT' | 'CORRECT' | 'LATER';
export type DefectState = 'UNDECIDED' | 'ACCEPTED' | 'CORRECTING' | 'DEFERRED';
export type ResultStatus = 'PASS' | 'FAIL' | 'BLOCKED' | 'INCONCLUSIVE';

export interface RunCtx {
  projectId: string;
  applicationId: string;
  runId: string;
}

export interface RunDecisionRecord {
  choice?: RunChoice;
  decided_by?: string;
  role?: string;
  note?: string;
  decided_at?: string;
  version?: number;
  legacy?: boolean;
}

export interface Provenance {
  source_type?: string;
  document?: string;
  owner?: string;
  date?: string | null;
  stored_at?: string;
}

export interface KpiRow {
  itemId: string;
  name: string;
  expression?: string | null;
  source: KpiSource;
  formula?: string | null;
  owner?: string;
  critical?: boolean;
  provenance?: Provenance | null;
  referenceCount?: number;
  corrected?: boolean;
  signals?: string[];
  supported?: boolean; // only present (false) for calculations the translator cannot handle
  notSupportedReason?: string;
  originalName?: string;
  displayName?: string | null;
  /** the Total reference value stored for this KPI (kept while a correction is active) */
  referenceValue?: string | null;
  referenceTolerance?: string | null;
}
export interface Defect {
  item_id: string;
  name: string;
  first_seen: string;
  scopes: string[];
  decision: DefectDecision | null;
  decided_by?: string;
  decided_at?: string;
  note?: string;
  scope?: string;
  corrected_formula?: string;
  first_value?: { spotfire?: string | null; powerbi?: string | null; reference?: string | null };
}

export interface SignoffException {
  kpi: string;
  decision: string;
  decided_by?: string;
  decided_at?: string;
  note?: string;
  scope?: string;
}

export interface Signoff {
  canSignOff: boolean;
  blockers: string[];
  exceptions: SignoffException[];
  oracleVersion?: number | null;
}

export interface RunOracleState {
  decision: RunDecisionRecord | null;
  decided: boolean;
  choice: RunChoice | null;
  legacyValues: boolean;
  version: number;
  kpis: KpiRow[];
  defects: Defect[];
  signoff: Signoff;
  history: { at: string; by: string; what: string; version: number }[];
  desktop?: { packageBuilt: boolean; resultsReceived: boolean; revision: number };
}

/** Returned by every write: the new version plus what happened when results were compared again. */
export interface WriteResult {
  version?: number;
  recompared?: boolean;
  note?: string;
  compareSummary?: string;
  replaySummary?: string;
  [k: string]: unknown;
}

export interface FormulaCheck {
  supported: boolean;
  total?: string | null;
  reason?: string;
  sameAsSpotfire?: boolean;
  warning?: string;
  label?: string;
  dax?: string;
  daxNote?: string;
}

/** A typed value (and optional formula) for one KPI. preview=true only checks, nothing is stored. */
export interface VerifyRequest {
  value: string;
  formula?: string | null;
  tolerancePct?: string | null;
  displayName?: string;
  note?: string;
  mode: 'verify' | 'correction';
  preview?: boolean;
}

/** What the server found when it checked a value and formula. `ok` is true only when it may be saved. */
export interface VerifyCheck {
  ok: boolean;
  problem?: string | null;
  warning?: string | null;
  spotfire?: string | null;
  value?: string | null;
  formulaTotal?: string | null;
  matchesSpotfire?: boolean | null;
  formulaMatchesValue?: boolean | null;
  /** the value differs from Spotfire and a formula is given, so the save records a correction */
  correction?: boolean;
  supported?: boolean | null;
  sameAsSpotfire?: boolean;
  dax?: string | null;
  daxNote?: string | null;
}

// ---- upload -------------------------------------------------------------------------------
export type MappingField = 'kpi' | 'slice' | 'value' | 'tolerance' | 'owner' | 'source';
export type Mapping = Record<MappingField, string | null>;

export interface UploadRequest {
  filename?: string;
  contentBase64?: string;
  pasted?: string;
  sheet?: string;
  mapping?: Partial<Mapping>;
  aliases?: Record<string, string>; // raw KPI text -> itemId
  commit?: boolean;
  owner?: string;
  documentDate?: string;
}

export interface MatchedRow {
  row: number;
  itemId: string;
  kpi: string;
  slice: string;
  value: string;
  tolerance_pct: string | null;
  notes: string[];
  owner: string;
  source: string;
}

export interface UnmatchedRow {
  row: number;
  kpi: string;
  slice: string;
  value: string;
  reason: string;
  suggestions: string[]; // item ids
}

export interface UploadReport {
  columns: string[];
  sheets: string[];
  sheet: string;
  truncated: boolean;
  mapping: Mapping;
  targets: { itemId: string; name: string }[];
  matched: MatchedRow[];
  unmatched: UnmatchedRow[];
  summary: { rows: number; matched: number; unmatched: number; kpis: number };
  stored: boolean;
  version?: number | null;
  kpisStored?: number;
}

// ---- results ------------------------------------------------------------------------------
export interface ResultRow {
  id: string;
  item: string;
  name: string;
  context: string | null;
  spotfire: string | null;
  powerbi: string | null;
  status: ResultStatus | string;
  difference: string | null;
  evidence: Evidence | null;
  evidenceLabel: string | null;
  defectState: DefectState | null;
  decision: DefectDecision | null;
  oracleVersion: string | null;
  stale: boolean;
  reason: string;
}

export interface ResultsPage {
  summary: {
    total: number;
    byStatus: Record<string, number>;
    byEvidence: Record<string, number>;
    defects: number;
    failures: number;
  };
  page: number;
  pageSize: number;
  matching: number;
  rows: ResultRow[];
}

export interface ResultsQuery {
  status?: string;
  evidence?: string;
  item?: string;
  q?: string;
  page?: number;
  pageSize?: number;
}

// ---- journeys -----------------------------------------------------------------------------
export interface JourneyRule {
  journey: string;
  step: number;
  metric: string;
  rule: string;
  status: 'PASS' | 'FAIL';
  reason: string;
}