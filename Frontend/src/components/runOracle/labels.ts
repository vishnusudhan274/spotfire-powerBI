// Plain-language labels. Neutral wording only: no pass/fail colours are used anywhere in this folder.
import type { DefectState, Evidence, ResultRow } from './types';

export const EVIDENCE_TEXT: Record<Evidence, { short: string; long: string; glyph: string }> = {
  INDEPENDENT: { short: 'Independent', long: 'Independent (reference value)', glyph: '◆' },
  BUSINESS_DEFINED: { short: 'Business-defined', long: 'Business-defined (formula)', glyph: '◇' },
  BASELINE: { short: 'Baseline', long: 'Baseline (matches accepted Spotfire)', glyph: '○' },
  NOT_VERIFIED: { short: 'Not verified', long: 'Not verified', glyph: '–' },
};

export const EVIDENCE_ORDER: Evidence[] = ['INDEPENDENT', 'BUSINESS_DEFINED', 'BASELINE', 'NOT_VERIFIED'];

export const DEFECT_TEXT: Record<DefectState, string> = {
  UNDECIDED: 'Legacy defect: not decided',
  DEFERRED: 'Legacy defect: decide later',
  ACCEPTED: 'Legacy defect: accepted deviation',
  CORRECTING: 'Legacy defect: being corrected',
};

/** One short label per result row. Spotfire != Power BI is a difference to fix; a legacy defect is a different thing. */
export function resultLabel(r: Pick<ResultRow, 'status' | 'defectState' | 'stale'>): string {
  if (r.defectState === 'UNDECIDED' || r.defectState === 'DEFERRED') return 'Pending decision';
  if (r.stale) return 'Stale: compare again';
  switch (r.status) {
    case 'PASS': return r.defectState === 'ACCEPTED' ? 'Pass (documented exception)' : 'Pass';
    case 'FAIL': return 'Fail';
    case 'BLOCKED': return 'Blocked';
    case 'INCONCLUSIVE': return 'Not verified';
    default: return String(r.status);
  }
}

/** Which colour word a result gets: pass, fail, pending, blocked. */
export function resultTone(r: Pick<ResultRow, 'status' | 'defectState' | 'stale'>): 'pass' | 'fail' | 'pending' | 'blocked' {
  if (r.defectState === 'UNDECIDED' || r.defectState === 'DEFERRED' || r.stale) return 'pending';
  if (r.status === 'PASS') return 'pass';
  if (r.status === 'FAIL') return 'fail';
  if (r.status === 'BLOCKED') return 'blocked';
  return 'pending';
}

export function when(iso?: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** A typed cell for CSV: quote when needed (used to turn a typed value into the pasted table the API reads). */
export function csvCell(v: string): string {
  return /[",\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v;
}
