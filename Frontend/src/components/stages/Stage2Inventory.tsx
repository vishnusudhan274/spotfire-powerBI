import React, { useEffect, useMemo, useState } from 'react';

import {
  getInventory,
  type BackendInventoryObject,
} from '../../api/migrationApi';

interface Stage2InventoryProps {
  projectId: string | null;
  applicationId: string | null;
  snapshotId: string | null;
  workbookName?: string | null;
  onCompleteStage: () => void;
  onNextStage: () => void;
}

interface InventoryRow {
  id: string;
  name: string;
  subtext: string;
  type: string;
  sourceContainer: string;
  subtype: string;
  complexity: string;
  dependencies: string;
  category: string;
}

function normalizeType(type?: string | null): string {
  return typeof type === 'string' && type.trim()
    ? type.trim().toLowerCase()
    : 'object';
}

function getDisplayType(type?: string | null): string {
  return normalizeType(type).toUpperCase();
}

function getCategory(type?: string | null): string {
  const normalized = normalizeType(type);

  if (normalized === 'table') return 'Tables';
  if (
    normalized === 'calculation' ||
    normalized === 'calculated column' ||
    normalized === 'calculated measure'
  ) {
    return 'Calculations';
  }
  if (
    normalized === 'script' ||
    normalized === 'ironpython' ||
    normalized === 'ironpython script'
  ) {
    return 'Scripts';
  }
  if (normalized === 'visual') return 'Visuals';
  if (normalized === 'parameter') return 'Parameters';

  return 'Other Objects';
}

function mapInventoryObject(
  item: BackendInventoryObject,
  counts: Record<string, number>,
  index: number,
): InventoryRow {
  const categoryName = getCategory(item.type);

  const upstream =
    typeof item.upstreamCount === 'number'
      ? item.upstreamCount
      : Array.isArray(item.upstreamDependencies)
        ? item.upstreamDependencies.length
        : Array.isArray(item.extractorUpstreamDependencies)
          ? item.extractorUpstreamDependencies.length
          : 0;

  const downstream =
    typeof item.downstreamCount === 'number'
      ? item.downstreamCount
      : Array.isArray(item.downstreamDependencies)
        ? item.downstreamDependencies.length
        : Array.isArray(item.extractorDownstreamDependencies)
          ? item.extractorDownstreamDependencies.length
          : 0;

  const complexityScore =
    typeof item.complexityScore === 'number'
      ? item.complexityScore
      : 0;

  const sourceContainer =
    item.sourceContainer?.trim() ||
    item.sourceLocator?.trim() ||
    'Not reported';

  const subtype =
    item.subType?.trim() ||
    item.type?.trim() ||
    'Not reported';

  const subtext =
    item.notes?.trim() ||
    item.expressionOrCode?.trim() ||
    item.sourceLocator?.trim() ||
    'Extracted from uploaded DXP.';

  /*
   * Prefer backend IDs.
   *
   * The index is only used as a final UI key fallback.
   * No business identifier is generated here.
   */
  const id =
    item.id?.trim() ||
    item.extractorObjectId?.trim() ||
    `inventory-row-${index}`;

  return {
    id,

    name:
      item.name?.trim() ||
      item.extractorObjectId?.trim() ||
      'Unnamed object',

    subtext,

    type: getDisplayType(item.type),

    sourceContainer,

    subtype,

    complexity: `${complexityScore}/10`,

    dependencies: `↑ ${upstream} Up • ↓ ${downstream} Down`,

    category: `${categoryName} (${counts[categoryName] || 0})`,
  };
}

export const Stage2Inventory: React.FC<
  Stage2InventoryProps
