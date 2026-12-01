// Stage 6 puts one "@@M|..." line per metric into a step's actual_state. The backend now appends three
// fields (evidence, diff text, defect state); the first eight positions are unchanged.
import type { DefectState, Evidence } from './types';

export interface MetricLine {
  metric: string;
  spotfire: string;
  reference: string;
  powerbi: string;
  status: string;
  absDiff: string;
  relPct: string;
  reason: string;
  evidence: Evidence | null;
  diffText: string;
  defectState: DefectState | null;
}

const dash = (v: string | undefined) => (v === undefined || v === '-' ? '' : v);

export function parseMetricLines(actualState: string | null | undefined): MetricLine[] {
  const out: MetricLine[] = [];
  for (const line of String(actualState ?? '').split('\n')) {
    if (!line.startsWith('@@M|')) continue;
    const f = line.slice(4).split('|');
    out.push({
      metric: dash(f[0]), spotfire: dash(f[1]), reference: dash(f[2]), powerbi: dash(f[3]), status: dash(f[4]),
      absDiff: dash(f[5]), relPct: dash(f[6]), reason: dash(f[7]),
      evidence: (dash(f[8]) || null) as Evidence | null,
      diffText: dash(f[9]),
      defectState: (dash(f[10]) || null) as DefectState | null,
    });
  }
  return out;
}

/** The text of a step's actual_state without the machine lines (what a person should read). */
export function stepNarrative(actualState: string | null | undefined): string {
  return String(actualState ?? '').split('\n').filter((l) => !l.startsWith('@@M|')).join('\n').trim();
}
