import React, {
  useEffect,
  useMemo,
  useState,
} from 'react';

import {
  UploadCloud,
  Search,
  RotateCcw,
  CheckCircle2,
  Clock,
  AlertOctagon,
  ChevronRight,
} from 'lucide-react';

import {
  ApplicationWorkbook,
  StageId,
} from '../../types/migration';

import {
  BackendApplication,
  getApplications,
}  from '../../api/migrationApi';

interface CatalogViewProps {
  projectId: string;
  projectName: string;
  onOpenWorkspace: (
    workbook: ApplicationWorkbook,
    targetStage?: StageId,
  ) => void;
  onIngestNew: () => void;
}

function normalizeCriticality(
  value: string | null | undefined,
): ApplicationWorkbook['criticality'] {
  const normalized = String(value ?? '')
    .trim()
    .toUpperCase();

  if (
    normalized.includes('CRITICAL') ||
    normalized.includes('P1')
  ) {
    return 'CRITICAL P1';
  }

  if (
    normalized.includes('HIGH') ||
    normalized.includes('P2')
  ) {
    return 'HIGH P2';
  }

  if (
    normalized.includes('LOW') ||
    normalized.includes('P4')
  ) {
    return 'LOW P4';
  }

  return 'MEDIUM P3';
}

function normalizeStatus(
  value: string | null | undefined,
): ApplicationWorkbook['status'] {
  const normalized = String(value ?? '')
    .trim()
    .toUpperCase();

  if (normalized.includes('CERTIFIED')) {
    return 'CERTIFIED';
  }

  if (
    normalized.includes('BLOCKED') ||
    normalized.includes('FAIL')
  ) {
    return 'BLOCKED';
  }

  if (
    normalized.includes('RUN') ||
    normalized.includes('IN_PROGRESS')
  ) {
    return 'IN_RUN';
  }

  if (
    normalized.includes('ASSESS')
  ) {
    return 'ASSESSED';
  }

  return 'READY';
}

function inferCurrentStage(
  app: BackendApplication,
): StageId {
  const status = String(
    app.status ?? '',
  ).toUpperCase();

  const latestRunStatus = String(
    app.latestRunStatus ?? '',
  ).toUpperCase();

  if (
    status.includes('CERTIFIED') ||
    String(
      app.certificationStatus ?? '',
    ).toUpperCase() === 'CERTIFIED'
  ) {
    return 7;
  }

  if (
    status.includes('BLOCKED') ||
    latestRunStatus.includes('BLOCKED')
  ) {
    return 7;
  }

  if (
    app.latestRunId ||
    latestRunStatus.includes('RUN')
  ) {
    return 4;
  }

  if (
    status.includes('ASSESS')
  ) {
    return 3;
  }

  if (
    app.spotfireFileName
  ) {
    return 2;
  }

  return 1;
}

function backendToWorkbook(
  app: BackendApplication,
): ApplicationWorkbook {
  const tables =
    app.objectStats?.tables ?? 0;

  const calculations =
    app.objectStats?.calculations ?? 0;

  const scripts =
    app.objectStats?.scripts ?? 0;

  const visuals =
    app.objectStats?.visuals ?? 0;

  const stage = inferCurrentStage(app);

  return {
    /*
     * CRITICAL:
     *
     * This is the real PostgreSQL application ID.
     *
     * Example:
     * app-fx-exposure
     */
    id: app.id,
    applicationId: app.id,


    /*
     * CRITICAL:
     *
     * This is the real PostgreSQL project ID.
     *
     * Example:
     * proj-global-fin
     */
    projectId: app.projectId,

    name: app.name,

    department:
      app.department ??
      'Unassigned',

    criticality:
      normalizeCriticality(
        app.criticality,
      ),

    coverage:
      typeof app.coveragePct === 'number'
        ? app.coveragePct
        : 0,

    inventory: {
      tables,
      calcs: calculations,
      scripts,
      visuals,
    },

    status:
      normalizeStatus(app.status),

    pendingReviews:
      app.activeDecisionCount ?? 0,

    currentStage: stage,

    /*
     * The backend is the source of truth.
     * No fake run ID is generated.
     */
    runId:
      app.latestRunId ??
      '',

    /*
     * We do not have a backend completedStages
     * contract, so infer only the stages known to
     * be reached.
     */
    completedStages:
      stage > 1
        ? Array.from(
            { length: stage - 1 },
            (_, index) =>
              (index + 1) as StageId,
          )
        : [],
  };
}

export const CatalogView: React.FC<
  CatalogViewProps
