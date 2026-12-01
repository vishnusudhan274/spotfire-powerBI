import { DEFECT_TEXT, EVIDENCE_TEXT } from './labels';
import type { DefectState, Evidence } from './types';

/** Evidence strength tag, shown on every result. Shape + words carry the meaning, not colour. */
export function EvidenceBadge({ evidence, long }: { evidence: Evidence | null | undefined; long?: boolean }) {
  const e = EVIDENCE_TEXT[evidence ?? 'NOT_VERIFIED'] ?? EVIDENCE_TEXT.NOT_VERIFIED;
  return (
    <span className={`ro-badge ro-ev-${(evidence ?? 'NOT_VERIFIED').toLowerCase()}`} title={e.long}>
      <span aria-hidden="true">{e.glyph}</span> {long ? e.long : e.short}
    </span>
  );
}

export function DefectBadge({ state }: { state: DefectState | null | undefined }) {
  if (!state) return null;
  return <span className="ro-badge ro-defect" title={DEFECT_TEXT[state]}>⚑ {DEFECT_TEXT[state]}</span>;
}