> = ({
  projectId,
  applicationId,
  snapshotId,
  workbookName,
  onCompleteStage,
  onNextStage,
}) => {
  const [inventory, setInventory] =
    useState<BackendInventoryObject[]>([]);

  const [activeFilter, setActiveFilter] =
    useState<string>('All Objects (0)');

  const [loading, setLoading] =
    useState<boolean>(false);

  const [error, setError] =
    useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    /*
     * Stage 2 requires all three identifiers.
     *
     * Without them there is no valid backend request,
     * so the UI remains empty instead of displaying
     * stale/mock data.
     */
    if (
      !projectId ||
      !applicationId ||
      !snapshotId
    ) {
      setInventory([]);
      setError(null);
      setLoading(false);
      setActiveFilter('All Objects (0)');
      return;
    }

    const loadInventory = async () => {
      try {
        setLoading(true);
        setError(null);
        setInventory([]);

        /*
         * IMPORTANT:
         * All identifiers come from the current application state.
         * Nothing is hardcoded here.
         */
        const data = await getInventory(
          projectId,
          applicationId,
          snapshotId,
        );

        if (!cancelled) {
          setInventory(data);
        }
      } catch (err) {
        if (!cancelled) {
          setInventory([]);

          setError(
            err instanceof Error
              ? err.message
              : 'Unable to load inventory from backend.',
          );
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };

    void loadInventory();

    return () => {
      cancelled = true;
    };
  }, [
    projectId,
    applicationId,
    snapshotId,
  ]);

  const counts = useMemo(() => {
    const result: Record<string, number> = {
      Tables: 0,
      Calculations: 0,
      Scripts: 0,
      Visuals: 0,
      Parameters: 0,
      'Other Objects': 0,
    };

    inventory.forEach((item) => {
      const category = getCategory(item.type);

      result[category] =
        (result[category] || 0) + 1;
    });

    return result;
  }, [inventory]);

  const kpis = [
    {
      title: 'Tables',
      value: String(counts.Tables),
      color: 'text-[#0B6EBD]',
    },
    {
      title: 'Calculations',
      value: String(counts.Calculations),
      color: 'text-[#E08A00]',
    },
    {
      title: 'IronPython Scripts',
      value: String(counts.Scripts),
      color: 'text-[#D93025]',
    },
    {
      title: 'Visuals',
      value: String(counts.Visuals),
      color: 'text-[#7B3FE4]',
    },
    {
      title: 'Parameters',
      value: String(counts.Parameters),
      color: 'text-slate-900',
    },
  ];

  const filterTabs = [
    `All Objects (${inventory.length})`,
    `Tables (${counts.Tables})`,
    `Calculations (${counts.Calculations})`,
    `Scripts (${counts.Scripts})`,
    `Visuals (${counts.Visuals})`,
    `Parameters (${counts.Parameters})`,
  ];

  useEffect(() => {
    if (inventory.length === 0) {
      setActiveFilter('All Objects (0)');
      return;
    }

    setActiveFilter((current) => {
      const stillExists =
        filterTabs.includes(current);

      return stillExists
        ? current
        : `All Objects (${inventory.length})`;
    });
  }, [
    inventory.length,
    counts.Tables,
    counts.Calculations,
    counts.Scripts,
    counts.Visuals,
    counts.Parameters,
  ]);

  const objects = useMemo(() => {
    return inventory.map((item, index) =>
      mapInventoryObject(
        item,
        counts,
        index,
      ),
    );
  }, [inventory, counts]);

  const filteredObjects = objects.filter((obj) => {
    if (
      activeFilter ===
      `All Objects (${inventory.length})`
    ) {
      return true;
    }

    return obj.category === activeFilter;
  });

  const handleProceed = () => {
    /*
     * Assessment can only start when the current
     * uploaded snapshot has produced inventory.
     */
    if (
      !projectId ||
      !applicationId ||
      !snapshotId ||
      inventory.length === 0 ||
      loading ||
      error
    ) {
      return;
    }

    onCompleteStage();
    onNextStage();
  };

  const hasRequiredContext =
    Boolean(
      projectId &&
      applicationId &&
      snapshotId,
    );

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">
              Extracted Object Inventory & AST
            </h1>

            <span className="px-2.5 py-0.5 text-xs font-semibold text-slate-600 bg-slate-50 border border-slate-300 rounded-full">
              {inventory.length > 0
                ? 'Coverage Reported'
                : hasRequiredContext
                  ? 'Loading'
                  : 'Waiting for DXP'}
            </span>
          </div>

          <p className="text-xs text-slate-500 mt-1">
            Workbook:{' '}
            <span className="font-semibold text-slate-700">
              {workbookName?.trim() ||
                (snapshotId
                  ? 'Uploaded DXP'
                  : 'No DXP snapshot loaded')}
            </span>{' '}
            • {inventory.length} typed entities indexed
            with directional dependency topology.
          </p>
        </div>

        <button
          onClick={handleProceed}
          disabled={
            !projectId ||
            !applicationId ||
            !snapshotId ||
            inventory.length === 0 ||
            loading ||
            !!error
          }
          className={`px-5 py-2 text-xs font-semibold rounded-md shadow-xs transition-colors shrink-0 ${
            !projectId ||
            !applicationId ||
            !snapshotId ||
            inventory.length === 0 ||
            loading ||
            !!error
              ? 'bg-slate-300 text-slate-500 cursor-not-allowed'
              : 'text-white bg-[#5046E5] hover:bg-[#4338CA] cursor-pointer'
          }`}
        >
          Proceed to Assessment
        </button>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-4">
        {kpis.map((kpi) => (
          <div
            key={kpi.title}
            className="bg-white p-4 rounded-lg border border-[#E3E8EF] shadow-xs flex flex-col justify-between"
          >
            <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              {kpi.title}
            </div>

            <div
              className={`text-2xl font-bold ${kpi.color} tabular-nums mt-2`}
            >
              {kpi.value}
            </div>
          </div>
        ))}
      </div>

      <div className="flex items-center gap-2 overflow-x-auto pb-1">
        {filterTabs.map((tab) => (
          <button
            key={tab}
            onClick={() => setActiveFilter(tab)}
            disabled={
              !snapshotId ||
              inventory.length === 0
            }
            className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-colors border ${
              activeFilter === tab
                ? 'bg-[#0B1B33] text-white border-[#0B1B33]'
                : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50'
            } ${
              !snapshotId ||
              inventory.length === 0
                ? 'opacity-60 cursor-not-allowed'
                : 'cursor-pointer'
            }`}
          >
            {tab}
          </button>
        ))}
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
                  SOURCE CONTAINER
                </th>

                <th className="py-3 px-4">
                  SUBTYPE / DATA TYPE
                </th>

                <th className="py-3 px-4">
                  COMPLEXITY
                </th>
              </tr>
            </thead>

            <tbody className="divide-y divide-[#E3E8EF]">
              {loading && (
                <tr>
                  <td
                    colSpan={5}
                    className="py-10 px-4 text-center text-slate-500"
                  >
                    Loading extracted inventory...
                  </td>
                </tr>
              )}

              {!loading &&
                !hasRequiredContext && (
                  <tr>
                    <td
                      colSpan={5}
                      className="py-10 px-4 text-center text-slate-500"
                    >
                      <div className="font-semibold text-slate-700">
                        No extraction available
                      </div>

                      <div className="text-[11px] mt-1">
                        Upload a Spotfire DXP in
                        Stage 1 to generate the
                        object inventory.
                      </div>
                    </td>
                  </tr>
                )}

              {!loading &&
                hasRequiredContext &&
                error && (
                  <tr>
                    <td
                      colSpan={5}
                      className="py-10 px-4 text-center text-[#D93025]"
                    >
                      {error}
                    </td>
                  </tr>
                )}

              {!loading &&
                hasRequiredContext &&
                !error &&
                filteredObjects.length === 0 && (
                  <tr>
                    <td
                      colSpan={5}
                      className="py-10 px-4 text-center text-slate-500"
                    >
                      No inventory objects found
                      for this snapshot/filter.
                    </td>
                  </tr>
                )}

              {!loading &&
                hasRequiredContext &&
                !error &&
                filteredObjects.map((row) => (
                  <tr
                    key={row.id}
                    className="hover:bg-slate-50/60 transition-colors"
                  >
                    <td className="py-3 px-4 max-w-sm" title={row.subtext}>
                      <div className="font-semibold text-slate-900 leading-snug">
                        {row.name}
                      </div>
                    </td>

                    <td className="py-3 px-4">
                      <span className="font-mono text-[10px] font-semibold text-slate-600 bg-slate-100 px-2 py-0.5 rounded border border-slate-200">
                        {row.type}
                      </span>
                    </td>

                    <td className="py-3 px-4 text-slate-600 text-xs">
                      {row.sourceContainer}
                    </td>

                    <td className="py-3 px-4 text-slate-700 font-medium">
                      {row.subtype}
                    </td>

                    <td className="py-3 px-4 font-bold text-slate-900">
                      {row.complexity}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