> = ({
  projectId,
  projectName,
  onOpenWorkspace,
  onIngestNew,
}) => {
  const [catalog, setCatalog] =
    useState<ApplicationWorkbook[]>([]);

  const [loading, setLoading] =
    useState(true);

  const [error, setError] =
    useState<string | null>(null);

  const [searchQuery, setSearchQuery] =
    useState('');

  const [statusFilter, setStatusFilter] =
    useState<string>('ALL');

  const [criticalityFilter, setCriticalityFilter] =
    useState<string>('ALL');

  const loadCatalog = async () => {
    if (!projectId.trim()) {
      setCatalog([]);
      setLoading(false);
      return;
    }

    setLoading(true);
    setError(null);

    try {
      const applications =
        await getApplications(
          projectId,
        );

      /*
       * Safety check:
       *
       * Never display an application from
       * another project.
       */
      const projectApplications =
        applications.filter(
          (app) =>
            app.projectId === projectId,
        );

      setCatalog(
        projectApplications.map(
          backendToWorkbook,
        ),
      );
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Failed to load applications.',
      );

      setCatalog([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadCatalog();
  }, [projectId]);

  const totalWorkbooks =
    catalog.length;

  const activeRuns =
    catalog.filter(
      (w) =>
        w.status === 'IN_RUN',
    ).length;

  const certified =
    catalog.filter(
      (w) =>
        w.status === 'CERTIFIED',
    ).length;

  const pendingReviewsTotal =
    catalog.reduce(
      (acc, curr) =>
        acc + curr.pendingReviews,
      0,
    );

  const filteredCatalog =
    useMemo(() => {
      return catalog.filter(
        (item) => {
          if (
            statusFilter !== 'ALL' &&
            item.status !== statusFilter
          ) {
            return false;
          }

          if (
            criticalityFilter !==
              'ALL' &&
            item.criticality !==
              criticalityFilter
          ) {
            return false;
          }

          if (
            searchQuery &&
            !item.name
              .toLowerCase()
              .includes(
                searchQuery.toLowerCase(),
              ) &&
            !item.department
              .toLowerCase()
              .includes(
                searchQuery.toLowerCase(),
              )
          ) {
            return false;
          }

          return true;
        },
      );
    }, [
      catalog,
      searchQuery,
      statusFilter,
      criticalityFilter,
    ]);

  const handleResetFilters =
    () => {
      setSearchQuery('');
      setStatusFilter('ALL');
      setCriticalityFilter(
        'ALL',
      );
    };

  const renderStatusChip = (
    status: ApplicationWorkbook['status'],
  ) => {
    switch (status) {
      case 'IN_RUN':
        return (
          <span className="inline-flex items-center gap-1 text-[11px] font-bold text-[#0B6EBD] bg-blue-50 px-2 py-0.5 rounded border border-blue-200">
            <span className="w-1.5 h-1.5 rounded-full bg-[#0B6EBD] animate-ping" />
            IN_RUN
          </span>
        );

      case 'ASSESSED':
        return (
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-purple-700 bg-purple-50 px-2 py-0.5 rounded border border-purple-200">
            <Clock className="w-3 h-3 text-purple-600" />
            ASSESSED
          </span>
        );

      case 'CERTIFIED':
        return (
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#1E9E4A] bg-emerald-50 px-2 py-0.5 rounded border border-emerald-200">
            <CheckCircle2 className="w-3 h-3 text-[#1E9E4A]" />
            CERTIFIED
          </span>
        );

      case 'BLOCKED':
        return (
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#D93025] bg-red-50 px-2 py-0.5 rounded border border-red-200">
            <AlertOctagon className="w-3 h-3 text-[#D93025]" />
            BLOCKED
          </span>
        );

      default:
        return (
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-slate-600 bg-slate-100 px-2 py-0.5 rounded">
            READY
          </span>
        );
    }
  };

  const renderCriticalityChip =
    (
      crit: ApplicationWorkbook['criticality'],
    ) => {
      if (crit === 'CRITICAL P1') {
        return (
          <span className="text-[10px] font-bold text-[#D93025] bg-red-50 px-1.5 py-0.5 rounded border border-red-200">
            CRITICAL P1
          </span>
        );
      }

      if (crit === 'HIGH P2') {
        return (
          <span className="text-[10px] font-bold text-[#E08A00] bg-amber-50 px-1.5 py-0.5 rounded border border-amber-200">
            HIGH P2
          </span>
        );
      }

      return (
        <span className="text-[10px] font-bold text-[#0B6EBD] bg-blue-50 px-1.5 py-0.5 rounded border border-blue-200">
          {crit}
        </span>
      );
    };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 bg-white p-6 rounded-lg border border-[#E3E8EF] shadow-xs">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">
              {projectName}
            </h1>

            <span className="font-mono text-xs font-bold text-[#0B6EBD] bg-blue-50 px-2 py-0.5 rounded border border-blue-200">
              [{projectId}]
            </span>
          </div>

          <p className="text-xs text-slate-600 mt-1">
            Application inventory catalog managing automated
            migrations from Spotfire DXP to Power BI VertiPaq
            tabular semantic models.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() =>
              void loadCatalog()
            }
            className="px-3 py-2 text-xs font-semibold text-slate-700 bg-white border border-slate-300 hover:bg-slate-50 rounded-md flex items-center gap-1.5"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            Refresh
          </button>

          <button
            type="button"
            onClick={onIngestNew}
            className="px-4 py-2 text-xs font-semibold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded-md shadow-xs flex items-center gap-1.5 transition-colors shrink-0"
          >
            <UploadCloud className="w-4 h-4" />
            <span>Ingest Spotfire Workbook</span>
          </button>
        </div>
      </div>

      {/* Error */}
      {error && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4">
          <div className="text-xs font-bold text-red-950">
            Failed to load application catalog
          </div>

          <div className="text-xs text-red-800 mt-1">
            {error}
          </div>
        </div>
      )}

      {/* KPIs */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            Total Workbooks
          </div>

          <div className="text-2xl font-bold text-slate-900 tabular-nums mt-1">
            {totalWorkbooks}
          </div>

          <div className="text-[11px] text-slate-400 mt-0.5">
            Loaded from backend
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            Active In-Flight Runs
          </div>

          <div className="text-2xl font-bold text-[#0B6EBD] tabular-nums mt-1">
            {activeRuns}
          </div>

          <div className="text-[11px] text-slate-400 mt-0.5">
            Current backend state
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            Production Certified
          </div>

          <div className="text-2xl font-bold text-[#1E9E4A] tabular-nums mt-1">
            {certified}
          </div>

          <div className="text-[11px] text-slate-400 mt-0.5">
            Backend certification state
          </div>
        </div>

        <div className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs">
          <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
            Human Reviews Pending
          </div>

          <div className="text-2xl font-bold text-[#E08A00] tabular-nums mt-1">
            {pendingReviewsTotal}
          </div>

          <div className="text-[11px] text-slate-400 mt-0.5">
            Backend decision count
          </div>
        </div>
      </div>

      {/* Loading */}
      {loading && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-10 text-center">
          <div className="w-8 h-8 border-2 border-slate-300 border-t-[#0B6EBD] rounded-full animate-spin mx-auto" />

          <p className="text-xs text-slate-500 mt-3">
            Loading applications...
          </p>
        </div>
      )}

      {/* Table */}
      {!loading && (
        <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs overflow-hidden">
          <div className="p-4 border-b border-[#E3E8EF] flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3 flex-1 min-w-[280px]">
              <div className="relative flex-1 max-w-sm">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2.5" />

                <input
                  type="text"
                  placeholder="Search workbook or department..."
                  value={searchQuery}
                  onChange={(e) =>
                    setSearchQuery(
                      e.target.value,
                    )
                  }
                  className="pl-8 pr-3 py-1.5 text-xs border border-slate-300 rounded w-full text-slate-800"
                />
              </div>

              <select
                value={statusFilter}
                onChange={(e) =>
                  setStatusFilter(
                    e.target.value,
                  )
                }
                className="text-xs border border-slate-300 rounded px-2.5 py-1.5 bg-white text-slate-700"
              >
                <option value="ALL">
                  All Statuses
                </option>
                <option value="IN_RUN">
                  IN_RUN
                </option>
                <option value="ASSESSED">
                  ASSESSED
                </option>
                <option value="CERTIFIED">
                  CERTIFIED
                </option>
                <option value="BLOCKED">
                  BLOCKED
                </option>
                <option value="READY">
                  READY
                </option>
              </select>

              <select
                value={
                  criticalityFilter
                }
                onChange={(e) =>
                  setCriticalityFilter(
                    e.target.value,
                  )
                }
                className="text-xs border border-slate-300 rounded px-2.5 py-1.5 bg-white text-slate-700"
              >
                <option value="ALL">
                  All Criticalities
                </option>
                <option value="CRITICAL P1">
                  CRITICAL P1
                </option>
                <option value="HIGH P2">
                  HIGH P2
                </option>
                <option value="MEDIUM P3">
                  MEDIUM P3
                </option>
                <option value="LOW P4">
                  LOW P4
                </option>
              </select>
            </div>

            <button
              type="button"
              onClick={
                handleResetFilters
              }
              className="text-xs text-slate-500 hover:text-slate-800 flex items-center gap-1"
            >
              <RotateCcw className="w-3 h-3" />
              Reset Filters
            </button>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-[#E3E8EF] text-slate-600 font-semibold">
                <tr>
                  <th className="py-3 px-4">
                    Application / Workbook
                  </th>

                  <th className="py-3 px-4">
                    Department
                  </th>

                  <th className="py-3 px-4">
                    Criticality
                  </th>

                  <th className="py-3 px-4 text-right">
                    Coverage %
                  </th>

                  <th className="py-3 px-4">
                    Extracted Inventory
                  </th>

                  <th className="py-3 px-4">
                    Status
                  </th>

                  <th className="py-3 px-4 text-center">
                    Pending Reviews
                  </th>

                  <th className="py-3 px-4 text-right">
                    Actions
                  </th>
                </tr>
              </thead>

              <tbody className="divide-y divide-[#E3E8EF]">
                {filteredCatalog.map(
                  (wb) => (
                    <tr
                      key={wb.id}
                      onClick={() =>
                        onOpenWorkspace(
                          wb,
                          wb.currentStage,
                        )
                      }
                      className="hover:bg-blue-50/40 transition-colors cursor-pointer group"
                    >
                      <td className="py-3 px-4">
                        <div className="font-bold text-slate-900 group-hover:text-[#0B6EBD]">
                          {wb.name}
                        </div>

                        <div className="text-[10px] text-slate-400 font-mono mt-0.5">
                          Application ID:{' '}
                          {wb.id}
                        </div>

                        {wb.runId && (
                          <div className="text-[10px] text-slate-400 font-mono">
                            Run ID:{' '}
                            {wb.runId}
                          </div>
                        )}
                      </td>

                      <td className="py-3 px-4 text-slate-700">
                        {wb.department}
                      </td>

                      <td className="py-3 px-4">
                        {renderCriticalityChip(
                          wb.criticality,
                        )}
                      </td>

                      <td className="py-3 px-4 text-right font-mono font-bold text-slate-800 tabular-nums">
                        {wb.coverage.toFixed(
                          1,
                        )}
                        %
                      </td>

                      <td className="py-3 px-4 text-slate-600 font-mono text-[11px]">
                        {wb.inventory.tables}{' '}
                        Tbls -{' '}
                        {wb.inventory.calcs}{' '}
                        Calcs -{' '}
                        {wb.inventory.scripts}{' '}
                        Scripts
                      </td>

                      <td className="py-3 px-4">
                        {renderStatusChip(
                          wb.status,
                        )}
                      </td>

                      <td className="py-3 px-4 text-center">
                        {wb.pendingReviews >
                        0 ? (
                          <span className="inline-flex items-center text-[11px] font-bold text-[#E08A00] bg-amber-50 px-2 py-0.5 rounded border border-amber-200">
                            {
                              wb.pendingReviews
                            }{' '}
                            Decisions
                          </span>
                        ) : (
                          <span className="text-[11px] text-[#1E9E4A] font-semibold">
                            0 pending
                          </span>
                        )}
                      </td>

                      <td className="py-3 px-4 text-right">
                        <button
                          type="button"
                          onClick={(
                            e,
                          ) => {
                            e.stopPropagation();

                            onOpenWorkspace(
                              wb,
                              wb.currentStage,
                            );
                          }}
                          className="px-3 py-1.5 text-xs font-semibold text-[#0B6EBD] hover:text-white hover:bg-[#0B6EBD] rounded border border-blue-200 transition-colors flex items-center gap-1 ml-auto"
                        >
                          <span>
                            Open Workspace
                          </span>

                          <ChevronRight className="w-3.5 h-3.5" />
                        </button>
                      </td>
                    </tr>
                  ),
                )}

                {filteredCatalog.length ===
                  0 && (
                  <tr>
                    <td
                      colSpan={8}
                      className="py-10 text-center text-slate-500"
                    >
                      No applications found for
                      this project.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <div className="p-3 bg-slate-50 border-t border-[#E3E8EF] flex items-center justify-between text-slate-500 text-[11px]">
            <span>
              Showing{' '}
              {filteredCatalog.length}{' '}
              of {catalog.length}{' '}
              applications
            </span>

            <span className="font-mono">
              Source: PostgreSQL / Backend
            </span>
          </div>
        </div>
      )}
    </div>
  );
};