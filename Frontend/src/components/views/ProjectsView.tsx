import React, { useEffect, useState } from 'react';
import {
  FolderKanban,
  ShieldAlert,
  Plus,
  ArrowRight,
  RotateCcw,
  AlertTriangle,
  X,
} from 'lucide-react';

import {
  BackendProject,
  getProjects,
} from '../../api/migrationApi';

interface ProjectsViewProps {
  projects: BackendProject[];
  loading: boolean;
  error: string | null;
  onReload: () => void;
  onOpenCatalog: (projectId: string) => void;
}

export const ProjectsView: React.FC<ProjectsViewProps> = ({
  projects,
  loading,
  error,
  onReload,
  onOpenCatalog,
}) => {
  const [showCreateModal, setShowCreateModal] =
    useState(false);

  const [newProjectName, setNewProjectName] =
    useState('');

  const [newProjectId, setNewProjectId] =
    useState('');

  /*
   * Project creation is intentionally kept as UI-only for now.
   *
   * There is no confirmed backend POST /projects contract in the
   * current implementation, so we do NOT pretend that a project
   * has been provisioned in PostgreSQL/Fabric.
   */
  const handleCreateProject = (
    e: React.FormEvent,
  ) => {
    e.preventDefault();

    if (!newProjectName.trim() || !newProjectId.trim()) {
      return;
    }

    setShowCreateModal(false);
    setNewProjectName('');
    setNewProjectId('');
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 bg-white p-6 rounded-lg border border-[#E3E8EF] shadow-xs">
        <div>
          <h1 className="text-xl font-bold text-slate-900 tracking-tight">
            Spotfire to Power BI Migration Projects
          </h1>

          <p className="text-xs text-slate-600 mt-1 max-w-3xl">
            Enterprise migration governance, cryptographic asset
            lineage, automated parity gates, and multi-tenant
            workspace administration across regulated business
            divisions.
          </p>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={onReload}
            className="text-xs font-semibold px-3 py-2 rounded-md border bg-white text-slate-700 border-slate-300 hover:bg-slate-50 transition-colors flex items-center gap-1.5"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            Refresh
          </button>

          <button
            type="button"
            onClick={() => setShowCreateModal(true)}
            className="px-4 py-2 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded-md shadow-xs flex items-center gap-1.5 transition-colors"
          >
            <Plus className="w-4 h-4" />
            <span>Create Project</span>
          </button>
        </div>
      </div>

      {/* Error */}
      {error && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4 flex items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <AlertTriangle className="w-5 h-5 text-[#D93025] shrink-0 mt-0.5" />

            <div>
              <h4 className="text-xs font-bold text-red-950 uppercase tracking-wide">
                Failed to load migration projects
              </h4>

              <p className="text-xs text-red-800 mt-1">
                {error}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onReload}
            className="text-xs font-semibold text-red-700 hover:bg-red-100 px-3 py-1.5 rounded border border-red-300 flex items-center gap-1.5 shrink-0"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            Retry
          </button>
        </div>
      )}

      {/* RBAC Info */}
      <div className="bg-blue-50/70 border border-blue-200 rounded-lg p-4 flex items-center gap-3 text-xs text-blue-900">
        <ShieldAlert className="w-5 h-5 text-[#0B6EBD] shrink-0" />

        <div className="leading-snug">
          <strong>Security Boundary Notice:</strong>{' '}
          Projects displayed below are loaded from the migration
          assurance backend.
        </div>
      </div>

      {/* Loading */}
      {loading && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-12 text-center">
          <div className="w-8 h-8 border-2 border-slate-300 border-t-[#0B6EBD] rounded-full animate-spin mx-auto" />

          <p className="text-xs text-slate-500 mt-3">
            Loading migration projects...
          </p>
        </div>
      )}

      {/* Empty */}
      {!loading &&
        !error &&
        projects.length === 0 && (
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-12 text-center max-w-lg mx-auto">
            <div className="w-12 h-12 rounded-full bg-slate-100 text-slate-400 flex items-center justify-center mx-auto mb-3">
              <FolderKanban className="w-6 h-6" />
            </div>

            <h3 className="text-base font-bold text-slate-900">
              No Migration Projects Found
            </h3>

            <p className="text-xs text-slate-500 mt-1">
              No projects are currently available from the
              migration assurance backend.
            </p>

            <button
              type="button"
              onClick={onReload}
              className="mt-4 px-4 py-2 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded-md transition-colors"
            >
              Reload Projects
            </button>
          </div>
        )}

      {/* Backend Projects */}
      {!loading &&
        !error &&
        projects.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            {projects.map((proj) => (
              <div
                key={proj.id}
                className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs hover:shadow-md transition-all flex flex-col justify-between p-5"
              >
                <div>
                  <div className="flex items-center justify-between mb-3">
                    <span className="font-mono text-xs font-bold text-[#0B6EBD] bg-blue-50 px-2.5 py-1 rounded border border-blue-200">
                      {proj.id}
                    </span>

                    <span className="text-[11px] font-semibold text-slate-700 bg-slate-100 px-2 py-0.5 rounded">
                      Role: {proj.role ?? 'Assigned'}
                    </span>
                  </div>

                  <h3 className="text-base font-bold text-slate-900 leading-snug">
                    {proj.name}
                  </h3>

                  <p className="text-xs text-slate-500 mt-2 line-clamp-2">
                    {proj.description ??
                      'Migration assurance project workspace.'}
                  </p>

                  <div className="mt-4 space-y-2 text-xs text-slate-600 pt-3 border-t border-slate-100">
                    <div className="flex justify-between gap-3">
                      <span className="text-slate-400">
                        Target Workspace:
                      </span>

                      <span
                        className="font-mono text-slate-800 truncate max-w-[170px]"
                        title={proj.workspace ?? (proj as any).targetWorkspace ?? ''}
                      >
                        {proj.workspace ?? (proj as any).targetWorkspace ?? 'Not configured'}
                      </span>
                    </div>

                    <div className="flex justify-between gap-3">
                      <span className="text-slate-400">
                        Source Platform:
                      </span>

                      <span className="text-slate-800 font-medium">
                        {proj.source ??
                          (proj as any).sourceSpotfireVersion ??
                          'TIBCO Spotfire'}
                      </span>
                    </div>

                    <div className="flex justify-between gap-3">
                      <span className="text-slate-400">
                        Target Engine Mode:
                      </span>

                      <span className="font-mono text-blue-700 font-semibold">
                        {proj.mode ?? (proj as any).targetPowerBIMode ?? 'Import'}
                      </span>
                    </div>

                    <div className="flex justify-between">
                      <span className="text-slate-400">
                        Ingested Workbooks:
                      </span>

                      <span className="font-bold text-slate-900 tabular-nums">
                        {proj.workbooksCount ?? (proj as any).appCount ?? 1}{' '}
                        workbooks
                      </span>
                    </div>
                  </div>
                </div>

                <div className="mt-5 pt-3 border-t border-slate-100 flex items-center justify-between">
                  <span className="text-[10px] text-slate-400">
                    Synced: {proj.lastSync ?? 'Backend'}
                  </span>

                  <button
                    type="button"
                    onClick={() =>
                      onOpenCatalog(proj.id)
                    }
                    className="px-3.5 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#0B6EBD] rounded-md transition-colors flex items-center gap-1.5 shadow-xs cursor-pointer"
                  >
                    <span>Open Catalog</span>
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

      {/* Create Project Modal */}
      {showCreateModal && (
        <div className="fixed inset-0 bg-slate-900/40 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-2xl max-w-md w-full p-6">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <h3 className="text-sm font-bold text-slate-900">
                Provision New Migration Project
              </h3>

              <button
                type="button"
                onClick={() =>
                  setShowCreateModal(false)
                }
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form
              onSubmit={handleCreateProject}
              className="py-4 space-y-3 text-xs"
            >
              <div>
                <label className="block text-slate-700 font-semibold mb-1">
                  Project Code / Identifier
                </label>

                <input
                  type="text"
                  required
                  placeholder="e.g. APAC-EQUITY"
                  value={newProjectId}
                  onChange={(e) =>
                    setNewProjectId(
                      e.target.value,
                    )
                  }
                  className="w-full px-3 py-2 border border-slate-300 rounded text-xs font-mono uppercase text-slate-800"
                />
              </div>

              <div>
                <label className="block text-slate-700 font-semibold mb-1">
                  Project Name
                </label>

                <input
                  type="text"
                  required
                  placeholder="e.g. APAC Equity Migration"
                  value={newProjectName}
                  onChange={(e) =>
                    setNewProjectName(
                      e.target.value,
                    )
                  }
                  className="w-full px-3 py-2 border border-slate-300 rounded text-xs text-slate-800"
                />
              </div>

              <div className="p-3 bg-amber-50 text-amber-800 rounded border border-amber-200 text-[11px]">
                Project creation is not connected to the backend
                yet. This form will not create a database project.
              </div>

              <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() =>
                    setShowCreateModal(false)
                  }
                  className="px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100 rounded"
                >
                  Cancel
                </button>

                <button
                  type="submit"
                  className="px-4 py-1.5 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded shadow-xs"
                >
                  Close
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};