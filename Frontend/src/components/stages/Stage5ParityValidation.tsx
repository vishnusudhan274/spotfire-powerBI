import React, { useEffect, useMemo, useState } from 'react';
import { RunOraclePanel } from '../runOracle';
import {
  Download,
  ArrowLeft,
  Search,
  Eye,
  Check,
  X,
  HelpCircle,
  AlertOctagon,
  Upload,
  FileJson,
} from 'lucide-react';
import {
  getInventory,
  type BackendInventoryObject,
} from '../../api/migrationApi';

interface Stage5ParityValidationProps {
  projectId: string | null | undefined;
  applicationId: string | null | undefined;
  runId: string | null | undefined;
  snapshotId: string | null | undefined;
  onCompleteStage: () => void;
  onNextStage: () => void;
  onNavigateStage?: (stage: number) => void;
}

interface ValidationMetric {
  id: string;
  runId: string;
  metricName: string;
  category: string;
  sliceContext: string;
  sourceValue: string;
  targetValue: string;
  absoluteDiff: number;
  relativeDiffPct: number;
  tolerancePct: number;
  status: 'PASS' | 'FAIL' | 'INCONCLUSIVE' | 'BLOCKED';
  evidenceId: string;
  notes?: string | null;
  oracleValue?: string | null;
  classification?: string | null;
  reason?: string | null;
  /** INTEGRITY = data completeness (row counts, exact); KPI = business values (need an approved oracle to PASS). */
  check?: 'INTEGRITY' | 'KPI';
  oracleVersion?: number | null;
  /** The approved oracle changed after this result was compared. */
  stale?: boolean;
  /** The total of this calculation does not fail while some of its slices do. */
  compensating?: boolean;
}

interface CheckSummary {
  total: number;
  PASS: number;
  FAIL: number;
  INCONCLUSIVE: number;
  BLOCKED: number;
}

interface ValidationResponse {
  runId: string | null;
  projectId: string;
  applicationId: string;
  totalMetrics: number;
  passRatePct: number;
  summary: {
    PASS: number;
    FAIL: number;
    INCONCLUSIVE: number;
    BLOCKED: number;
  };
  summaryByCheck?: { INTEGRITY: CheckSummary; KPI: CheckSummary };
  currentOracleVersion?: number | null;
  staleCount?: number;
  metrics: ValidationMetric[];
}

interface OracleRow {
  kpiId: string;
  metric: string;
  owner: string;
  businessFormula: string;
  effectiveFrom: string;
  effectiveTo: string;
  grain: string;
  filterPolicy: string;
  unit: string;
  blankPolicy: string;
  roundingPolicy: string;
  provenance: string;
  approvalStatus: string;
  referenceScenario: string;
  slice: string;
  expected: string;
  tolerancePct: number | null;
}

const API_BASE = '/api';

interface OracleExtractedMetric {
  /* Inventory item id: the backend matches the Oracle to a measure by this id. */
  inventoryId: string;
  canonicalObjectId: string;
  objectType: string;
  metricName: string;
  sourceContainer: string;
  expression: string;
  dependencies: string[];
  category: string;
  slice: string;
  /* Key of this entry in oracleDrafts: the object id, plus "::<slice>" for a slice entry. */
  draftKey: string;
  /* True for one slice value of a measure (e.g. Quality=Good); false for the item total. */
  isSlice: boolean;
}

/* One value the run compares, as listed by the backend (/oracle/targets). */
interface OracleTargetInfo {
  itemId: string;
  itemName: string;
  kind: string;
  slice: string;
  sliceValue: string | null;
  sliceCol: string | null;
  table?: string | null;
  expression?: string | null;
}

/*
 * Calculations (measure value) and tables (row count) can carry an Oracle
 * value. Visuals, scripts and parameters are excluded.
 */
const isCalculation = (type?: string | null) =>
  ['calculation', 'calculated column', 'calculated measure', 'table'].includes(
    String(type ?? '')
      .trim()
      .toLowerCase(),
  );

/*
 * Convert the REAL extracted inventory (from the uploaded DXP snapshot)
 * into the shape used by the Oracle template. Nothing is invented here:
 * fields the extractor did not report stay empty / 'Not reported'.
 */
const inventoryToOracleExtraction = (
  items: BackendInventoryObject[],
): OracleExtractedMetric[] =>
  items
    .filter((item) => isCalculation(item.type))
    .map((item) => ({
      inventoryId: item.id,
      canonicalObjectId: item.extractorObjectId?.trim() || item.id,
      objectType: item.type?.trim() || 'CALCULATION',
      metricName:
        item.name?.trim() ||
        item.extractorObjectId?.trim() ||
        'Unnamed object',
      sourceContainer:
        item.sourceContainer?.trim() ||
        item.sourceLocator?.trim() ||
        'Not reported',
      expression: item.expressionOrCode?.trim() || '',
      dependencies:
        item.upstreamDependencies ?? item.extractorUpstreamDependencies ?? [],
      category: item.subType?.trim() || 'Calculation',
      slice: 'Total',
      draftKey: item.extractorObjectId?.trim() || item.id,
      isSlice: false,
    }));

/*
 * One draft per extracted metric: what the business owner types into the
 * Business Oracle form. Everything is a string so inputs stay editable.
 */
interface OracleDraft {
  kpiId: string;
  owner: string;
  businessFormula: string;
  effectiveFrom: string;
  effectiveTo: string;
  grain: string;
  filterPolicy: string;
  unit: string;
  blankPolicy: string;
  roundingPolicy: string;
  approvalStatus: string;
  slice: string;
  expected: string;
  tolerancePct: string;
  /* Who produced the value: confirmed against Spotfire or typed by the reviewer. */
  provenance?: string;
}

const emptyDraft = (slice: string): OracleDraft => ({
  kpiId: '',
  owner: '',
  businessFormula: '',
  effectiveFrom: '',
  effectiveTo: '',
  grain: '',
  filterPolicy: '',
  unit: '',
  blankPolicy: '',
  roundingPolicy: '',
  approvalStatus: 'PENDING_APPROVAL',
  slice: slice || 'Total',
  expected: '',
  tolerancePct: '',
});

const buildOracleTemplate = (
  extracted: OracleExtractedMetric[],
  drafts: Record<string, OracleDraft> = {},
) => {
  return {
    format_version: '1.0',
    purpose:
      'Business owner input template generated from AssureBI source extraction. Extracted source metadata is context only. The business owner must complete the business definition and expected value, then obtain approval.',
    instructions: [
      'Review every extracted metric below; do not delete a required metric without an approved scope decision.',
      'Complete the blank business-definition fields for each definition.',
      'expected_value must come from the approved business definition/reference scenario; never copy the Spotfire observation automatically.',
      'tolerance_pct is the variance (in percent) the business accepts for this metric. Leave it blank to use the run default.',
      'Set approval_status to APPROVED only after the designated business approver has approved the definition.',
      'Unsupported or unclear source behavior must remain explicit and must not be guessed.',
      'Upload this same JSON file back into AssureBI after completion.',
    ],
    extracted_metrics: extracted.map((item) => ({
      canonical_object_id: item.canonicalObjectId,
      object_type: item.objectType,
      metric: item.metricName,
      source_container: item.sourceContainer,
      source_expression: item.expression,
      dependencies: item.dependencies,
      category: item.category,
      slice: item.slice,
    })),
    definitions: extracted.map((item) => {
      const draft = drafts[item.draftKey] ?? emptyDraft(item.slice);

      return {
        object_id: item.inventoryId,
        kpi_id: draft.kpiId,
        metric: item.metricName,
        owner: draft.owner,
        business_formula: draft.businessFormula,
        effective_from: draft.effectiveFrom,
        effective_to: draft.effectiveTo,
        grain: draft.grain,
        filter_policy: draft.filterPolicy,
        unit: draft.unit,
        blank_policy: draft.blankPolicy,
        rounding_policy: draft.roundingPolicy,
        provenance:
          draft.provenance ||
          `Extracted source object ${item.canonicalObjectId}; unverified until business approval.`,
        approval_status: draft.approvalStatus,
        reference_scenario: draft.slice || 'Total',
        slice: draft.slice || 'Total',
        tolerance_pct: draft.tolerancePct,
        expected_value: draft.expected,
      };
    }),
  };
};

