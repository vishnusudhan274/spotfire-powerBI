import React from 'react';
import { CheckCircle2, Circle, Loader2, XCircle, RotateCw } from 'lucide-react';
import { StageId } from '../types/migration';

interface PipelineBarProps {
  currentStage: StageId;
  completedStages: StageId[];
  isLocked: (stage: StageId) => boolean;
  onNavigateStage: (stage: StageId) => void | Promise<void>;
  runStatus: string;
  runId: string;
  onCancelRun?: () => void;
  onRestartRun?: () => void;
}

const STAGE_LABELS: Array<{ id: StageId; label: string }> = [
  { id: 1, label: 'Ingest' },
  { id: 2, label: 'Inventory' },
  { id: 3, label: 'Assessment' },
  { id: 4, label: 'Run Pipeline' },
  { id: 5, label: 'Metric Parity' },
  { id: 6, label: 'User Journeys' },
  { id: 7, label: 'Certification' },
];

const normalizeStatus = (value: string) =>
  String(value ?? '').trim().toUpperCase().replace(/[\s-]+/g, '_');

export const PipelineBar: React.FC<PipelineBarProps> = ({
  currentStage,
  completedStages,
  isLocked,
  onNavigateStage,
  runStatus,
  runId,
  onCancelRun,
  onRestartRun,
}) => {
  const status = normalizeStatus(runStatus);
  const canCancel =
    Boolean(runId) &&
    ['IN_RUN', 'RUNNING', 'PAUSED', 'IN_PROGRESS'].includes(status);

  const canStartNewRun = Boolean(runId);

  return (
    <div className="bg-white border-b border-[#E3E8EF] px-4 md:px-6 py-3 shadow-xs">
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-center gap-1 min-w-0 overflow-x-auto">
          {STAGE_LABELS.map((stage, index) => {
            const completed = Boolean(runId) && completedStages.includes(stage.id);
            const active = currentStage === stage.id;
            const locked = isLocked(stage.id);

            return (
              <React.Fragment key={stage.id}>
                <button
                  type="button"
                  disabled={locked}
                  onClick={() => {
                    void onNavigateStage(stage.id);
                  }}
                  title={locked ? `${stage.label} is locked` : `Go to ${stage.label}`}
                  className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-[11px] font-semibold whitespace-nowrap transition-colors ${
                    active
                      ? 'bg-[#0B1B33] text-white'
                      : completed
                        ? 'bg-emerald-50 text-emerald-700 hover:bg-emerald-100'
                        : locked
                          ? 'bg-slate-50 text-slate-300 cursor-not-allowed'
                          : 'bg-slate-50 text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  {completed ? (
                    <CheckCircle2 className="w-3.5 h-3.5" />
                  ) : active && canCancel ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Circle className="w-3.5 h-3.5" />
                  )}
                  {stage.id}. {stage.label}
                </button>

                {index < STAGE_LABELS.length - 1 && (
                  <span className="text-slate-300 text-xs">›</span>
                )}
              </React.Fragment>
            );
          })}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {canCancel && onCancelRun && (
            <button
              type="button"
              onClick={onCancelRun}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-semibold text-red-700 bg-red-50 border border-red-200 rounded-md hover:bg-red-100"
            >
              <XCircle className="w-3.5 h-3.5" />
              Cancel
            </button>
          )}

          {canStartNewRun && onRestartRun && (
            <button
              type="button"
              onClick={onRestartRun}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-semibold text-[#0B1B33] bg-white border border-slate-300 rounded-md hover:bg-slate-50"
            >
              <RotateCw className="w-3.5 h-3.5" />
              New Run
            </button>
          )}
        </div>
      </div>
    </div>
  );
};

export default PipelineBar;
