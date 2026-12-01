import React from 'react';
import { GlobalView, StageId } from '../types/migration';
import { STAGES_CONFIG } from '../constants/stages';

interface TopHeaderProps {
  currentView: GlobalView;
  currentStage: StageId;
  projectName?: string;
  projectId?: string;
  workbookName?: string;
  onNavigateView: (view: GlobalView) => void;
  onNavigateStage?: (stage: StageId) => void;
  collapsed: boolean;
}

export const TopHeader: React.FC<TopHeaderProps> = ({
  currentView,
  currentStage,
  onNavigateView,
  collapsed,
}) => {
  const currentStageObj = STAGES_CONFIG.find((s) => s.id === currentStage);

  return (
    <header
      className={`h-14 bg-white border-b border-[#E3E8EF] fixed top-0 right-0 z-30 flex items-center justify-between px-6 transition-all duration-200 ${
        collapsed ? 'left-[72px]' : 'left-[260px]'
      }`}
    >
      {/* Breadcrumb Trail synced with current stage */}
      <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-xs font-medium text-slate-500 overflow-hidden">
        <button
          type="button"
          onClick={() => onNavigateView('projects')}
          className="hover:text-[#0070D2] transition-colors truncate focus-visible:ring-1 focus-visible:ring-[#0070D2] cursor-pointer"
        >
          Projects
        </button>

        {currentView === 'catalog' && (
          <>
            <span className="text-slate-300">/</span>
            <span className="text-[#0070D2] font-bold truncate">Catalog</span>
          </>
        )}

        {currentView === 'workspace' && currentStageObj && (
          <>
            <span className="text-slate-300">/</span>
            <span className="text-[#0070D2] font-bold truncate">
              {currentStageObj.name}
            </span>
          </>
        )}
      </nav>
    </header>
  );
};