const formatPercent = (value: number) => {
  if (!Number.isFinite(value)) return '0.0000%';
  return `${value >= 0 ? '+' : ''}${value.toFixed(4)}%`;
};

const formatTolerance = (value: number) => {
  if (!Number.isFinite(value)) return '±0.00%';
  return `±${value.toFixed(2)}%`;
};

const normalizeText = (value: string | null | undefined) =>
  String(value ?? '')
    .trim()
    .toLowerCase();

/*
 * Parity rows are named like "Calculation_1945 parity" and may have an empty
 * slice, while Oracle rows use the plain metric name and "Total".
 */
const normalizeMetricKey = (value: string | null | undefined) =>
  normalizeText(value).replace(/\s+parity$/, '');

const normalizeSliceKey = (value: string | null | undefined) => {
  const key = normalizeText(value);
  /* Parity rows say "Row count" / "Total (all rows)" / "Not executed"; Oracle rows say "Total". */
  return !key || ['row count', 'total (all rows)', 'not executed'].includes(key)
    ? 'total'
    : key;
};

const parseComparableNumber = (
  value: string | null | undefined,
): number | null => {
  if (value == null) return null;

  const raw = String(value).trim();
  if (!raw) return null;

  const match = raw.replace(/,/g, '').match(/-?\d+(?:\.\d+)?/);
  if (!match) return null;

  const number = Number(match[0]);
  if (!Number.isFinite(number)) return null;

  const upper = raw.toUpperCase();

  if (upper.includes('B')) return number * 1_000_000_000;
  if (upper.includes('M')) return number * 1_000_000;
  if (upper.includes('K')) return number * 1_000;

  return number;
};

const withinTolerance = (
  actual: number | null,
  expected: number | null,
  tolerancePct: number,
) => {
  if (actual == null || expected == null) return false;
  if (actual === expected) return true;

  const denominator = Math.abs(expected);

  if (denominator === 0) {
    return Math.abs(actual - expected) === 0;
  }

  return (Math.abs(actual - expected) / denominator) * 100 <= tolerancePct;
};

const toStringValue = (value: unknown) => (value == null ? '' : String(value));

const ORACLE_REQUIRED_FIELDS = [
  'kpi_id',
  'metric',
  'owner',
  'business_formula',
  'effective_from',
  'effective_to',
  'grain',
  'filter_policy',
  'unit',
  'blank_policy',
  'rounding_policy',
  'provenance',
  'approval_status',
  'reference_scenario',
  'slice',
  'expected_value',
] as const;

const parseOracleFile = (name: string, text: string): OracleRow[] => {
  const lower = name.toLowerCase();

  if (!lower.endsWith('.json')) {
    throw new Error(
      'Business Oracle accepts JSON only. Use the downloaded AssureBI Business Oracle template; Word, PDF and arbitrary CSV files are not accepted as Oracle input.',
    );
  }

  let parsed: any;

  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(
      'The selected file is not valid JSON. Download the AssureBI template and edit that JSON file.',
    );
  }

  if (
    !parsed ||
    typeof parsed !== 'object' ||
    Array.isArray(parsed) ||
    parsed.format_version !== '1.0'
  ) {
    throw new Error(
      'Invalid Business Oracle format. Use the downloaded AssureBI template with format_version "1.0".',
    );
  }

  const list = parsed.definitions;

  if (!Array.isArray(list) || list.length === 0) {
    throw new Error(
      'Business Oracle JSON must contain a non-empty "definitions" array.',
    );
  }

  return list.map((item: any, index: number) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      throw new Error(
        `Definition ${index + 1} must be a JSON object from the downloaded Oracle template.`,
      );
    }

    const missingFields = ORACLE_REQUIRED_FIELDS.filter(
      (field) => !(field in item),
    );

    if (missingFields.length > 0) {
      throw new Error(
        `Definition ${index + 1} is missing required template fields: ${missingFields.join(', ')}.`,
      );
    }

    const metric = toStringValue(item.metric ?? item.kpi_name ?? item.kpi);

    const expected = toStringValue(
      item.expected_value ?? item.expected ?? item.expectedValue,
    );

    if (!metric || !expected) {
      throw new Error(
        `Definition ${index + 1} is missing required fields: metric and expected_value.`,
      );
    }

    const toleranceRaw = item.tolerance_pct ?? item.tolerancePct;
    const tolerancePct =
      toleranceRaw === '' || toleranceRaw == null ? null : Number(toleranceRaw);

    if (tolerancePct != null && (!Number.isFinite(tolerancePct) || tolerancePct < 0)) {
      throw new Error(
        `Definition ${index + 1}: tolerance_pct must be a number of 0 or more.`,
      );
    }

    return {
      kpiId: toStringValue(item.kpi_id ?? item.kpiId),
      metric,
      owner: toStringValue(item.owner),
      businessFormula: toStringValue(
        item.business_formula ?? item.businessFormula,
      ),
      effectiveFrom: toStringValue(item.effective_from ?? item.effectiveFrom),
      effectiveTo: toStringValue(item.effective_to ?? item.effectiveTo),
      grain: toStringValue(item.grain),
      filterPolicy: toStringValue(item.filter_policy ?? item.filterPolicy),
      unit: toStringValue(item.unit),
      blankPolicy: toStringValue(item.blank_policy ?? item.blankPolicy),
      roundingPolicy: toStringValue(
        item.rounding_policy ?? item.roundingPolicy,
      ),
      provenance: toStringValue(item.provenance),
      approvalStatus: toStringValue(item.approval_status ?? item.approvalStatus),
      referenceScenario: toStringValue(
        item.reference_scenario ?? item.referenceScenario,
      ),
      slice: toStringValue(item.slice ?? item.sliceContext ?? 'Total'),
      expected,
      tolerancePct,
    };
  });
};

/*
 * Accepts what people type or paste from Excel: 1,250,000  $1.25M  12.5k  (3,200)  1 250 000.
 * Returns a plain number string, '' for blank, or null when it is not a number.
 */
const cleanOracleNumber = (raw: string): string | null => {
  let s = raw.trim();
  if (!s) return '';
  let neg = false;
  if (/^\(.*\)$/.test(s)) {
    neg = true;
    s = s.slice(1, -1);
  }
  s = s.replace(/[\s,$€£₹]/g, '');
  const m = s.match(/^(-?\d*\.?\d+)([kmb])?$/i);
  if (!m) return null;
  let n = parseFloat(m[1]);
  const mult = ({ k: 1e3, m: 1e6, b: 1e9 } as Record<string, number>)[(m[2] || '').toLowerCase()];
  if (mult) n *= mult;
  if (neg) n = -n;
  return String(Number(n.toPrecision(15)));
};

