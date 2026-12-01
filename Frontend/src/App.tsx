/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import React, {
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';

import { Sidebar } from './components/Sidebar';
import { TopHeader } from './components/TopHeader';
import { PipelineBar } from './components/PipelineBar';

import { Stage1Ingest } from './components/stages/Stage1Ingest';
import { Stage2Inventory } from './components/stages/Stage2Inventory';
import { Stage3Assessment } from './components/stages/Stage3Assessment';
import { Stage4RunPipeline } from './components/stages/Stage4RunPipeline';
import { Stage5ParityValidation } from './components/stages/Stage5ParityValidation';
import { Stage6JourneyReplay } from './components/stages/Stage6JourneyReplay';
import { Stage7Certification } from './components/stages/Stage7Certification';

import { ProjectsView } from './components/views/ProjectsView';
import { CatalogView } from './components/views/CatalogView';

import {
  GlobalView,
  StageId,
  ApplicationWorkbook,
} from './types/migration';

import {
  BackendProject,
  getProjects,
  getApplications,
  getMigrationState,
  updateMigrationState,
  cancelRun,
  MigrationStateResponse,
  MigrationView,
} from './api/migrationApi';

import {
  STAGES_CONFIG,
} from './constants/stages';

import {
  ChevronLeft,
  ChevronRight,
  ArrowRight,
  Play,
  Rocket,
  Award,
  Table2,
  UserCheck2,
  RotateCw,
} from 'lucide-react';

export default function App() {
  /*
   * ==========================================================================
   * Global navigation
   * ==========================================================================
   */

  const [currentView, setCurrentView] =
    useState<GlobalView>('workspace');

  const [currentStage, setCurrentStage] =
    useState<StageId>(1);

  /*
   * ==========================================================================
   * REAL backend project context
   * ==========================================================================
   */

  const [selectedProjectId, setSelectedProjectId] =
    useState<string | null>('proj-global-fin');

  const [selectedProject, setSelectedProject] =
    useState<BackendProject | null>(null);

  /*
   * ==========================================================================
   * REAL backend application/workbook context
   * ==========================================================================
   */

  const [selectedWorkbook, setSelectedWorkbook] =
    useState<ApplicationWorkbook | null>({
      id: 'app-fx-exposure',
      applicationId: 'app-fx-exposure',
      projectId: 'proj-global-fin',
      name: 'FX Risk & Currency Exposure Cockpit',
      department: 'Corporate Treasury',
      criticality: 'CRITICAL P1',
      coverage: 0,
      inventory: { tables: 0, calcs: 0, scripts: 0, visuals: 0 },
      status: 'READY',
      pendingReviews: 0,
      currentStage: 1,
      runId: '',
      completedStages: [],
    });

  const [resolvingApplication, setResolvingApplication] =
    useState(false);

  /*
   * ==========================================================================
   * Backend projects
   * ==========================================================================
   */

  const [projects, setProjects] =
    useState<BackendProject[]>([]);

  const [projectsLoading, setProjectsLoading] =
    useState(true);

  const [projectsError, setProjectsError] =
    useState<string | null>(null);

  /*
   * ==========================================================================
   * REAL persisted migration state
   * ==========================================================================
   */

  const [snapshotId, setSnapshotId] =
    useState<string | null>(null);

  const [sourceFileName, setSourceFileName] =
    useState<string | null>(null);

  const [sourceFileSize, setSourceFileSize] =
    useState<number | null>(null);

  const [activeRunId, setActiveRunId] =
    useState<string | null>(null);

  const [completedStages, setCompletedStages] =
    useState<StageId[]>([]);

  const [runStatus, setRunStatus] =
    useState<string>('IN_RUN');

  const [sidebarCollapsed, setSidebarCollapsed] =
    useState(false);

  /*
   * Prevents the automatic refresh restore from running more than once
   * during the initial application bootstrap. Business state itself remains
   * in PostgreSQL; this ref only controls the React bootstrap sequence.
   */
  const initialRestoreAttemptedRef = useRef(false);

  /*
   * ==========================================================================
   * Normalize backend criticality
   * ==========================================================================
   */

  function normalizeCriticality(
    value:
      | string
      | null
      | undefined,
  ): ApplicationWorkbook['criticality'] {
    const normalized =
      String(value ?? '')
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

  /*
   * ==========================================================================
   * Convert REAL backend application into frontend workbook shape
   * ==========================================================================
   */

  const backendApplicationToWorkbook =
    useCallback(
      (
        backendApplication: {
          id: string;
          projectId: string;
          name: string;
          department?: string | null;
          criticality?: string | null;
          coveragePct?: number | null;
          objectStats?: {
            tables?: number | null;
            calculations?: number | null;
            scripts?: number | null;
            visuals?: number | null;
          } | null;
          latestRunId?: string | null;
          activeDecisionCount?: number | null;
        },
      ): ApplicationWorkbook => {
        return {
          id:
            backendApplication.id,

          applicationId:
            backendApplication.id,

          projectId:
            backendApplication.projectId,

          name:
            backendApplication.name,

          department:
            backendApplication.department ??
            'Unassigned',

          criticality:
            normalizeCriticality(
              backendApplication.criticality,
            ),

          coverage:
            typeof backendApplication.coveragePct ===
            'number'
              ? backendApplication.coveragePct
              : 0,

          inventory: {
            tables:
              backendApplication.objectStats?.tables ??
              0,

            calcs:
              backendApplication.objectStats?.calculations ??
              0,

            scripts:
              backendApplication.objectStats?.scripts ??
              0,

            visuals:
              backendApplication.objectStats?.visuals ??
              0,
          },

          status: 'READY',

          pendingReviews:
            backendApplication.activeDecisionCount ??
            0,

          currentStage: 1,

          runId:
            backendApplication.latestRunId ??
            '',

          completedStages: [],
        };
      },
      [],
    );

  /*
   * ==========================================================================
   * Persist migration state
   * ==========================================================================
   */

  const persistMigrationState =
    useCallback(
      async (
        projectId: string,
        applicationId: string,
        patch: {
          currentStage?: number | null;
          currentView?: MigrationView | null;
          snapshotId?: string | null;
          sourceFileName?: string | null;
          sourceFileSize?: number | null;
          activeRunId?: string | null;
          runStatus?: string | null;
          completedStages?: number[] | null;
        },
      ) => {
        try {
          await updateMigrationState(
            projectId,
            applicationId,
            patch as Parameters<typeof updateMigrationState>[2],
          );

          console.log(
            '[App] Migration state persisted:',
            patch,
          );
        } catch (error) {
          /*
           * Persistence failure should not crash the UI.
           * The backend API remains the source of truth when available.
           */
          console.error(
            '[App] Failed to persist migration state:',
            error,
          );
        }
      },
      [],
    );

  /*
   * ==========================================================================
   * Apply persisted migration state to the current React session
   * ==========================================================================
   */

  const applyMigrationState = useCallback(
    (state: MigrationStateResponse) => {
      const restoredStage = Math.min(
        Math.max(Number(state.currentStage) || 1, 1),
        7,
      ) as StageId;

      const restoredCompletedStages = (state.completedStages ?? [])
        .filter(
          (stage): stage is number =>
            Number.isInteger(stage) && stage >= 1 && stage <= 7,
        )
        .map((stage) => stage as StageId);

      setCurrentView(state.currentView);
      setCurrentStage(restoredStage);
      setSnapshotId(state.snapshot?.id ?? null);
      setSourceFileName(state.sourceFileName ?? null);
      setSourceFileSize(state.sourceFileSize ?? null);
      setActiveRunId(state.activeRunId ?? null);
      setCompletedStages(restoredCompletedStages);
      setRunStatus(state.runStatus ?? 'IN_RUN');

      console.log('[App] Restored persisted migration state:', {
        currentView: state.currentView,
        currentStage: restoredStage,
        snapshotId: state.snapshot?.id ?? null,
        activeRunId: state.activeRunId ?? null,
        completedStages: restoredCompletedStages,
        runStatus: state.runStatus ?? 'IN_RUN',
      });
    },
    [],
  );

  /*
   * ==========================================================================
   * Restore one application's persisted state
   * ==========================================================================
   */

  const restoreApplicationState = useCallback(
    async (workbook: ApplicationWorkbook) => {
      const projectId = workbook.projectId;
      const applicationId = workbook.applicationId ?? workbook.id;

      if (!projectId || !applicationId) {
        return null;
      }

      try {
        const state = await getMigrationState(
          projectId,
          applicationId,
        );

        setSelectedWorkbook(workbook);
        setSelectedProjectId(projectId);

        const project = projects.find((item) => item.id === projectId) ?? null;
        setSelectedProject(project);

        // Navigation context only. Business state remains server-side.
        window.sessionStorage.setItem('assurebi:lastProjectId', projectId);
        window.sessionStorage.setItem('assurebi:lastApplicationId', applicationId);

        applyMigrationState(state);
        return state;
      } catch (error) {
        console.error(
          '[App] Failed to restore migration state:',
          error,
        );
        return null;
      }
    },
    [applyMigrationState, projects],
  );

  /*
   * ==========================================================================
   * Load projects from backend
   * ==========================================================================
   */

  const loadProjects =
    useCallback(
      async () => {
        setProjectsLoading(true);
        setProjectsError(null);

        try {
          const backendProjects =
            await getProjects();

          setProjects(
            backendProjects,
          );

          if (
            backendProjects.length > 0 &&
            !selectedProjectId
          ) {
            const first =
              backendProjects[0];

            setSelectedProjectId(
              first.id,
            );

            setSelectedProject(
              first,
            );
          }
        } catch (error) {
          setProjectsError(
            error instanceof Error
              ? error.message
              : 'Failed to load migration projects.',
          );

          setProjects([]);
        } finally {
          setProjectsLoading(false);
        }
      },
      [selectedProjectId],
    );

  useEffect(() => {
    void loadProjects();
  }, [loadProjects]);

  /*
   * ==========================================================================
   * Keep selected project synchronized
   * ==========================================================================
   */

  useEffect(() => {
    if (!selectedProjectId) {
      setSelectedProject(null);
      return;
    }

    const project =
      projects.find(
        (item) =>
          item.id ===
          selectedProjectId,
      ) ?? null;

    setSelectedProject(project);
  }, [
    projects,
    selectedProjectId,
  ]);

  /*
   * ==========================================================================
   * Resolve REAL backend application
   * ==========================================================================
   */

  const ensureSelectedApplication =
    useCallback(
      async (): Promise<ApplicationWorkbook | null> => {
        if (
          selectedWorkbook?.applicationId ||
          selectedWorkbook?.id
        ) {
          return selectedWorkbook;
        }

        if (!selectedProjectId) {
          console.warn(
            '[App] Cannot resolve application because no project is selected.',
          );

          return null;
        }

        try {
          console.log(
            '[App] Resolving application for project:',
            selectedProjectId,
          );

          const applications =
            await getApplications(
              selectedProjectId,
            );

          console.log(
            '[App] Applications returned by backend:',
            applications,
          );

          if (
            applications.length === 0
          ) {
            console.warn(
              `[App] No applications found for project ${selectedProjectId}.`,
            );

            return null;
          }

          const backendApplication =
            applications.find(
              (app) =>
                app.projectId ===
                selectedProjectId,
            ) ??
            applications[0];

          const workbook =
            backendApplicationToWorkbook(
              backendApplication,
            );

          console.log(
            '[App] Resolved backend application:',
            {
              projectId:
                workbook.projectId,
              applicationId:
                workbook.applicationId,
              name:
                workbook.name,
            },
          );

          setSelectedWorkbook(
            workbook,
          );

          setSelectedProjectId(
            backendApplication.projectId,
          );

          const project =
            projects.find(
              (item) =>
                item.id ===
                backendApplication.projectId,
            );

          setSelectedProject(
            project ?? null,
          );

          window.sessionStorage.setItem(
            'assurebi:lastProjectId',
            backendApplication.projectId,
          );

          window.sessionStorage.setItem(
            'assurebi:lastApplicationId',
            backendApplication.id,
          );

          return workbook;
        } catch (error) {
          console.error(
            '[App] Failed to resolve backend application:',
            error,
          );

          return null;
        }
      },
      [
        selectedWorkbook,
        selectedProjectId,
        projects,
        backendApplicationToWorkbook,
      ],
    );
      const backendProjectId =
    selectedWorkbook?.projectId ??
    selectedProjectId;

  const backendApplicationId =
    selectedWorkbook?.applicationId ??
    selectedWorkbook?.id ??
    null;

  /*
   * ==========================================================================
   * RESTORE CURRENT WORKSPACE AFTER BROWSER REFRESH
   * ==========================================================================
   *
   * React state is intentionally rebuilt from PostgreSQL. sessionStorage is
   * used only to remember which project/application the user was looking at;
   * it does NOT store run, snapshot, stage or metric data.
   */

  useEffect(() => {
    if (initialRestoreAttemptedRef.current) {
      return;
    }

    if (projects.length === 0) {
      return;
    }

    initialRestoreAttemptedRef.current = true;

    const restoreAfterRefresh = async () => {
      try {
        const storedProjectId =
          window.sessionStorage.getItem('assurebi:lastProjectId');

        const projectId =
          storedProjectId && projects.some((project) => project.id === storedProjectId)
            ? storedProjectId
            : selectedProjectId ?? projects[0]?.id ?? null;

        if (!projectId) {
          return;
        }

        const applications = await getApplications(projectId);

        if (applications.length === 0) {
          setSelectedProjectId(projectId);
          setSelectedProject(
            projects.find((project) => project.id === projectId) ?? null,
          );
          return;
        }

        const storedApplicationId =
          window.sessionStorage.getItem('assurebi:lastApplicationId');

        const backendApplication =
          applications.find((application) => application.id === storedApplicationId) ??
          applications[0];

        const workbook = backendApplicationToWorkbook(backendApplication);

        const restored = await restoreApplicationState(workbook);

        if (!restored) {
          // Default directly to the migration workspace with the selected workbook
          setCurrentView('workspace');
          return;
        }

        // restoreApplicationState applies the server's currentView/currentStage.
        console.log('[App] Browser refresh restored the existing backend state.');
      } catch (error) {
        console.error('[App] Automatic refresh restore failed:', error);
        initialRestoreAttemptedRef.current = false;
      }
    };

    void restoreAfterRefresh();
  }, [
    projects,
    selectedProjectId,
    backendApplicationToWorkbook,
    restoreApplicationState,
  ]);

  /*
   * ==========================================================================
   * Responsive sidebar
   * ==========================================================================
   */

  useEffect(() => {
    const handleResize = () => {
      if (
        window.innerWidth < 1280
      ) {
        setSidebarCollapsed(true);
      }
    };

    handleResize();

    window.addEventListener(
      'resize',
      handleResize,
    );

    return () =>
      window.removeEventListener(
        'resize',
        handleResize,
      );
  }, []);

  /*
   * ==========================================================================
   * GLOBAL VIEW NAVIGATION
   * ==========================================================================
   */

  const handleNavigateView =
    async (
      view: GlobalView,
    ) => {
      if (view !== 'workspace') {
        setCurrentView(view);

        /*
         * Persist only the view.
         *
         * We intentionally do not clear snapshot/run/stage here.
         */
        if (
          selectedWorkbook?.projectId &&
          selectedWorkbook?.applicationId
        ) {
          await persistMigrationState(
            selectedWorkbook.projectId,
            selectedWorkbook.applicationId,
            {
              currentView:
                view as MigrationView,
            },
          );
        }

        return;
      }

      if (
        selectedWorkbook?.applicationId ||
        selectedWorkbook?.id
      ) {
        /*
         * Re-read the authoritative backend state whenever the workspace is
         * entered. This prevents stale React state after navigating away/back.
         */
        await restoreApplicationState(selectedWorkbook);

        window.scrollTo({
          top: 0,
          behavior: 'smooth',
        });

        return;
      }

      setResolvingApplication(true);

      try {
        console.log(
          '[App] Migration Workbook clicked. Resolving backend application...',
        );

        const workbook =
          await ensureSelectedApplication();

        if (!workbook) {
          console.warn(
            '[App] Migration Workbook could not resolve a backend application.',
          );

          setCurrentView(
            'catalog',
          );

          return;
        }

        setSelectedWorkbook(
          workbook,
        );

        setSelectedProjectId(
          workbook.projectId,
        );

        const project =
          projects.find(
            (item) =>
              item.id ===
              workbook.projectId,
          ) ?? null;

        setSelectedProject(
          project,
        );

        /*
         * Opening the workspace from a fresh browser/server session starts a
         * clean UI session. Historical runs remain in PostgreSQL, but we do
         * not automatically resume one.
         */
        setSnapshotId(null);
        setSourceFileName(null);
        setSourceFileSize(null);
        setActiveRunId(null);
        setCompletedStages([]);
        setCurrentStage(1);
        setRunStatus('IN_RUN');
        setCurrentView('workspace');

        window.scrollTo({
          top: 0,
          behavior: 'smooth',
        });
      } finally {
        setResolvingApplication(
          false,
        );
      }
    };

  /*
   * ==========================================================================
   * STAGE NAVIGATION
   * ==========================================================================
   */

  const handleNavigateStage =
    async (
      stage: StageId,
    ) => {
      if (
        !selectedWorkbook
      ) {
        console.log(
          '[App] Stage navigation requested without selected application. Resolving application...',
        );

        const workbook =
          await ensureSelectedApplication();

        if (!workbook) {
          console.warn(
            '[App] Stage navigation blocked because no backend application was found.',
          );

          setCurrentView(
            'catalog',
          );

          return;
        }
      }

      if (isStageLocked(stage)) {
        return;
      }

      setCurrentView(
        'workspace',
      );

      setCurrentStage(
        stage,
      );

      if (
        backendProjectId &&
        backendApplicationId
      ) {
        await persistMigrationState(
          backendProjectId,
          backendApplicationId,
          {
            currentStage:
              stage,
            currentView:
              'workspace',
          },
        );
      }

      window.scrollTo({
        top: 0,
        behavior: 'smooth',
      });
    };

  /*
   * ==========================================================================
   * Complete stage
   * ==========================================================================
   */

  const handleCompleteStage =
    async (
      stageId: StageId,
      overrideSnapshotId?: string | null,
    ) => {
      const effectiveSnapshotId = overrideSnapshotId || snapshotId;
      const stageHasRequiredContext =
        stageId <= 3
          ? Boolean(effectiveSnapshotId)
          : Boolean(activeRunId);

      if (!stageHasRequiredContext) {
        return;
      }

      const nextCompleted =
        completedStages.includes(
          stageId,
        )
          ? completedStages
          : [
              ...completedStages,
              stageId,
            ].sort(
              (a, b) =>
                a - b,
            );

      setCompletedStages(
        nextCompleted,
      );

      if (
        backendProjectId &&
        backendApplicationId
      ) {
        await persistMigrationState(
          backendProjectId,
          backendApplicationId,
          {
            completedStages:
              nextCompleted,
          },
        );
      }
    };

  /*
   * ==========================================================================
   * Next stage
   * ==========================================================================
   */

  const handleNextStage =
    async (overrideSnapshotId?: string | null) => {
      const effectiveSnapshotId = overrideSnapshotId || snapshotId;
      const canProceed =
        currentStage <= 3
          ? Boolean(
              effectiveSnapshotId &&
              backendProjectId &&
              backendApplicationId
            )
          : canAdvance;

      if (!canProceed) {
        return;
      }

      if (
        currentStage < 7
      ) {
        // A stage becomes complete only when the user explicitly advances.
        // Opening/navigating to a stage never marks it complete.
        await handleCompleteStage(currentStage, effectiveSnapshotId);

        const next =
          (currentStage + 1) as StageId;

        setCurrentStage(
          next,
        );

        if (
          backendProjectId &&
          backendApplicationId
        ) {
          await persistMigrationState(
            backendProjectId,
            backendApplicationId,
            {
              currentStage:
                next,
              currentView:
                'workspace',
            },
          );
        }

        window.scrollTo({
          top: 0,
          behavior: 'smooth',
        });
      }
    };

  /*
   * ==========================================================================
   * Previous stage
   * ==========================================================================
   */

  const handlePrevStage =
    async () => {
      if (
        currentStage > 1
      ) {
        const previous =
          (currentStage - 1) as StageId;

        setCurrentStage(
          previous,
        );

        if (
          backendProjectId &&
          backendApplicationId
        ) {
          await persistMigrationState(
            backendProjectId,
            backendApplicationId,
            {
              currentStage:
                previous,
              currentView:
                'workspace',
            },
          );
        }

        window.scrollTo({
          top: 0,
          behavior: 'smooth',
        });
      }
    };

  /*
   * ==========================================================================
   * Projects -> Catalog
   * ==========================================================================
   */

  const handleOpenCatalog =
    async (
      projectId: string,
    ) => {
      const project =
        projects.find(
          (item) =>
            item.id ===
            projectId,
        );

      window.sessionStorage.setItem(
        'assurebi:lastProjectId',
        projectId,
      );

      setSelectedProjectId(
        projectId,
      );

      setSelectedProject(
        project ?? null,
      );

      /*
       * Changing projects means the previous selected workbook is no
       * longer the active workbook. We do NOT delete its PostgreSQL
       * migration state; we only persist the current navigation view.
       */
      if (selectedWorkbook?.projectId && selectedWorkbook?.applicationId) {
        await persistMigrationState(
          selectedWorkbook.projectId,
          selectedWorkbook.applicationId,
          {
            currentView: 'catalog',
          },
        );
      }

      setSelectedWorkbook(
        null,
      );

      setSnapshotId(null);
      setSourceFileName(null);
      setSourceFileSize(null);
      setActiveRunId(null);
      setCompletedStages([]);
      setCurrentStage(1);
      setRunStatus('IN_RUN');

      setCurrentView(
        'catalog',
      );
    };

  /*
   * ==========================================================================
   * Catalog -> Workspace
   * ==========================================================================
   *
   * IMPORTANT:
   * Existing applications must restore their persisted state.
   */

  const handleOpenWorkspace =
    async (
      workbook: ApplicationWorkbook,
      targetStage?: StageId,
    ) => {
      setSelectedWorkbook(workbook);
      setSelectedProjectId(workbook.projectId);

      const project =
        projects.find(
          (item) => item.id === workbook.projectId,
        ) ?? null;

      setSelectedProject(project);

      window.sessionStorage.setItem(
        'assurebi:lastProjectId',
        workbook.projectId,
      );

      window.sessionStorage.setItem(
        'assurebi:lastApplicationId',
        workbook.applicationId,
      );

      /*
       * A normal workspace open restores persisted backend state.
       * Only an explicit targetStage overrides the restored stage; it does not
       * erase the snapshot, run or completed-stage information.
       */
      const restored = await restoreApplicationState(workbook);

      if (!restored) {
        setCurrentView('workspace');
        setCurrentStage(targetStage ?? workbook.currentStage ?? 1);
        return;
      }

      if (targetStage) {
        setCurrentStage(targetStage);
        await persistMigrationState(
          workbook.projectId,
          workbook.applicationId,
          {
            currentStage: targetStage,
            currentView: 'workspace',
          },
        );
      }

      setCurrentView('workspace');

      window.scrollTo({
        top: 0,
        behavior: 'smooth',
      });
    };

  /*
   * ==========================================================================
   * Catalog -> New Ingestion
   * ==========================================================================
   *
   * This is intentionally destructive ONLY to the current Workbench state.
   *
   * The user explicitly chose "Ingest New".
   */

  const handleIngestNew =
    async () => {
      if (!selectedProjectId) {
        setCurrentView(
          'projects',
        );

        return;
      }

      const workbook =
        await ensureSelectedApplication();

      if (!workbook) {
        setCurrentView(
          'catalog',
        );

        return;
      }

      /*
       * If an existing run is still active, cancel it first.
       */

      if (
        activeRunId &&
        (
          runStatus === 'IN_RUN' ||
          runStatus === 'PAUSED'
        )
      ) {
        try {
          await cancelRun(
            workbook.projectId,
            workbook.applicationId,
            activeRunId,
          );
        } catch (error) {
          console.warn(
            '[App] Could not cancel previous run before new ingestion:',
            error,
          );
        }
      }

      /*
       * Clear frontend state.
       */

      setSnapshotId(null);
      setSourceFileName(null);
      setSourceFileSize(null);
      setActiveRunId(null);
      setCompletedStages([]);
      setCurrentStage(1);
      setRunStatus('IN_RUN');

      setSelectedWorkbook(
        workbook,
      );

      /*
       * Persist the intentional reset.
       */

      await persistMigrationState(
        workbook.projectId,
        workbook.applicationId,
        {
          currentStage: 1,
          currentView: 'workspace',
          snapshotId: null,
          sourceFileName: null,
          sourceFileSize: null,
          activeRunId: null,
          runStatus: 'IN_RUN',
          completedStages: [],
        },
      );

      setCurrentView(
        'workspace',
      );

      console.log(
        '[App] Starting intentional new ingestion:',
        {
          projectId:
            workbook.projectId,
          applicationId:
            workbook.applicationId,
        },
      );

      window.scrollTo({
        top: 0,
        behavior: 'smooth',
      });
    };

  /*
   * ==========================================================================
   * New Run Confirmation and Start From Scratch
   * ==========================================================================
   */
  const [showNewRunConfirmModal, setShowNewRunConfirmModal] = useState(false);

  const handleStartNewRun = () => {
    setShowNewRunConfirmModal(true);
  };

  const handleConfirmStartFromScratch = async () => {
    setShowNewRunConfirmModal(false);

    if (
      backendProjectId &&
      backendApplicationId &&
      activeRunId &&
      ['IN_RUN', 'RUNNING', 'PAUSED', 'IN_PROGRESS'].includes(
        String(runStatus).toUpperCase(),
      )
    ) {
      try {
        await cancelRun(
          backendProjectId,
          backendApplicationId,
          activeRunId,
        );
      } catch (error) {
        console.warn(
          '[App] Could not cancel previous run before start from scratch:',
          error,
        );
      }
    }

    /*
     * Clear all current migration run state and cached stage artifacts
     */
    setSnapshotId(null);
    setSourceFileName(null);
    setSourceFileSize(null);
    setActiveRunId(null);
    setCompletedStages([]);
    setCurrentStage(1);
    setRunStatus('NOT_STARTED');

    /*
     * Clear persisted session and local storage
     */
    try {
      window.sessionStorage.removeItem('assurebi:lastRunId');
      window.localStorage.removeItem('assurebi:lastRunId');
      window.localStorage.removeItem('assurebi.useSpotfireScript');
    } catch {
      // ignore storage access issues
    }

    /*
     * Persist clean unstarted state to PostgreSQL
     */
    if (backendProjectId && backendApplicationId) {
      try {
        await persistMigrationState(
          backendProjectId,
          backendApplicationId,
          {
            currentStage: 1,
            currentView: 'workspace',
            snapshotId: null,
            sourceFileName: null,
            sourceFileSize: null,
            activeRunId: null,
            runStatus: 'NOT_STARTED',
            completedStages: [],
          },
        );
      } catch (error) {
        console.warn(
          '[App] Could not persist reset migration state:',
          error,
        );
      }
    }

    setCurrentView('workspace');

    window.scrollTo({
      top: 0,
      behavior: 'smooth',
    });
  };

  /*
   * ==========================================================================
   * Stage 1 successful upload
   * ==========================================================================
   */

  const handleSnapshotCreated =
    async (
      newSnapshotId: string,
      fileName?: string,
    ) => {
      setSnapshotId(
        newSnapshotId,
      );

      setSourceFileName(
        fileName ?? null,
      );

      setSourceFileSize(
        null,
      );

      setActiveRunId(
        null,
      );

      setCompletedStages(
        [],
      );

      setRunStatus(
        'IN_RUN',
      );

      /*
       * Persist the new snapshot immediately.
       */

      if (
        backendProjectId &&
        backendApplicationId
      ) {
        await persistMigrationState(
          backendProjectId,
          backendApplicationId,
          {
            currentStage: 1,
            currentView: 'workspace',
            snapshotId:
              newSnapshotId,
            sourceFileName:
              fileName ?? null,
            sourceFileSize:
              null,
            activeRunId:
              null,
            runStatus:
              'IN_RUN',
            completedStages:
              [],
          },
        );
      }
    };

  /*
   * ==========================================================================
   * Stage 4 run created
   * ==========================================================================
   */

  const handleRunCreated =
    useCallback(
      async (
        newRunId: string,
      ) => {
        setActiveRunId(
          newRunId,
        );

        setRunStatus(
          'IN_RUN',
        );

        if (
          backendProjectId &&
          backendApplicationId
        ) {
          await persistMigrationState(
            backendProjectId,
            backendApplicationId,
            {
              activeRunId:
                newRunId,
              runStatus:
                'IN_RUN',
              currentStage:
                4,
              currentView:
                'workspace',
            },
          );
        }
      },
      [
        backendProjectId,
        backendApplicationId,
        persistMigrationState,
      ],
    );

  /*
   * ==========================================================================
   * REAL backend IDs passed into stages
   * ==========================================================================
   */


  /*
   * ==========================================================================
   * REAL BACKEND CANCEL RUN
   * ==========================================================================
   */

  const handleCancelRun =
    async () => {
      if (
        !backendProjectId ||
        !backendApplicationId ||
        !activeRunId
      ) {
        console.warn(
          '[App] Cancel requested but no active backend run exists.',
        );

        return;
      }

      try {
        console.log(
          '[App] Cancelling backend run:',
          activeRunId,
        );

        await cancelRun(
          backendProjectId,
          backendApplicationId,
          activeRunId,
        );

        setRunStatus(
          'CANCELLED',
        );

        await persistMigrationState(
          backendProjectId,
          backendApplicationId,
          {
            activeRunId:
              activeRunId,
            runStatus:
              'CANCELLED',
          },
        );

        console.log(
          '[App] Backend run cancelled successfully.',
        );
      } catch (error) {
        console.error(
          '[App] Failed to cancel backend run:',
          error,
        );
      }
    };

  /*
   * ==========================================================================
   * Workspace guard
   * ==========================================================================
   */

  const workspaceNeedsApplication =
    currentView === 'workspace' &&
    !backendApplicationId;

  /*
   * ==========================================================================
   * Stage navigation guard
   * ==========================================================================
   */

  const isStageLocked = (stage: StageId): boolean => {
    if (stage === 1) return false;
    if (stage <= 3) {
      return !(
        snapshotId &&
        backendProjectId &&
        backendApplicationId
      );
    }
    return !(
      activeRunId &&
      backendProjectId &&
      backendApplicationId
    );
  };

  const canAdvance =
    currentStage <= 3
      ? Boolean(
          snapshotId &&
          backendProjectId &&
          backendApplicationId,
        )
      : currentStage === 4
        ? Boolean(
            activeRunId &&
            backendProjectId &&
            backendApplicationId,
          )
        : true;

  /*
   * ==========================================================================
   * Current display metadata
   * ==========================================================================
   */

  const currentProjectName =
    selectedProject?.name ??
    'Migration Project';

  const currentProjectId =
    selectedProject?.id ??
    selectedProjectId ??
    '';

  const currentWorkbookName =
    selectedWorkbook?.name ??
    'No application selected';

  /*
   * ==========================================================================
   * Stage panel metadata
   * ==========================================================================
   */

  const STAGE_PANEL_META: Record<
    StageId,
    {
      title: string;
      description: string;
      actionLabel: string;
      actionIcon: React.ComponentType<{
        className?: string;
      }>;
      onAction: () => void;
      showHeaderAction?: boolean;
    }
  > = {
    1: {
      title:
        'Stage 1: Spotfire Workbook Ingestion',

      description:
        'Upload a binary .dxp package. Objects are extracted into a new snapshot.',

      actionLabel:
        'Proceed to Inventory',

      actionIcon:
        ArrowRight,

      onAction: () => {
        void handleNextStage();
      },
    },

    2: {
      title:
        'Stage 2: Extracted Object Inventory',

      description:
        'Inventory of extracted entities with dependency counts for the uploaded workbook.',

      actionLabel:
        'Proceed to Assessment',

      showHeaderAction: false,

      actionIcon:
        ArrowRight,

      onAction: () => {
        void handleNextStage();
      },
    },

    3: {
      title:
        'Stage 3: Migration Assessment & Rule Engine',

      description:
        'Rule-engine risk classification and proposed Power BI route for every source object.',

      actionLabel:
        'Start Migration Run',

      actionIcon:
        Play,

      onAction: () => {
        void handleNextStage();
      },
    },

    4: {
      title:
        'Stage 4: Migration Execution Run',

      description:
        'Assurance pipeline run for the uploaded snapshot, with live stage results.',

      actionLabel:
        'Go to Metric Parity',

      actionIcon:
        Table2,

      onAction: () => {
        void handleNextStage();
      },
    },

    5: {
      title:
        'Stage 5: Metric Parity & Tolerance Comparison',

      description:
        'Side-by-side reconciliation of Spotfire source values against target Power BI DAX expressions across dimensional slices.',

      actionLabel:
        'Inspect User Journeys',

      actionIcon:
        UserCheck2,

      onAction: () => {
        void handleNextStage();
      },
    },

    6: {
      title:
        'Stage 6: Simulated User Journey Replays',

      description:
        'Headless browser automation replaying sequential end-user analytical workflows across Spotfire and Power BI.',

      actionLabel:
        'Go to Certification',

      actionIcon:
        Award,

      onAction: () => {
        void handleNextStage();
      },
    },

    7: {
      title:
        'Stage 7: Multi-Gate Release Certification',

      description:
        'Formal governance verification: all mandatory gates must pass before promotion to production.',

      actionLabel:
        'Release to Power BI Production',
      showHeaderAction: false,

      actionIcon:
        Rocket,

      onAction: () => {
        void handleCompleteStage(7);
      },
    },
  };

  const currentMeta =
    STAGE_PANEL_META[
      currentStage
    ];

  const ActionIcon =
    currentMeta.actionIcon;

  /*
   * ==========================================================================
   * RENDER
   * ==========================================================================
   */

  return (
    <div className="min-h-screen bg-[#F8FAFC] text-[#0F172A] flex flex-col font-sans">

      <Sidebar
        currentView={
          currentView
        }
        onNavigateView={
          handleNavigateView
        }
        collapsed={
          sidebarCollapsed
        }
        onToggleCollapse={() =>
          setSidebarCollapsed(
            !sidebarCollapsed,
          )
        }
        currentWorkbookName={
          currentWorkbookName
        }
      />

      <TopHeader
        currentView={
          currentView
        }
        currentStage={
          currentStage
        }
        projectName={
          currentProjectName
        }
        projectId={
          currentProjectId
        }
        workbookName={
          currentWorkbookName
        }
        onNavigateView={
          handleNavigateView
        }
        onNavigateStage={
          handleNavigateStage
        }
        collapsed={
          sidebarCollapsed
        }
      />

      <div
        className={`flex-1 flex flex-col transition-all duration-200 mt-14 ${
          sidebarCollapsed
            ? 'ml-[72px]'
            : 'ml-[260px]'
        }`}
      >

        {/*
         * --------------------------------------------------------------------
         * Pipeline bar
         * --------------------------------------------------------------------
         */}

        {currentView ===
          'workspace' &&
          !workspaceNeedsApplication && (
            <PipelineBar
              currentStage={
                currentStage
              }

              completedStages={
                completedStages
              }

              isLocked={isStageLocked}

              onNavigateStage={
                handleNavigateStage
              }

              runStatus={
                runStatus
              }

              runId={
                activeRunId ?? ''
              }

              onCancelRun={() => {
                void handleCancelRun();
              }}

              onRestartRun={() => {
                void handleStartNewRun();
              }}
            />
          )}

        {/*
         * --------------------------------------------------------------------
         * Projects
         * --------------------------------------------------------------------
         */}

        {currentView ===
          'projects' && (
          <main className="flex-1 p-8 max-w-[1440px] w-full mx-auto pb-16">
            <ProjectsView
              projects={
                projects
              }

              loading={
                projectsLoading
              }

              error={
                projectsError
              }

              onReload={() =>
                void loadProjects()
              }

              onOpenCatalog={
                handleOpenCatalog
              }
            />
          </main>
        )}

        {/*
         * --------------------------------------------------------------------
         * Catalog
         * --------------------------------------------------------------------
         */}

        {currentView ===
          'catalog' && (
          <main className="flex-1 p-8 max-w-[1440px] w-full mx-auto pb-16">
            {selectedProjectId ? (
              <CatalogView
                projectId={
                  selectedProjectId
                }

                projectName={
                  currentProjectName
                }

                onOpenWorkspace={
                  handleOpenWorkspace
                }

                onIngestNew={
                  handleIngestNew
                }
              />
            ) : (
              <div className="bg-white rounded-lg border border-[#E3E8EF] p-10 text-center text-sm text-slate-500">
                Select a migration project
                first.
              </div>
            )}
          </main>
        )}

        {/*
         * --------------------------------------------------------------------
         * Workspace loading / hydration state
         * --------------------------------------------------------------------
         */}

        {currentView ===
          'workspace' &&
          workspaceNeedsApplication && (
            <div className="flex-1 flex items-center justify-center bg-[#F8FAFC]">
              <div className="text-center bg-white border border-[#E3E8EF] rounded-lg px-10 py-8 shadow-xs">

                <div className="text-sm font-semibold text-slate-800">
                  {workspaceNeedsApplication
                    ? 'Loading migration workbook...'
                    : 'Restoring migration state...'}
                </div>

                <div className="text-xs text-slate-500 mt-1">
                  Resolving application from the backend.
                </div>

                <div className="text-[11px] text-slate-400 mt-3">
                  Project:{' '}
                  {selectedProjectId ??
                    'Resolving...'}
                </div>

                {backendApplicationId && (
                  <div className="text-[11px] text-slate-400 mt-1">
                    Application:{' '}
                    {backendApplicationId}
                  </div>
                )}

              </div>
            </div>
          )}

        {/*
         * --------------------------------------------------------------------
         * Workspace
         * --------------------------------------------------------------------
         */}

        {currentView ===
          'workspace' &&
          !workspaceNeedsApplication && (
            <div className="flex-1 flex flex-col w-full">

              <div
                key={
                  currentStage
                }
                className="flex-1 flex flex-col w-full animate-in fade-in slide-in-from-bottom-2 duration-200"
              >

                {/*
                 * Stage header
                 */}

                <div className="bg-white border-b border-[#E3E8EF] px-8 py-4 w-full">
                  <div className="max-w-[1440px] mx-auto flex flex-col md:flex-row md:items-center justify-between gap-4">

                    <div>
                      <h1 className="text-xl font-bold text-slate-900 tracking-tight">
                        {
                          currentMeta.title
                        }
                      </h1>

                      <p className="text-xs text-slate-500 mt-0.5">
                        {
                          currentMeta.description
                        }
                      </p>
                    </div>

                    {currentMeta.showHeaderAction !== false && (
                      <button
                        type="button"
                        onClick={
                          currentMeta.onAction
                        }
                        disabled={
                          !canAdvance
                        }
                        className={`flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white rounded-md shadow-xs transition-colors shrink-0 ${
                          canAdvance
                            ? 'bg-[#0070D2] hover:bg-[#005fb3] cursor-pointer'
                            : 'bg-slate-300 cursor-not-allowed'
                        }`}
                      >
                        <span>
                          {
                            currentMeta.actionLabel
                          }
                        </span>

                        <ActionIcon className="w-3.5 h-3.5" />
                      </button>
                    )}

                  </div>
                </div>

                {/*
                 * Stage content
                 */}

                <div className="flex-1 p-8 max-w-[1440px] w-full mx-auto space-y-6">

                  {currentStage ===
                    1 && (
                    <Stage1Ingest
                      key="stage1"
                      projectId={
                        backendProjectId
                      }

                      applicationId={
                        backendApplicationId
                      }

                      onCompleteStage={(createdId) =>
                        void handleCompleteStage(
                          1,
                          createdId,
                        )
                      }

                      onNextStage={(createdId) =>
                        void handleNextStage(
                          createdId,
                        )
                      }

                      onSnapshotCreated={
                        handleSnapshotCreated
                      }
                    />
                  )}

                  {currentStage ===
                    2 && (
                    <Stage2Inventory
                      projectId={
                        backendProjectId
                      }

                      applicationId={
                        backendApplicationId
                      }

                      snapshotId={
                        snapshotId
                      }

                      workbookName={
                        sourceFileName
                      }

                      onCompleteStage={() =>
                        void handleCompleteStage(
                          2,
                        )
                      }

                      onNextStage={
                        handleNextStage
                      }
                    />
                  )}

                  {currentStage ===
                    3 && (
                    <Stage3Assessment
                      projectId={
                        backendProjectId
                      }

                      applicationId={
                        backendApplicationId
                      }

                      snapshotId={
                        snapshotId
                      }

                      onCompleteStage={() =>
                        void handleCompleteStage(
                          3,
                        )
                      }

                      onNextStage={
                        handleNextStage
                      }
                    />
                  )}

                  {currentStage === 4 && snapshotId && (
                    <Stage4RunPipeline
                      projectId={
                        backendProjectId
                      }

                      applicationId={
                        backendApplicationId
                      }

                      onCompleteStage={() =>
                        void handleCompleteStage(
                          4,
                        )
                      }

                      onNextStage={
                        handleNextStage
                      }

                      onNavigateStage={(
                        s: number,
                      ) =>
                        void handleNavigateStage(
                          s as StageId,
                        )
                      }

                      snapshotId={
                        snapshotId
                      }

                      activeRunId={
                        activeRunId
                      }

                      onRunCreated={
                        handleRunCreated
                      }
                    />
                  )}

                  {currentStage === 4 && !snapshotId && (
                    <div className="bg-white rounded-lg border border-[#E3E8EF] p-8 text-center">
                      <div className="text-sm font-semibold text-slate-800">
                        No migration run is available yet
                      </div>
                      <div className="text-xs text-slate-500 mt-1">
                        Upload a Spotfire DXP in Stage 1 first. A new pipeline run is created only after a snapshot exists.
                      </div>
                      <button
                        type="button"
                        onClick={() => void handleNavigateStage(1)}
                        className="mt-4 px-4 py-2 text-xs font-semibold text-white bg-[#0070D2] hover:bg-[#005fb3] rounded-md"
                      >
                        Go to Workbook Ingestion
                      </button>
                    </div>
                  )}

                  {currentStage === 5 && (
                    <Stage5ParityValidation
                      projectId={
                        backendProjectId
                      }

                      applicationId={
                        backendApplicationId
                      }

                      runId={
                        activeRunId
                      }

                      snapshotId={snapshotId}

                      onCompleteStage={() =>
                        void handleCompleteStage(
                          5,
                        )
                      }

                      onNextStage={
                        handleNextStage
                      }

                      onNavigateStage={(
                        s: number,
                      ) =>
                        void handleNavigateStage(
                          s as StageId,
                        )
                      }
                    />
                  )}

                  {currentStage === 6 && activeRunId && (
                    <Stage6JourneyReplay
                      projectId={backendProjectId}
                      applicationId={backendApplicationId}
                      runId={activeRunId}
                      onCompleteStage={() =>
                        void handleCompleteStage(6)
                      }
                      onNextStage={handleNextStage}
                      onNavigateStage={(s: number) =>
                        void handleNavigateStage(s as StageId)
                      }
                    />
                  )}

                  {currentStage === 6 && !activeRunId && (
                    <div className="bg-white rounded-lg border border-[#E3E8EF] p-8 text-center">
                      <div className="text-sm font-semibold text-slate-800">
                        No migration run is active
                      </div>
                      <div className="text-xs text-slate-500 mt-1">
                        Start a new migration run in Stage 4 before replaying user journeys.
                      </div>
                    </div>
                  )}

                    {currentStage === 7 && activeRunId && (
     <Stage7Certification
       projectId={backendProjectId}
       applicationId={backendApplicationId}
       runId={activeRunId}
       onCompleteStage={() => void handleCompleteStage(7)}
     />
   )}

                  {currentStage === 7 && !activeRunId && (
                    <div className="bg-white rounded-lg border border-[#E3E8EF] p-8 text-center">
                      <div className="text-sm font-semibold text-slate-800">
                        No migration run is active
                      </div>
                      <div className="text-xs text-slate-500 mt-1">
                        Complete a migration run before viewing certification evidence.
                      </div>
                    </div>
                  )}

                </div>

                {/*
                 * ----------------------------------------------------------------
                 * Bottom stage navigation
                 * ----------------------------------------------------------------
                 */}

                <div className="bg-white border-t border-[#E3E8EF] px-6 py-2 mt-auto w-full sticky bottom-0 z-10 shadow-xs">
                  <div className="max-w-[1440px] mx-auto flex items-center justify-between">

                    <button
                      type="button"
                      disabled={
                        currentStage <=
                        1
                      }
                      onClick={() =>
                        void handlePrevStage()
                      }
                      className={`flex items-center gap-1.5 px-3 py-1.5 text-[11px] font-semibold rounded-md border transition-colors ${
                        currentStage <=
                        1
                          ? 'border-slate-200 text-slate-400 bg-slate-50 cursor-not-allowed'
                          : 'border-slate-300 text-slate-700 bg-white hover:bg-slate-50 shadow-xs cursor-pointer'
                      }`}
                    >
                      <ChevronLeft className="w-4 h-4" />

                      <span>
                        Previous stage
                      </span>
                    </button>

                    <div className="text-[11px] font-mono text-slate-500">
                      Stage{' '}
                      {
                        currentStage
                      }{' '}
                      of 7:{' '}
                      <strong className="text-slate-800">
                        {
                          STAGES_CONFIG.find(
                            (
                              stage,
                            ) =>
                              stage.id ===
                              currentStage,
                          )
                            ?.shortName
                        }
                      </strong>
                    </div>

                    <button
                      type="button"
                      disabled={
                        currentStage >=
                          7 ||
                        !canAdvance
                      }
                      onClick={() =>
                        void handleNextStage()
                      }
                      className={`flex items-center gap-1.5 px-3 py-1.5 text-[11px] font-semibold rounded-md border transition-colors ${
                        currentStage >=
                          7 ||
                        !canAdvance
                          ? 'border-slate-200 text-slate-400 bg-slate-50 cursor-not-allowed'
                          : 'bg-[#0070D2] hover:bg-[#005fb3] text-white shadow-xs cursor-pointer'
                      }`}
                    >
                      <span>
                        Next stage
                      </span>

                      <ChevronRight className="w-4 h-4" />
                    </button>

                  </div>
                </div>

              </div>
            </div>
          )}

      </div>

      {/* New Run Confirmation Modal */}
      {showNewRunConfirmModal && (
        <div className="fixed inset-0 bg-slate-900/50 z-50 flex items-center justify-center p-4 backdrop-blur-xs animate-in fade-in duration-150">
          <div className="bg-white rounded-xl border border-slate-200 shadow-2xl max-w-md w-full p-6 space-y-4 animate-in zoom-in-95 duration-150">
            <div className="flex items-start gap-3.5">
              <div className="w-10 h-10 rounded-full bg-amber-50 text-amber-600 border border-amber-200 flex items-center justify-center shrink-0">
                <RotateCw className="w-5 h-5 text-amber-600" />
              </div>
              <div className="flex-1 min-w-0">
                <h3 className="text-sm font-bold text-slate-900">
                  Start a new run from scratch?
                </h3>
                <p className="text-xs text-slate-600 mt-1.5 leading-relaxed">
                  Start a new run from scratch? This will clear the current pipeline progress and return you to the file upload stage.
                </p>
              </div>
            </div>

            <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-2.5">
              <button
                type="button"
                onClick={() => setShowNewRunConfirmModal(false)}
                className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-md transition-colors cursor-pointer"
              >
                Cancel
              </button>

              <button
                type="button"
                onClick={() => {
                  void handleConfirmStartFromScratch();
                }}
                className="px-4 py-2 text-xs font-semibold text-white bg-[#D93025] hover:bg-red-700 rounded-md shadow-xs transition-colors cursor-pointer flex items-center gap-1.5"
              >
                <RotateCw className="w-3.5 h-3.5" />
                <span>Start from Scratch</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}