export type GlobalView = 'projects' | 'catalog' | 'workspace';

export type StageId = 1 | 2 | 3 | 4 | 5 | 6 | 7;

export type SupportClassification =
  | 'SUPPORTED'
  | 'NEEDS DECISION'
  | 'UNSUPPORTED'
  | 'ACCESS DENIED'
  | 'EXTERNAL INPUT REQUIRED';

export type MetricVerdict = 'PASS' | 'FAIL' | 'BLOCKED' | 'INCONCLUSIVE';

export interface Project {
  id: string;
  name: string;
  role: string;
  workspace: string;
  source: string;
  mode: 'Import' | 'DirectQuery' | 'Composite';
  workbooksCount: number;
  description: string;
  lead: string;
  lastSync: string;
}

export interface ApplicationWorkbook {
  id: string;

  /**
   * Frontend catalog/workbook identifier.
   * This is not necessarily the same as the backend applicationId.
   */
  projectId: string;

  /**
   * Backend application identifier used by the API.
   *
   * This must come from the application's backend/catalog data.
   * It must not be invented or hardcoded inside App.tsx or the stage components.
   */
  applicationId: string;

  name: string;
  department: string;
  criticality: 'CRITICAL P1' | 'HIGH P2' | 'MEDIUM P3' | 'LOW P4';

  coverage: number;

  inventory: {
    tables: number;
    calcs: number;
    scripts: number;
    visuals?: number;
  };

  status: 'IN_RUN' | 'ASSESSED' | 'CERTIFIED' | 'BLOCKED' | 'READY';

  pendingReviews: number;
  currentStage: StageId;
  runId: string;
  completedStages: StageId[];
}

export interface InventoryItem {
  id: string;
  name: string;
  type:
    | 'Table'
    | 'Calculated Column'
    | 'Measure'
    | 'Visual'
    | 'IronPython Script'
    | 'Information Link'
    | 'Filter Scheme'
    | 'Marking';

  sourceExpression: string;
  dependencies: string[];
  classification: SupportClassification;
  rawExpression: string;
  resolvedExpression: string;
  notes?: string;
  downstreamCount: number;
}

export interface AssessmentItem {
  id: string;
  objectName: string;
  classification: SupportClassification;
  proposedRoute:
    | 'DAX measure'
    | 'Power Query (M)'
    | 'SQL View'
    | 'Power BI Redesign / Composite'
    | 'Manual Intervention';

  mappingExplanation: string;
  risk: 'Low' | 'Medium' | 'High';
  decisionStatus: 'Pending' | 'Accepted' | 'Overridden' | 'Flagged';
  decisionNotes?: string;
}

export interface RedesignTask {
  id: string;
  title: string;
  technology: 'IronPython' | 'TERR / R' | 'Custom Extension';
  description: string;
  recommendedAlternative: string;
  status: 'Needs Decision' | 'Resolved' | 'Deferred';
  criticality: 'High' | 'Medium';
}

export interface RunEvent {
  id: string;
  timestamp: string;
  level: 'info' | 'success' | 'warn' | 'error';
  message: string;
  stage: string;
  attempt: number;
}

export interface ParityCheck {
  id: string;
  metric: string;
  role: string;
  sourceValue: string;
  targetValue: string;
  difference: string;
  tolerance: string;
  verdict: MetricVerdict;
  filterContext: string;
  queryTimeSourceMs: number;
  queryTimeTargetMs: number;
  evidenceId: string;
  notes?: string;
}

export interface SelfHealingRepair {
  id: string;
  parityCheckId: string;
  metricName: string;
  attemptNumber: number;
  maxAttempts: number;
  problemSummary: string;
  originalDax: string;
  patchedDax: string;
  status: 'Accepted' | 'Rejected' | 'Pending Review';
  deltaImprovement: string;
  timestamp: string;
}

export interface JourneyStep {
  id: string;
  stepNumber: number;
  action:
    | 'navigate'
    | 'select_filter'
    | 'drill'
    | 'assert_metric'
    | 'auth_impersonate';

  targetElement: string;
  expectedValue: string;
  observedValue: string;
  durationMs: number;
  status: 'PASS' | 'FAIL';
  isApiSetup: boolean;
  notes?: string;
}

export interface UserJourney {
  id: string;
  title: string;
  roleTested: string;
  overallStatus: 'PASS' | 'FAIL';
  totalDurationMs: number;
  steps: JourneyStep[];

  baselineSnapshot: {
    title: string;
    caption: string;
  };

  targetSnapshot: {
    title: string;
    caption: string;
  };
}

export interface HumanDecisionItem {
  id: string;
  title: string;
  objectName: string;
  criticality: 'CRITICAL P1' | 'HIGH P2' | 'MEDIUM P3';
  spotfireLogic: string;
  proposedDax: string;
  explanation: string;
  status: 'Pending' | 'Approved' | 'Rejected' | 'Returned';
  reviewerRationale?: string;
}

export interface MandatoryGate {
  id: string;
  name: string;
  category:
    | 'Structural'
    | 'Data'
    | 'Business oracle'
    | 'Journeys'
    | 'Security (RLS)'
    | 'Performance'
    | 'Regression';

  status: 'PASS' | 'FAIL';
  detail: string;
  measuredMetric: string;
}

export interface SignOffRole {
  roleName: string;
  assignee: string;
  title: string;
  status: 'Signed' | 'Pending';
  signDate?: string;
}