const oracleInputClass =
  'w-full px-2 py-1.5 text-[11px] border border-slate-300 rounded bg-white text-slate-800 focus:outline-none focus:border-[#0B6EBD]';

const OracleField: React.FC<{
  label: string;
  hint?: string;
  children: React.ReactNode;
}> = ({ label, hint, children }) => (
  <label className="block">
    <div className="text-[10px] font-semibold text-slate-700 mb-0.5">
      {label}
    </div>
    {children}
    {hint && <div className="text-[9px] text-slate-400 mt-0.5">{hint}</div>}
  </label>
);

const checkOf = (row: ValidationMetric): 'INTEGRITY' | 'KPI' =>
  row.check ?? (row.category === 'Table' ? 'INTEGRITY' : 'KPI');

/** Who has to act next, per backend classification. Shown beside the reason so a reviewer knows where to go. */
const NEXT_ACTION: Record<string, string> = {
  ROW_COUNT_MISMATCH: 'Migration engineer: the data load is incomplete. Check the source export and the Power Query.',
  MIGRATION_DEFECT: 'Migration engineer: Spotfire matches the approved value, Power BI does not. Fix the target measure.',
  LEGACY_DEFECT_COPIED: 'Business owner: both systems agree but differ from the approved value. Decide to correct or keep the legacy logic.',
  POSSIBLE_SOURCE_DEFECT: 'Business owner: Power BI matches the approved value but Spotfire does not. Confirm the source is wrong.',
  NEEDS_BUSINESS_REVIEW: 'Business owner: Spotfire, Power BI and the oracle all differ. Review the definition.',
  PARITY_MATCH_UNVERIFIED: 'Business owner: enter and approve an oracle value so this can PASS.',
  PARITY_MISMATCH: 'Migration engineer: Spotfire and Power BI differ and there is no approved value. Investigate, then add an oracle value.',
  DEFAULT_TOLERANCE_NOT_APPROVED: 'KPI owner: approve an allowed variance for this metric.',
  ORACLE_MISSING: 'Business owner: no approved oracle value exists for this result.',
  TARGET_LOGIC_MISSING: 'Migration engineer: this calculation has no Power BI translation yet.',
  EXECUTION_ERROR: 'Migration engineer: the query did not run in Power BI Desktop. Check the agent log.',
  RESULT_MISSING: 'Migration engineer: a value is missing on one side. Re-run the Desktop agent.',
  GRAIN_VIOLATION: 'Migration engineer: duplicate or blank keys. Check the grain of this table.',
  ROW_MISSING: 'Migration engineer: a slice exists on one side only. Check blank or renamed values.',
};

const nextActionFor = (classification: string | null | undefined, status: string): string | null => {
  if (status === 'PASS') return null;
  return (classification && NEXT_ACTION[classification]) || null;
};

/** Spreadsheet programs run cells that start with = + - @ as formulas; prefix them so exported text stays text. */
const csvSafe = (value: unknown): string => {
  const text = String(value ?? '');
  return /^[=+\-@\t\r]/.test(text) && !/^-?\d+(\.\d+)?$/.test(text) ? `'${text}` : text;
};

/* No red / green: the mark and the word carry the result. */
const statusClasses: Record<string, string> = {
  PASS: 'bg-white text-slate-700 border-slate-300',
  FAIL: 'bg-white text-slate-900 border-slate-900',
  BLOCKED: 'bg-white text-slate-500 border-slate-300',
  INCONCLUSIVE: 'bg-white text-slate-600 border-slate-300',
};

/* The difference in plain numbers, e.g. "Differs by 2 (1.3%)". */
const differsText = (row: ValidationMetric) => {
  const abs = Math.abs(row.absoluteDiff);
  const rel = Math.abs(row.relativeDiffPct);
  if (!Number.isFinite(abs) || abs === 0) return 'Does not match';
  const pct = Number.isFinite(rel) ? ` (${rel.toLocaleString(undefined, { maximumFractionDigits: 2 })}%)` : '';
  return `Differs by ${abs.toLocaleString(undefined, { maximumFractionDigits: 4 })}${pct}`;
};

const statusIcon = (status: string) => {
  if (status === 'PASS') {
    return <Check className="w-3 h-3 stroke-[3]" />;
  }

  if (status === 'FAIL') {
    return <X className="w-3 h-3 stroke-[3]" />;
  }

  if (status === 'BLOCKED') {
    return <AlertOctagon className="w-3 h-3" />;
  }

  return <HelpCircle className="w-3 h-3" />;
};

