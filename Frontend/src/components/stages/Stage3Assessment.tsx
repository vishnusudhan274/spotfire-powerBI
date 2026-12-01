import React, { useEffect, useMemo, useState } from 'react';
import {
  Brain,
  X,
} from 'lucide-react';

import {
  getAssessment,
  type BackendAssessmentItem,
  type BackendAssessmentResponse,
} from '../../api/migrationApi';

interface Stage3AssessmentProps {
  projectId: string | null;
  applicationId: string | null;
  snapshotId: string | null;
  onCompleteStage: () => void;
  onNextStage: () => void;
}

interface AssessmentRow {
  id: string;
  name: string;
  subtext: string;
  type: string;
  risk: string;
  riskColor: string;
  confidence: string;
  ruleId: string;
  explanation: string;
  actionType: string;
  actionLabel: string;
  proposedRoute: string;
  isBlocker: boolean;
}

function normalizeRisk(
  item: BackendAssessmentItem,
): {
  risk: string;
  riskColor: string;
} {
  const classification = (
    item.classification ||
    item.riskLevel ||
    item.risk ||
    ''
  )
    .toUpperCase()
    .trim();

  if (
    classification === 'GREEN' ||
    classification === 'LOW' ||
    classification === 'LOW RISK'
  ) {
    return {
      risk: 'Low Risk',
      riskColor: 'bg-emerald-500 text-white',
    };
  }

  if (
    classification === 'AMBER' ||
    classification === 'MEDIUM' ||
    classification === 'MODERATE' ||
    classification === 'MODERATE RISK'
  ) {
    return {
      risk: 'Moderate Risk',
      riskColor: 'bg-[#E08A00] text-white',
    };
  }

  if (
    classification === 'RED' ||
    classification === 'HIGH' ||
    classification === 'CRITICAL' ||
    classification === 'HIGH RISK'
  ) {
    return {
      risk: 'High Risk',
      riskColor: 'bg-[#D93025] text-white',
    };
  }

  return {
    risk: classification
      ? classification.replace(/_/g, ' ')
      : 'Unknown Risk',
    riskColor: 'bg-slate-500 text-white',
  };
}

function getConfidence(
  item: BackendAssessmentItem,
): string {
  const value =
    item.confidencePct ??
    item.confidence ??
    null;

  if (typeof value !== 'number') {
    return '—';
  }

  return `${Math.round(value)}%`;
}

function getActionType(
  item: BackendAssessmentItem,
): string {
  const action = (
    item.actionType ||
    item.proposedAction ||
    ''
  ).toUpperCase();

  if (
    action.includes('AUTO') ||
    action.includes('TRANSPILE')
  ) {
    return 'auto';
  }

  if (
    action.includes('MANUAL') ||
    action.includes('REVIEW') ||
    action.includes('BLOCK')
  ) {
    return 'manual';
  }

  if (item.isBlocker) {
    return 'manual';
  }

  return 'manual';
}

function getActionLabel(
  item: BackendAssessmentItem,
): string {
  const action = (
    item.actionLabel ||
    item.proposedAction ||
    ''
  ).trim();

  if (action) {
    return action;
  }

  if (getActionType(item) === 'auto') {
    return 'AUTO_TRANSPILE';
  }

  return 'Review Logic';
}

function mapAssessmentItem(
  item: BackendAssessmentItem,
  index: number,
): AssessmentRow {
  const riskInfo = normalizeRisk(item);

  const id =
    item.objectId ||
    item.id ||
    `assessment-${index}`;

  const name =
    item.objectName ||
    item.name ||
    'Unnamed object';

  const type =
    item.objectType ||
    item.type ||
    'object';

  const ruleId =
    item.ruleId ||
    item.matchedRule ||
    'unmatched-rule';

  const explanation =
    item.explanation ||
    item.reason ||
    item.blockerDetails ||
    item.notes ||
    'No assessment explanation was returned by the backend.';

  return {
    id,
    name,
    subtext:
      item.objectId ||
      item.id ||
      'backend assessment object',
    type: type.toLowerCase(),
    risk: riskInfo.risk,
    riskColor: riskInfo.riskColor,
    confidence: getConfidence(item),
    ruleId,
    explanation,
    actionType: getActionType(item),
    actionLabel: getActionLabel(item),
    proposedRoute:
      item.proposedRoute ||
      item.powerBiEquivalent ||
      'No proposed Power BI route returned.',
    isBlocker: Boolean(item.isBlocker),
  };
}

export const Stage3Assessment: React.FC<
  Stage3AssessmentProps
