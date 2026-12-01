import React from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Shield,
  FileSpreadsheet,
} from 'lucide-react';
import { GlobalView } from '../types/migration';

interface SidebarProps {
  currentView: GlobalView;
  onNavigateView: (view: GlobalView) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  currentWorkbookName?: string;
}

export const Sidebar: React.FC<SidebarProps> = ({
  currentView,
  onNavigateView,
  collapsed,
  onToggleCollapse,
  currentWorkbookName = 'FX Risk & Currency Exposure Cockpit',
}) => {
  return (
    <aside
      className={`fixed top-0 left-0 bottom-0 bg-[#07172E] text-slate-200 z-40 transition-all duration-200 flex flex-col border-r border-[#122543] select-none ${
        collapsed ? 'w-[72px]' : 'w-[260px]'
      }`}
      aria-label="Application Navigation"
    >
      {/* Brand Header */}
      <div className="h-14 px-4 flex items-center justify-between border-b border-[#122543] shrink-0">
        <div className="flex items-center gap-3 overflow-hidden">
          <div className="w-8 h-8 rounded-lg bg-[#0070D2] text-white flex items-center justify-center shrink-0 shadow-xs">
            <Shield className="w-4 h-4 fill-current text-white" />
          </div>
          {!collapsed && (
            <div className="flex flex-col min-w-0">
              <span className="font-bold text-white text-sm tracking-tight leading-none">
                Migration
              </span>
              <span className="text-[9px] font-semibold text-slate-400 tracking-wider uppercase mt-1">
                AI MIGRATION PLATFORM
              </span>
            </div>
          )}
        </div>
        <button
          onClick={onToggleCollapse}
          className="text-slate-400 hover:text-white p-1 rounded hover:bg-[#122543] transition-colors"
          title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
        </button>
      </div>

      {/* Navigation Scrollable Body */}
      <div className="flex-1 overflow-y-auto px-3 py-4 space-y-6">
        <nav className="space-y-1.5">
          {/* Migration Workbook button going to the stages workspace */}
          <div>
            <button
              onClick={() => onNavigateView('workspace')}
              title="Migration Workbook (Workspace Stages)"
              className={`w-full flex items-center gap-3 px-3 py-2.5 text-xs font-semibold rounded-lg transition-colors text-left cursor-pointer ${
                currentView === 'workspace'
                  ? 'bg-[#0070D2] text-white shadow-sm'
                  : 'text-slate-200 hover:bg-[#122543] hover:text-white'
              }`}
            >
              <FileSpreadsheet className="w-4 h-4 shrink-0" />
              {!collapsed && (
                <div className="min-w-0 flex-1">
                  <div className="truncate font-semibold">Migration Workbook</div>
                  <div className="text-[10px] text-blue-200 truncate mt-0.5 opacity-80">
                    {currentWorkbookName}
                  </div>
                </div>
              )}
            </button>
          </div>
        </nav>
      </div>

      {/* User Info Card matching bottom */}
      <div className="p-3 border-t border-[#122543] shrink-0 bg-[#051122] flex items-center gap-3">
        <div className="w-8 h-8 rounded-full bg-[#0070D2] text-white flex items-center justify-center font-bold text-xs shrink-0">
          AV
        </div>
        {!collapsed && (
          <div className="min-w-0">
            <div className="text-xs font-bold text-white truncate leading-tight">
              Dr. A. Vance
            </div>
            <div className="text-[10px] text-slate-400 truncate">
              Assurance Lead (Admin)
            </div>
          </div>
        )}
      </div>
    </aside>
  );
};