export const Stage5ParityValidation: React.FC<Stage5ParityValidationProps> = ({
  projectId,
  applicationId,
  runId,
  snapshotId,
  onNextStage,
  onNavigateStage,
}) => {
  const [activeStatus, setActiveStatus] = useState('ALL');

  const [activeCheck, setActiveCheck] = useState('ALL');

  const [searchQuery, setSearchQuery] = useState('');

  const [selectedTrace, setSelectedTrace] = useState<ValidationMetric | null>(
    null,
  );

  const [showOracle, setShowOracle] = useState(false);

  /* Bumped after the Oracle is saved so the parity table is reloaded. */
  const [reloadKey, setReloadKey] = useState(0);

  const [oracleSaving, setOracleSaving] = useState(false);

  const [oracleNote, setOracleNote] = useState<string | null>(null);

  const [oracleFileName, setOracleFileName] = useState('');

  const [oracleRows, setOracleRows] = useState<OracleRow[]>([]);

  const [oracleError, setOracleError] = useState<string | null>(null);

  /* Entered once for the whole sheet instead of once per metric. */
  const [sharedTol, setSharedTol] = useState('');
  const [sharedOwner, setSharedOwner] = useState('');
  const [sharedApproved, setSharedApproved] = useState(true);
  const [onlyTotals, setOnlyTotals] = useState(true);
  const [oracleMode, setOracleMode] = useState<Record<string, 'ok' | 'typed'>>({});
  const [oracleEdit, setOracleEdit] = useState<Record<string, { draft: string; error: string }>>({});
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState('');

  const [data, setData] = useState<ValidationResponse | null>(null);

  const [loading, setLoading] = useState(true);

  const [error, setError] = useState<string | null>(null);

  /*
   * Real metrics extracted from the uploaded DXP snapshot.
   * These feed the Business Oracle template and the extracted-metrics table.
   */
  const [extractedMetrics, setExtractedMetrics] = useState<
    OracleExtractedMetric[]
  >([]);

  const [extractedLoading, setExtractedLoading] = useState(false);

  const [extractedError, setExtractedError] = useState<string | null>(null);

  /* Every item + slice the run compares (from the backend), so each one can get an Oracle value. */
  const [sliceTargets, setSliceTargets] = useState<OracleTargetInfo[]>([]);

  /* What the business owner has typed into the Oracle form, per metric. */
  const [oracleDrafts, setOracleDrafts] = useState<Record<string, OracleDraft>>(
    {},
  );

  /* A new snapshot means a different workbook: drop any previous Oracle. */
  useEffect(() => {
    setOracleDrafts({});
    setOracleRows([]);
    setOracleFileName('');
    setOracleError(null);
  }, [snapshotId]);

  useEffect(() => {
    let cancelled = false;

    const loadValidation = async (silent = false) => {
      if (!projectId || !applicationId || !runId) {
        setData(null);
        setLoading(false);
        setError(null);
        return;
      }

      try {
        if (!silent) {
          setLoading(true);
          setError(null);
        }

        const response = await fetch(
          `${API_BASE}/v1/projects/${projectId}/apps/${applicationId}/validation?run_id=${encodeURIComponent(runId)}`,
          {
            headers: {
              'x-user-role': 'admin',
              'x-user-name': 'Lakshna',
            },
          },
        );

        if (!response.ok) {
          throw new Error(`Validation API returned HTTP ${response.status}`);
        }

        const result: ValidationResponse = await response.json();

        if (!cancelled) {
          setData((previous) =>
            previous && JSON.stringify(previous) === JSON.stringify(result)
              ? previous
              : result,
          );
          setError(null);
        }
      } catch (err) {
        if (!cancelled && !silent) {
          setData(null);
          setError(
            err instanceof Error
              ? err.message
              : 'Unable to load validation results.',
          );
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };

    void loadValidation();

    /*
     * The comparison runs in the background (after Refresh, after an Oracle save, after the
     * Desktop agent uploads), so keep looking for new results instead of needing a page reload.
     */
    const timer = window.setInterval(() => void loadValidation(true), 5000);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [projectId, applicationId, runId, reloadKey]);

  /*
   * Load the extracted calculations for the current snapshot.
   * Independent of runId: the Oracle describes the uploaded workbook.
   */
  useEffect(() => {
    let cancelled = false;

    if (!projectId || !applicationId || !snapshotId) {
      setExtractedMetrics([]);
      setExtractedError(null);
      setExtractedLoading(false);
      return;
    }

    const loadExtractedMetrics = async () => {
      try {
        setExtractedLoading(true);
        setExtractedError(null);

        const items = await getInventory(projectId, applicationId, snapshotId);

        if (!cancelled) {
          setExtractedMetrics(inventoryToOracleExtraction(items));
        }
      } catch (err) {
        if (!cancelled) {
          setExtractedMetrics([]);
          setExtractedError(
            err instanceof Error
              ? err.message
              : 'Unable to load extracted metrics.',
          );
        }
      } finally {
        if (!cancelled) {
          setExtractedLoading(false);
        }
      }
    };

    void loadExtractedMetrics();

    return () => {
      cancelled = true;
    };
  }, [projectId, applicationId, snapshotId]);

  /*
   * The parity table has one row per slice value (Quality=Good, Rock Type=...), not just one per
   * calculation. Ask the backend which ones this run compares so the Oracle form can list them all.
   */
  useEffect(() => {
    let cancelled = false;

    if (!projectId || !applicationId || !snapshotId || !runId) {
      setSliceTargets([]);
      return;
    }

    (async () => {
      try {
        const response = await fetch(
          `${API_BASE}/v1/projects/${encodeURIComponent(projectId)}/apps/${encodeURIComponent(
            applicationId,
          )}/oracle/targets?snapshot_id=${encodeURIComponent(snapshotId)}&run_id=${encodeURIComponent(runId)}`,
          { headers: { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' } },
        );
        if (!response.ok) return;
        const body = await response.json();
        if (!cancelled && Array.isArray(body?.targets)) {
          setSliceTargets(body.targets as OracleTargetInfo[]);
        }
      } catch {
        /* the form falls back to the totals only */
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [projectId, applicationId, snapshotId, runId, reloadKey]);

  /*
   * Everything the Oracle form asks for: each extracted item's total, followed by one entry for
   * every slice value the parity table compares for that item.
   */
  const oracleTargets = useMemo<OracleExtractedMetric[]>(() => {
    const out: OracleExtractedMetric[] = [];
    const inventoryIds = new Set(extractedMetrics.map((m) => m.inventoryId));

    for (const item of extractedMetrics) {
      out.push(item);

      for (const target of sliceTargets) {
        if (target.itemId !== item.inventoryId || target.sliceValue == null) {
          continue;
        }

        out.push({
          ...item,
          slice: target.slice,
          draftKey: `${item.canonicalObjectId}::${target.slice}`,
          isSlice: true,
        });
      }
    }

    /*
     * Measures the platform derives itself (e.g. "Average Depth (km)" from a numeric column) are
     * compared in the parity table but are not in the Spotfire inventory. Add their totals and
     * slices too; the backend matches them by the same item id.
     */
    for (const target of sliceTargets) {
      if (inventoryIds.has(target.itemId)) continue;

      out.push({
        inventoryId: target.itemId,
        canonicalObjectId: target.itemId,
        objectType: 'CALCULATION',
        metricName: target.itemName,
        sourceContainer: target.table || 'Not reported',
        expression:
          target.expression ||
          'Measure derived automatically from a numeric column of this table',
        dependencies: [],
        category: 'Derived measure',
        slice: target.slice,
        draftKey:
          target.sliceValue == null
            ? target.itemId
            : `${target.itemId}::${target.slice}`,
        isSlice: target.sliceValue != null,
      });
    }

    return out;
  }, [extractedMetrics, sliceTargets]);

  /*
   * Reload what was saved earlier, so opening the form shows the stored values and saving
   * again does not silently drop the metrics that were already entered.
   */
  useEffect(() => {
    if (!projectId || !applicationId || !snapshotId || oracleTargets.length === 0) return;
    let cancelled = false;

    (async () => {
      try {
        const response = await fetch(
          `${API_BASE}/v1/projects/${encodeURIComponent(projectId)}/apps/${encodeURIComponent(
            applicationId,
          )}/oracle?snapshot_id=${encodeURIComponent(snapshotId)}`,
          { headers: { 'x-user-role': 'admin', 'x-user-name': 'Lakshna' } },
        );
        if (!response.ok) return;
        const saved = await response.json();
        if (cancelled || !saved?.present || !Array.isArray(saved.definitions)) return;

        const restored: Record<string, OracleDraft> = {};
        for (const def of saved.definitions as Record<string, string>[]) {
          const defSlice = normalizeSliceKey(def.slice);
          const item = oracleTargets.find(
            (m) =>
              (m.inventoryId === def.object_id || m.metricName === def.metric) &&
              normalizeSliceKey(m.slice) === defSlice,
          );
          if (!item) continue;
          restored[item.draftKey] = {
            kpiId: def.kpi_id ?? '',
            owner: def.owner ?? '',
            businessFormula: def.business_formula ?? '',
            effectiveFrom: def.effective_from ?? '',
            effectiveTo: def.effective_to ?? '',
            grain: def.grain ?? '',
            filterPolicy: def.filter_policy ?? '',
            unit: def.unit ?? '',
            blankPolicy: def.blank_policy ?? '',
            roundingPolicy: def.rounding_policy ?? '',
            approvalStatus: def.approval_status ?? 'PENDING_APPROVAL',
            slice: def.slice || 'Total',
            expected: String(def.expected_value ?? ''),
            tolerancePct: String(def.tolerance_pct ?? ''),
            provenance: def.provenance ?? '',
          };
        }
        const savedVals = Object.values(restored);
        setSharedTol((p) => p || (savedVals.find((v) => v.tolerancePct)?.tolerancePct ?? ''));
        setSharedOwner((p) => p || (savedVals.find((v) => v.owner)?.owner ?? ''));
        const withValue = savedVals.filter((v) => v.expected);
        if (withValue.length) setSharedApproved(withValue.every((v) => v.approvalStatus === 'APPROVED'));
        /* Anything typed in this session wins over what was stored. */
        setOracleDrafts((previous) => ({ ...restored, ...previous }));
      } catch {
        /* the form simply starts empty */
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [projectId, applicationId, snapshotId, oracleTargets, reloadKey]);

  const rows = data?.metrics ?? [];

  /* Row counts per check type, with how many of them pass (shown on the toggle). */
  const checkCounts = useMemo(() => {
    const out = {
      ALL: { total: rows.length, pass: 0 },
      KPI: { total: 0, pass: 0 },
      INTEGRITY: { total: 0, pass: 0 },
    };
    rows.forEach((row) => {
      const k = checkOf(row);
      out[k].total += 1;
      out.ALL.pass += row.status === 'PASS' ? 1 : 0;
      out[k].pass += row.status === 'PASS' ? 1 : 0;
    });
    return out;
  }, [rows]);

  const filteredRows = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();

    return rows.filter((row) => {
      if (activeStatus !== 'ALL' && row.status !== activeStatus) {
        return false;
      }

      if (activeCheck !== 'ALL' && checkOf(row) !== activeCheck) {
        return false;
      }

      if (
        query &&
        !row.metricName.toLowerCase().includes(query) &&
        !row.sliceContext.toLowerCase().includes(query)
      ) {
        return false;
      }

      return true;
    });
  }, [rows, activeStatus, activeCheck, searchQuery]);

  const getOracleContext = (row: ValidationMetric) => {
    const uploaded = oracleRows.find(
      (oracle) =>
        normalizeMetricKey(oracle.metric) === normalizeMetricKey(row.metricName) &&
        normalizeSliceKey(oracle.slice) === normalizeSliceKey(row.sliceContext),
    );

    const oracleValue = row.oracleValue ?? uploaded?.expected ?? null;

    const sourceNumber = parseComparableNumber(row.sourceValue);

    const targetNumber = parseComparableNumber(row.targetValue);

    const oracleNumber = parseComparableNumber(oracleValue);

    const tolerance = uploaded?.tolerancePct ?? (Number(row.tolerancePct) || 0);

    const sourceMatches = withinTolerance(sourceNumber, oracleNumber, tolerance);

    const targetMatches = withinTolerance(targetNumber, oracleNumber, tolerance);

    const sourceTargetMatches = withinTolerance(
      sourceNumber,
      targetNumber,
      tolerance,
    );

    let classification = row.classification ?? null;

    let reason = row.reason ?? row.notes ?? '';

    /* The backend decides the classification. The browser derives one only for a result that has none. */
    if (!row.classification && oracleValue != null && oracleValue !== '') {
      if (
        sourceNumber == null ||
        targetNumber == null ||
        oracleNumber == null
      ) {
        classification = 'NOT_COMPARABLE';

        reason =
          'An Oracle value is recorded, but the Spotfire and/or Power BI value was not measured as a number in this run, so no comparison is possible yet.';
      } else if (sourceMatches && targetMatches) {
        classification = classification ?? 'MATCH';

        reason = 'Spotfire and Power BI both match the approved Oracle value.';
      } else if (!sourceMatches && targetMatches) {
        classification = 'POSSIBLE_SOURCE_CORRECTION';

        reason =
          'Source is a defect: Spotfire differs from the approved Oracle, while Power BI matches the Oracle. Business owner confirmation is required.';
      } else if (sourceMatches && !targetMatches) {
        classification = 'MIGRATION_DEFECT';

        reason =
          'Migration defect: Spotfire matches the approved Oracle, while Power BI differs from the Oracle.';
      } else if (sourceTargetMatches && !sourceMatches) {
        classification = 'LEGACY_DEFECT_COPIED';

        reason =
          'Legacy defect copied forward: Spotfire and Power BI agree, but both differ from the approved Oracle.';
      } else {
        classification = classification ?? 'UNCLASSIFIED';

        reason =
          'Spotfire and Power BI both differ from the Oracle; business review is required.';
      }
    }

    return {
      uploaded,
      oracleValue,
      classification,
      reason,
      tolerance,
    };
  };

  const handleExportCsv = () => {
    if (!data) return;

    const csvRows = [
      [
        'Metric',
        'Slice',
        'Category',
        'Spotfire',
        'Oracle',
        'Power BI',
        'Variance',
        'Classification',
        'Reason',
        'Next action',
        'Tolerance',
        'Status',
        'Check',
        'Oracle version',
        'Stale',
        'Possible compensating error',
        'Evidence',
      ],
      ...rows.map((row) => {
        const oracle = getOracleContext(row);

        return [
          row.metricName,
          row.sliceContext,
          row.category,
          row.sourceValue,
          oracle.oracleValue ?? '',
          row.targetValue,
          formatPercent(row.relativeDiffPct),
          oracle.classification ?? 'UNCLASSIFIED',
          oracle.reason,
          nextActionFor(oracle.classification, row.status) ?? '',
          formatTolerance(oracle.tolerance),
          row.status,
          checkOf(row),
          row.oracleVersion ?? '',
          row.stale ? 'YES' : '',
          row.compensating ? 'YES' : '',
          row.evidenceId,
        ];
      }),
    ];

    const csvContent = csvRows
      .map((line) =>
        line
          .map((value) => `"${csvSafe(value).replace(/"/g, '""')}"`)
          .join(','),
      )
      .join('\n');

    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });

    const url = URL.createObjectURL(blob);

    const link = document.createElement('a');

    link.href = url;
    link.download = `metric-parity-${data.runId ?? 'run'}.csv`;

    document.body.appendChild(link);
    link.click();

    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const downloadOracleTemplate = () => {
    if (oracleTargets.length === 0) {
      setOracleError(
        'No extracted metrics are available for this snapshot, so a template cannot be generated.',
      );
      return;
    }

    const template = buildOracleTemplate(oracleTargets, oracleDrafts);

    setOracleError(null);

    const blob = new Blob([JSON.stringify(template, null, 2)], {
      type: 'application/json;charset=utf-8;',
    });

    const url = URL.createObjectURL(blob);

    const link = document.createElement('a');

    link.href = url;

    link.download = `assurebi-business-oracle-template-${
      data?.runId ?? snapshotId ?? 'run'
    }.json`;

    document.body.appendChild(link);
    link.click();

    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const getDraft = (item: OracleExtractedMetric): OracleDraft =>
    oracleDrafts[item.draftKey] ?? emptyDraft(item.slice);

  const updateDraft = (
    item: OracleExtractedMetric,
    field: keyof OracleDraft,
    value: string,
  ) => {
    setOracleDrafts((previous) => ({
      ...previous,
      [item.draftKey]: {
        ...(previous[item.draftKey] ?? emptyDraft(item.slice)),
        [field]: value,
      },
    }));
  };

  const filledCount = oracleTargets.filter((item) =>
    (oracleDrafts[item.draftKey]?.expected ?? '').trim(),
  ).length;

  const pendingFilledCount = oracleTargets.filter((item) => {
    const d = oracleDrafts[item.draftKey];
    return d && d.expected.trim() && d.approvalStatus !== 'APPROVED';
  }).length;

  /* Marks every metric that already has an expected value as approved (one deliberate click). */
  const approveAllFilled = () => {
    setOracleDrafts((previous) => {
      const next = { ...previous };
      for (const item of oracleTargets) {
        const d = next[item.draftKey];
        if (d && d.expected.trim()) next[item.draftKey] = { ...d, approvalStatus: 'APPROVED' };
      }
      return next;
    });
  };

  /*
   * Turn the filled-in form into Oracle rows and use them immediately in
   * the parity table. Metrics without an expected value are skipped.
   */
  const handleApplyOracle = async () => {
    const built: OracleRow[] = [];

    /* The sheet-wide variance, owner and approval are applied to every entered row. */
    const effective: Record<string, OracleDraft> = {};
    for (const item of oracleTargets) {
      const d = oracleDrafts[item.draftKey];
      if (!d) continue;
      effective[item.draftKey] = {
        ...d,
        expected: d.expected.trim(),
        tolerancePct: sharedTol.trim() || d.tolerancePct,
        owner: sharedOwner.trim() || d.owner,
        approvalStatus: 'APPROVED',
        provenance:
          oracleMode[item.draftKey] === 'ok'
            ? `Confirmed by reviewer against the Spotfire value (${item.canonicalObjectId}).`
            : oracleMode[item.draftKey] === 'typed'
              ? `Entered by reviewer (${item.canonicalObjectId}).`
              : d.provenance,
      };
    }

    for (const item of oracleTargets) {
      const draft = effective[item.draftKey];

      if (!draft || !draft.expected) {
        continue;
      }

      const toleranceText = draft.tolerancePct.trim();
      let tolerancePct: number | null = null;

      if (toleranceText) {
        const parsedTolerance = Number(toleranceText);

        if (!Number.isFinite(parsedTolerance) || parsedTolerance < 0) {
          setOracleError(
            `Allowed variance for "${item.metricName}" must be a number of 0 or more.`,
          );
          return;
        }

        tolerancePct = parsedTolerance;
      }

      const cleaned = cleanOracleNumber(draft.expected);
      if (cleaned === null || cleaned === '') {
        setOracleError(`"${draft.expected}" (${item.metricName}) is not a number.`);
        return;
      }
      draft.expected = cleaned;

      built.push({
        kpiId: draft.kpiId,
        metric: item.metricName,
        owner: draft.owner,
        businessFormula: draft.businessFormula,
        effectiveFrom: draft.effectiveFrom,
        effectiveTo: draft.effectiveTo,
        grain: draft.grain,
        filterPolicy: draft.filterPolicy,
        unit: draft.unit,
        blankPolicy: draft.blankPolicy,
        roundingPolicy: draft.roundingPolicy,
        provenance: `Extracted source object ${item.canonicalObjectId}; entered via the Business Oracle form.`,
        approvalStatus: draft.approvalStatus,
        referenceScenario: draft.slice || 'Total',
        slice: draft.slice || 'Total',
        expected: draft.expected.trim(),
        tolerancePct,
      });
    }

    if (built.length === 0) {
      setOracleError('Enter an expected value for at least one metric.');
      return;
    }

    if (!projectId || !applicationId || !snapshotId) {
      setOracleError('No workbook snapshot is available, so the Oracle cannot be saved.');
      return;
    }

    /* Send only the metrics the person filled in; the backend rejects blank expected values. */
    const payload = buildOracleTemplate(
      oracleTargets.filter((item) => (effective[item.draftKey]?.expected ?? '').trim()),
      effective,
    );

    try {
      setOracleSaving(true);
      setOracleError(null);

      const query = new URLSearchParams({ snapshot_id: snapshotId });
      if (runId) query.set('run_id', runId);

      const response = await fetch(
        `${API_BASE}/v1/projects/${encodeURIComponent(projectId)}/apps/${encodeURIComponent(
          applicationId,
        )}/oracle?${query.toString()}`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'x-user-role': 'admin',
            'x-user-name': 'Lakshna',
          },
          body: JSON.stringify(payload),
        },
      );

      const body = await response.json().catch(() => ({}));

      if (!response.ok) {
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : `Saving the Oracle failed (HTTP ${response.status}).`,
        );
      }

      const parts: string[] = [`Oracle saved (version ${body.version ?? 1}).`];
      if (Array.isArray(body.matched)) {
        parts.push(`${body.matched.length} matched to a Power BI measure.`);
      }
      if (Array.isArray(body.unmatched) && body.unmatched.length > 0) {
        parts.push(
          `No measure exists for: ${body.unmatched.join(', ')} (for example a blocked calculation).`,
        );
      }
      if (Array.isArray(body.notApproved) && body.notApproved.length > 0) {
        parts.push(`Not approved, so ignored: ${body.notApproved.join(', ')}.`);
      }
      if (typeof body.selfApproved === 'number' && body.selfApproved > 0) {
        parts.push(
          `Warning: ${body.selfApproved} value(s) were approved by the same person who entered them. A separate business approver should confirm them.`,
        );
      }
      if (body.recompared) {
        parts.push('The run was compared again with the Oracle values.');
      } else if (body.note) {
        parts.push(String(body.note));
      }

      setOracleNote(parts.join(' '));
      setOracleRows(built);
      setShowOracle(false);
      setReloadKey((key) => key + 1);
    } catch (err) {
      setOracleError(
        err instanceof Error ? err.message : 'Saving the Oracle failed.',
      );
    } finally {
      setOracleSaving(false);
    }
  };

  const closeOracle = () => {
    setShowOracle(false);
    setOracleError(null);
  };

  const handleOracleFile = async (
    event: React.ChangeEvent<HTMLInputElement>,
  ) => {
    const file = event.target.files?.[0];

    if (!file) return;

    setOracleFileName(file.name);
    setOracleError(null);

    try {
      const parsed = parseOracleFile(file.name, await file.text());

      setOracleRows(parsed);

      setOracleDrafts((previous) => {
        const next = { ...previous };

        for (const row of parsed) {
          const match = oracleTargets.find(
            (metric) =>
              normalizeMetricKey(metric.metricName) ===
                normalizeMetricKey(row.metric) &&
              normalizeSliceKey(metric.slice) === normalizeSliceKey(row.slice),
          );

          if (match) {
            next[match.draftKey] = {
              kpiId: row.kpiId,
              owner: row.owner,
              businessFormula: row.businessFormula,
              effectiveFrom: row.effectiveFrom,
              effectiveTo: row.effectiveTo,
              grain: row.grain,
              filterPolicy: row.filterPolicy,
              unit: row.unit,
              blankPolicy: row.blankPolicy,
              roundingPolicy: row.roundingPolicy,
              approvalStatus: row.approvalStatus || 'PENDING_APPROVAL',
              slice: row.slice || 'Total',
              expected: row.expected,
              tolerancePct:
                row.tolerancePct == null ? '' : String(row.tolerancePct),
            };
          }
        }

        return next;
      });
    } catch (err) {
      setOracleRows([]);

      setOracleError(
        err instanceof Error
          ? err.message
          : 'Unable to read the Oracle JSON file.',
      );
    }
  };

  const summary = data?.summary ?? {
    PASS: 0,
    FAIL: 0,
    INCONCLUSIVE: 0,
    BLOCKED: 0,
  };

  return (
    <div className="space-y-4">
      {/* Stage-local header */}
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <button
            type="button"
            onClick={() =>
              onNavigateStage ? onNavigateStage(4) : onNextStage()
            }
            className="flex items-center gap-1 text-[11px] text-slate-500 hover:text-slate-900 mb-1"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Run Pipeline</span>
          </button>

          <div className="flex items-center gap-2 min-w-0">
            <h2 className="text-base font-bold text-slate-900 truncate">
              Metric Parity & Tolerance Comparison
            </h2>
          </div>

          <p className="text-[11px] text-slate-500 mt-0.5 truncate">
            Spotfire source vs Oracle vs Power BI target for the current
            migration run.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={handleExportCsv}
            disabled={!data || loading}
            className="flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded disabled:opacity-50"
          >
            <Download className="w-3.5 h-3.5" />
            Export CSV
          </button>
        </div>
      </div>

      {/* Compact KPI strip */}
      <div className="grid grid-cols-5 gap-2">
        {[
          [
            'TOTAL',
            data?.totalMetrics ?? 0,
            'text-slate-900 bg-white border-slate-200',
          ],
          [
            'PASS',
            summary.PASS,
            'text-slate-800 bg-white border-slate-200',
          ],
          ['FAIL', summary.FAIL, 'text-slate-900 bg-white border-slate-300'],
          [
            'BLOCKED',
            summary.BLOCKED,
            'text-slate-600 bg-white border-slate-200',
          ],
          [
            'INCONCLUSIVE',
            summary.INCONCLUSIVE,
            'text-slate-700 bg-white border-slate-200',
          ],
        ].map(([label, value, cls]) => (
          <div key={label} className={`rounded-md border px-3 py-2 ${cls}`}>
            <div className="text-[9px] font-bold uppercase tracking-wider opacity-80">
              {label}
            </div>

            <div className="text-lg font-bold tabular-nums leading-tight mt-0.5">
              {value}
            </div>
          </div>
        ))}
      </div>

      {(data?.staleCount ?? 0) > 0 && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-800">
          {data?.staleCount} result(s) were compared under a different oracle version
          (current version: {data?.currentOracleVersion ?? 'none'}). Saving the oracle or running Retest
          compares them again; certification stays pending until then.
        </div>
      )}

      {rows.some((r: ValidationMetric) => r.compensating) && (
        <div className="rounded-md border border-orange-200 bg-orange-50 px-3 py-2 text-[11px] text-orange-800">
          Some totals look correct while their slices fail. Differences may be cancelling out inside
          those totals, so do not rely on the total alone.
        </div>
      )}

      {oracleNote && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-[11px] text-emerald-800">
          {oracleNote}
        </div>
      )}

      {!runId && (
        <div className="rounded-md border border-slate-200 bg-white px-4 py-5 text-center">
          <div className="text-sm font-semibold text-slate-800">
            No active migration run
          </div>

          <div className="text-[11px] text-slate-500 mt-1">
            Start a new run in Stage 4. Previous run results are not shown for a
            new run.
          </div>
        </div>
      )}

      {runId && projectId && applicationId && (
        <RunOraclePanel
          ctx={{ projectId, applicationId, runId }}
          onChanged={() => setReloadKey((k) => k + 1)}
        />
      )}

      {/* Enhanced Trace */}
      {selectedTrace && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-2xl w-full max-h-[90vh] overflow-y-auto p-5">
            {/* Header */}
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div className="min-w-0">
                <h3 className="text-sm font-bold text-slate-900 truncate">
                  Parity Trace: {selectedTrace.metricName}
                </h3>

                <div className="flex items-center gap-2 mt-1">
                  <span
                    className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9px] font-bold border ${
                      statusClasses[selectedTrace.status]
                    }`}
                  >
                    {statusIcon(selectedTrace.status)}
                    {selectedTrace.status}
                  </span>

                  <span className="text-[10px] text-slate-500 font-mono">
                    Evidence: {selectedTrace.evidenceId}
                  </span>
                </div>
              </div>

              <button
                type="button"
                onClick={() => setSelectedTrace(null)}
                className="text-slate-400 hover:text-slate-600 shrink-0 ml-3"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {(() => {
              const oracle = getOracleContext(selectedTrace);

              const oracleValue = oracle.oracleValue;

              const sourceNumber = parseComparableNumber(
                selectedTrace.sourceValue,
              );

              const targetNumber = parseComparableNumber(
                selectedTrace.targetValue,
              );

              const oracleNumber = parseComparableNumber(oracleValue);

              const absoluteDifference =
                sourceNumber != null && targetNumber != null
                  ? Math.abs(targetNumber - sourceNumber)
                  : null;

              const sourceOracleDifference =
                sourceNumber != null && oracleNumber != null
                  ? Math.abs(sourceNumber - oracleNumber)
                  : null;

              const targetOracleDifference =
                targetNumber != null && oracleNumber != null
                  ? Math.abs(targetNumber - oracleNumber)
                  : null;

              const sourceMatchesOracle =
                oracleNumber != null
                  ? withinTolerance(
                      sourceNumber,
                      oracleNumber,
                      oracle.tolerance,
                    )
                  : null;

              const targetMatchesOracle =
                oracleNumber != null
                  ? withinTolerance(
                      targetNumber,
                      oracleNumber,
                      oracle.tolerance,
                    )
                  : null;

              return (
                <div className="py-4 space-y-3 text-[11px] text-slate-600">
                  {/* Assurance Result */}
                  <div className="rounded-md border border-slate-200 overflow-hidden">
                    <div className="px-3 py-2 bg-slate-50 border-b border-slate-200">
                      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-700">
                        Assurance Result
                      </div>
                    </div>

                    <div className="grid grid-cols-3 divide-x divide-slate-200">
                      <div className="p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Spotfire
                        </div>

                        <div className="mt-1 font-mono font-semibold text-slate-800 break-words">
                          {selectedTrace.sourceValue || 'Not measured'}
                        </div>
                      </div>

                      <div className="p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Business Oracle
                        </div>

                        <div className="mt-1 font-mono font-semibold text-slate-800 break-words">
                          {oracleValue || 'Not available'}
                        </div>
                      </div>

                      <div className="p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Power BI
                        </div>

                        <div className="mt-1 font-mono font-semibold text-slate-800 break-words">
                          {selectedTrace.targetValue || 'Not measured'}
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Comparison */}
                  <div className="rounded-md border border-slate-200 overflow-hidden">
                    <div className="px-3 py-2 bg-slate-50 border-b border-slate-200">
                      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-700">
                        Comparison
                      </div>
                    </div>

                    <div className="grid grid-cols-2 gap-px bg-slate-200">
                      <div className="bg-white p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Variance
                        </div>

                        <div
                          className={`mt-1 font-mono font-bold ${
                            selectedTrace.status === 'FAIL'
                              ? 'text-slate-900 font-semibold'
                              : selectedTrace.status === 'INCONCLUSIVE'
                                ? 'text-slate-700'
                                : selectedTrace.status === 'BLOCKED'
                                  ? 'text-slate-600'
                                  : 'text-slate-800'
                          }`}
                        >
                          {formatPercent(selectedTrace.relativeDiffPct)}
                        </div>
                      </div>

                      <div className="bg-white p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Allowed Tolerance
                        </div>

                        <div className="mt-1 font-mono font-semibold text-slate-800">
                          {formatTolerance(oracle.tolerance)}
                        </div>
                      </div>

                      <div className="bg-white p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Spotfire vs Oracle
                        </div>

                        <div
                          className={`mt-1 font-mono font-semibold ${
                            sourceMatchesOracle === true
                              ? 'text-slate-800'
                              : sourceMatchesOracle === false
                                ? 'text-slate-900 font-semibold'
                                : 'text-slate-500'
                          }`}
                        >
                          {oracleNumber == null
                            ? 'Not comparable'
                            : sourceMatchesOracle
                              ? 'MATCH'
                              : 'DIFFERS'}
                        </div>
                      </div>

                      <div className="bg-white p-3">
                        <div className="text-[9px] font-semibold uppercase text-slate-400">
                          Power BI vs Oracle
                        </div>

                        <div
                          className={`mt-1 font-mono font-semibold ${
                            targetMatchesOracle === true
                              ? 'text-slate-800'
                              : targetMatchesOracle === false
                                ? 'text-slate-900 font-semibold'
                                : 'text-slate-500'
                          }`}
                        >
                          {oracleNumber == null
                            ? 'Not comparable'
                            : targetMatchesOracle
                              ? 'MATCH'
                              : 'DIFFERS'}
                        </div>
                      </div>
                    </div>

                    {(absoluteDifference != null ||
                      sourceOracleDifference != null ||
                      targetOracleDifference != null) && (
                      <div className="px-3 py-2 border-t border-slate-200 bg-slate-50 text-[9px] font-mono text-slate-500">
                        {absoluteDifference != null && (
                          <div>
                            Spotfire → Power BI absolute difference:{' '}
                            {absoluteDifference}
                          </div>
                        )}

                        {sourceOracleDifference != null && (
                          <div>
                            Spotfire → Oracle absolute difference:{' '}
                            {sourceOracleDifference}
                          </div>
                        )}

                        {targetOracleDifference != null && (
                          <div>
                            Power BI → Oracle absolute difference:{' '}
                            {targetOracleDifference}
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Business Oracle */}
                  <div className="rounded-md border border-slate-200 overflow-hidden">
                    <div className="px-3 py-2 bg-slate-50 border-b border-slate-200">
                      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-700">
                        Business Oracle
                      </div>
                    </div>

                    {oracleValue ? (
                      <div className="grid grid-cols-2 gap-px bg-slate-200">
                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Expected Value
                          </div>

                          <div className="mt-1 font-mono font-semibold text-slate-800">
                            {oracleValue}
                          </div>
                        </div>

                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Approval Status
                          </div>

                          <div className="mt-1 font-semibold text-slate-800">
                            {oracle.uploaded?.approvalStatus || 'Not available'}
                          </div>
                        </div>

                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            KPI ID
                          </div>

                          <div className="mt-1 font-mono text-slate-800">
                            {oracle.uploaded?.kpiId || '—'}
                          </div>
                        </div>

                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Owner
                          </div>

                          <div className="mt-1 text-slate-800">
                            {oracle.uploaded?.owner || '—'}
                          </div>
                        </div>

                        <div className="bg-white p-3 col-span-2">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Business Formula
                          </div>

                          <div className="mt-1 font-mono text-slate-800 break-words">
                            {oracle.uploaded?.businessFormula || '—'}
                          </div>
                        </div>

                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Grain
                          </div>

                          <div className="mt-1 text-slate-800">
                            {oracle.uploaded?.grain || '—'}
                          </div>
                        </div>

                        <div className="bg-white p-3">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Slice
                          </div>

                          <div className="mt-1 font-mono text-slate-800">
                            {selectedTrace.sliceContext || 'Total'}
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="p-3 bg-amber-50/50">
                        <div className="font-semibold text-amber-800">
                          Business Oracle value not available
                        </div>

                        <div className="mt-1 text-[10px] text-amber-700 leading-relaxed">
                          No approved Oracle value is currently available for
                          this metric and slice. The assurance result therefore
                          cannot be treated as a business-approved parity
                          result.
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Source Evidence */}
                  <div className="rounded-md border border-slate-200 overflow-hidden">
                    <div className="px-3 py-2 bg-slate-50 border-b border-slate-200">
                      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-700">
                        Source Evidence
                      </div>
                    </div>

                    <div className="p-3 space-y-2">
                      <div className="grid grid-cols-2 gap-3">
                        <div>
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Metric
                          </div>

                          <div className="mt-1 font-semibold text-slate-800">
                            {selectedTrace.metricName}
                          </div>
                        </div>

                        <div>
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Category
                          </div>

                          <div className="mt-1 text-slate-800">
                            {selectedTrace.category || '—'}
                          </div>
                        </div>

                        <div>
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Slice
                          </div>

                          <div className="mt-1 font-mono text-slate-800">
                            {selectedTrace.sliceContext || 'Total'}
                          </div>
                        </div>

                        <div>
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Evidence ID
                          </div>

                          <div className="mt-1 font-mono text-[9px] text-slate-700 break-all">
                            {selectedTrace.evidenceId}
                          </div>
                        </div>
                      </div>

                      {selectedTrace.notes && (
                        <div className="pt-2 border-t border-slate-100">
                          <div className="text-[9px] font-semibold uppercase text-slate-400">
                            Notes
                          </div>

                          <div className="mt-1 text-slate-700 leading-relaxed">
                            {selectedTrace.notes}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Target Mapping */}
                  <div className="rounded-md border border-slate-200 overflow-hidden">
                    <div className="px-3 py-2 bg-slate-50 border-b border-slate-200">
                      <div className="text-[10px] font-bold uppercase tracking-wide text-slate-700">
                        Target Mapping
                      </div>
                    </div>

                    <div className="p-3">
                      <div className="text-[9px] font-semibold uppercase text-slate-400">
                        Power BI Target
                      </div>

                      <div className="mt-1 font-mono text-slate-800 break-words">
                        {selectedTrace.targetValue ||
                          'Mapping requires verification'}
                      </div>
                    </div>
                  </div>

                  {/* Classification */}
                  <div
                    className={`rounded-md border p-3 ${
                      oracle.classification === 'MIGRATION_DEFECT'
                        ? 'border-red-200 bg-red-50'
                        : oracle.classification === 'POSSIBLE_SOURCE_CORRECTION'
                          ? 'border-amber-200 bg-amber-50'
                          : oracle.classification === 'LEGACY_DEFECT_COPIED'
                            ? 'border-orange-200 bg-orange-50'
                            : oracle.classification === 'MATCH'
                              ? 'border-emerald-200 bg-emerald-50'
                              : 'border-slate-200 bg-slate-50'
                    }`}
                  >
                    <div className="text-[9px] font-semibold uppercase tracking-wide text-slate-500">
                      Classification
                    </div>

                    <div className="mt-1 font-bold text-slate-800">
                      {oracle.classification ?? 'UNCLASSIFIED'}
                    </div>

                    <div className="mt-1.5 leading-relaxed text-slate-600">
                      {oracle.reason ||
                        selectedTrace.notes ||
                        'No reason recorded.'}
                    </div>

                    {nextActionFor(oracle.classification, selectedTrace.status) && (
                      <div className="mt-2 pt-2 border-t border-slate-200 text-[10px] text-[#0B6EBD] leading-relaxed">
                        <span className="font-semibold">Next step: </span>
                        {nextActionFor(oracle.classification, selectedTrace.status)}
                      </div>
                    )}
                  </div>

                  {/* Original Backend Reason */}
                  {selectedTrace.reason &&
                    selectedTrace.reason !== oracle.reason && (
                      <div className="rounded-md border border-slate-200 bg-white p-3">
                        <div className="text-[9px] font-semibold uppercase tracking-wide text-slate-400">
                          Backend Assurance Reason
                        </div>

                        <div className="mt-1 text-[10px] text-slate-600 leading-relaxed">
                          {selectedTrace.reason}
                        </div>
                      </div>
                    )}

                  {/* Run / Evidence Footer */}
                  <div className="rounded-md bg-slate-100 p-3 font-mono text-[9px] text-slate-500">
                    <div>Run: {selectedTrace.runId}</div>

                    <div className="mt-1 break-all">
                      Evidence: {selectedTrace.evidenceId}
                    </div>
                  </div>
                </div>
              );
            })()}

            {/* Footer */}
            <div className="flex justify-end pt-3 mt-1 border-t border-slate-100">
              <button
                type="button"
                onClick={() => setSelectedTrace(null)}
                className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded"
              >
                Close Trace
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default Stage5ParityValidation;