> = ({
  projectId,
  applicationId,
  snapshotId,
  onCompleteStage,
  onNextStage,
}) => {
  const [selectedReviewItem, setSelectedReviewItem] =
    useState<AssessmentRow | null>(null);

  const [assessment, setAssessment] =
    useState<BackendAssessmentResponse | null>(null);

  const [loading, setLoading] =
    useState<boolean>(false);

  const [error, setError] =
    useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    if (
      !projectId ||
      !applicationId ||
      !snapshotId
    ) {
      setAssessment(null);
      setError(null);
      setLoading(false);
      setSelectedReviewItem(null);
      return;
    }

    const loadAssessment = async () => {
      try {
        setLoading(true);
        setError(null);
        setAssessment(null);
        setSelectedReviewItem(null);

        const data = await getAssessment(
          projectId,
          applicationId,
          snapshotId,
        );

        if (!cancelled) {
          setAssessment(data);
        }
      } catch (err) {
        if (!cancelled) {
          setAssessment(null);

          setError(
            err instanceof Error
              ? err.message
              : 'Unable to load assessment from backend.',
          );
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };

    void loadAssessment();

    return () => {
      cancelled = true;
    };
  }, [
    projectId,
    applicationId,
    snapshotId,
  ]);

  const assessmentRows = useMemo(() => {
    if (!assessment) {
      return [];
    }

    return assessment.assessments.map(
      (item, index) =>
        mapAssessmentItem(item, index),
    );
  }, [assessment]);

  const totalObjects =
    assessment?.totalObjects ??
    assessmentRows.length;

  const greenCount =
    assessment?.categoryCounts?.GREEN ?? 0;

  const amberCount =
    assessment?.categoryCounts?.AMBER ?? 0;

  const redCount =
    assessment?.categoryCounts?.RED ?? 0;

  const handleProceed = () => {
    if (
      !projectId ||
      !applicationId ||
      !snapshotId ||
      assessmentRows.length === 0
    ) {
      return;
    }

    onCompleteStage();
    onNextStage();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 tracking-tight">
            Migration Assessment
          </h1>

          <p className="text-xs text-slate-500 mt-1">
            Project:{' '}
            <span className="font-semibold text-slate-700">
              {assessment?.projectId ||
                projectId ||
                'No active snapshot'}
            </span>{' '}
            | Application:{' '}
            <span className="font-semibold text-slate-700">
              {assessment?.applicationId ||
                applicationId ||
                'No active snapshot'}
            </span>
          </p>
        </div>

        <button
          disabled={
            !snapshotId ||
            assessmentRows.length === 0
          }
          onClick={() => {
            const firstReviewItem =
              assessmentRows.find(
                (row) =>
                  row.actionType === 'manual',
              ) || assessmentRows[0];

            if (firstReviewItem) {
              setSelectedReviewItem(
                firstReviewItem,
              );
            }
          }}
          className={`flex items-center gap-2 px-4 py-2 text-xs font-semibold rounded shadow-xs transition-colors shrink-0 ${
            !snapshotId ||
            assessmentRows.length === 0
              ? 'text-slate-400 bg-slate-100 border border-slate-200 cursor-not-allowed'
              : 'text-slate-700 bg-white hover:bg-slate-50 border border-slate-300'
          }`}
        >
          <Brain className="w-4 h-4 text-slate-700" />
          <span>Human Logic Review</span>
        </button>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            TOTAL OBJECTS
          </div>

          <div className="text-3xl font-bold text-slate-900 tabular-nums mt-2">
            {loading ? '—' : totalObjects}
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-emerald-500 shadow-xs">
          <div className="text-[11px] font-semibold text-emerald-700 uppercase tracking-wider">
            Low Risk
          </div>

          <div className="text-3xl font-bold text-emerald-600 tabular-nums mt-2">
            {loading ? '—' : greenCount}
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E08A00] shadow-xs">
          <div className="text-[11px] font-semibold text-[#E08A00] uppercase tracking-wider">
            Moderate Risk
          </div>

          <div className="text-3xl font-bold text-[#E08A00] tabular-nums mt-2">
            {loading ? '—' : amberCount}
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#D93025] shadow-xs">
          <div className="text-[11px] font-semibold text-[#D93025] uppercase tracking-wider">
            High Risk
          </div>

          <div className="text-3xl font-bold text-[#D93025] tabular-nums mt-2">
            {loading ? '—' : redCount}
          </div>
        </div>
      </div>

      <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50/80 border-b border-[#E3E8EF] text-slate-600 font-semibold select-none">
              <tr>
                <th className="py-3 px-4">
                  OBJECT NAME
                </th>

                <th className="py-3 px-4">
                  TYPE
                </th>

                <th className="py-3 px-4">
                  RISK
                </th>

                <th className="py-3 px-4">
                  CONFIDENCE
                </th>

                <th className="py-3 px-4">
                  MATCHED RULE & EXPLANATION
                </th>

                <th className="py-3 px-4 text-right">
                  ACTION
                </th>
              </tr>
            </thead>

            <tbody className="divide-y divide-[#E3E8EF]">
              {loading && (
                <tr>
                  <td
                    colSpan={6}
                    className="py-10 px-4 text-center text-slate-500"
                  >
                    Loading migration assessment...
                  </td>
                </tr>
              )}

              {!loading && !snapshotId && (
                <tr>
                  <td
                    colSpan={6}
                    className="py-10 px-4 text-center text-slate-500"
                  >
                    <div className="font-semibold text-slate-700">
                      No assessment available
                    </div>

                    <div className="text-[11px] mt-1">
                      Complete Stage 1 ingestion and
                      Stage 2 extraction first.
                    </div>
                  </td>
                </tr>
              )}

              {!loading &&
                snapshotId &&
                error && (
                  <tr>
                    <td
                      colSpan={6}
                      className="py-10 px-4 text-center text-[#D93025]"
                    >
                      {error}
                    </td>
                  </tr>
                )}

              {!loading &&
                snapshotId &&
                !error &&
                assessmentRows.length === 0 && (
                  <tr>
                    <td
                      colSpan={6}
                      className="py-10 px-4 text-center text-slate-500"
                    >
                      No assessment objects returned
                      by the backend.
                    </td>
                  </tr>
                )}

              {!loading &&
                snapshotId &&
                !error &&
                assessmentRows.map((row) => (
                  <tr
                    key={row.id}
                    className="hover:bg-slate-50/60 transition-colors"
                  >
                    <td className="py-3 px-4 max-w-[220px]" title={row.subtext}>
                      <div className="font-semibold text-slate-900 leading-snug">
                        {row.name}
                      </div>
                    </td>

                    <td className="py-3 px-4">
                      <span className="font-mono text-[11px] text-slate-600 bg-white border border-slate-300 px-2 py-0.5 rounded">
                        {row.type}
                      </span>
                    </td>

                    <td className="py-3 px-4">
                      <span
                        className={`inline-block px-2.5 py-0.5 rounded text-[11px] font-semibold ${row.riskColor}`}
                      >
                        {row.risk}
                      </span>
                    </td>

                    <td className="py-3 px-4 font-bold text-slate-800 tabular-nums">
                      {row.confidence}
                    </td>

                    <td className="py-3 px-4 max-w-lg">
                      <div className="font-mono text-[11px] font-semibold text-slate-800">
                        {row.ruleId}
                      </div>

                      <div className="text-[11px] text-slate-600 mt-0.5 leading-relaxed">
                        {row.explanation}
                      </div>
                    </td>

                    <td className="py-3 px-4 text-right">
                      {row.actionType === 'manual' ? (
                        <button
                          onClick={() =>
                            setSelectedReviewItem(
                              row,
                            )
                          }
                          className="px-3.5 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded shadow-xs transition-colors shrink-0"
                        >
                          {row.actionLabel}
                        </button>
                      ) : (
                        <span className="font-mono text-[10px] text-slate-400 font-semibold tracking-wider">
                          {row.actionLabel}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </div>

      {selectedReviewItem && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-xl w-full p-6 animate-in fade-in duration-150">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div>
                <span className="text-[10px] font-bold text-slate-400 uppercase tracking-wider">
                  Human Logic Review & Mapping Strategy
                </span>

                <h3 className="text-sm font-bold text-slate-900">
                  {selectedReviewItem.name}
                </h3>
              </div>

              <button
                onClick={() =>
                  setSelectedReviewItem(null)
                }
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="py-4 space-y-3 text-xs text-slate-600">
              <div className="p-3 bg-slate-50 border border-slate-200 rounded">
                <div className="font-semibold text-slate-800">
                  Rule: {selectedReviewItem.ruleId}
                </div>

                <div className="text-[11px] text-slate-600 mt-1">
                  {selectedReviewItem.explanation}
                </div>
              </div>

              <div>
                <label className="font-bold text-slate-800 block mb-1">
                  Proposed Target Power BI Translation:
                </label>

                <pre className="p-3 bg-slate-900 text-blue-300 font-mono text-[11px] rounded overflow-x-auto">
{selectedReviewItem.proposedRoute}
                </pre>
              </div>

              <div className="text-[11px] text-emerald-800 bg-emerald-50 p-2.5 rounded border border-emerald-200">
                Confidence rating:{' '}
                <strong>
                  {selectedReviewItem.confidence}
                </strong>
                .
              </div>
            </div>

            <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
              <button
                onClick={() =>
                  setSelectedReviewItem(null)
                }
                className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded shadow-xs"
              >
                Close Review
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};