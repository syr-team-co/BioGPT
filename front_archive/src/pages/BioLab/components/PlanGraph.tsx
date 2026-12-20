import React, {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  Edge,
  Handle,
  MiniMap,
  Node,
  NodeChange,
  NodeProps,
  Position,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "reactflow";
import "reactflow/dist/style.css";
import dagre from "@dagrejs/dagre";
import { taskUpdateView } from '../TaskUpdateUtils';
import { createTaskSourceResolver, type TaskSourceRef, type TaskSourceRun, type TaskGraphBaseline } from '../TaskLineageUtils';
import { canRecycleExecutionAction, isTaskCanvasVisible, taskPauseLabel } from '../TaskLifecycleUtils';
import { useTaskUpdate } from './TaskUpdatesProvider';
import { TaskProposalReviewButton } from './TaskRunToolbar';
import { canRejectTaskPlan, taskCardState } from '../TaskCardPresentation';
import { normalizeExecutionSessionAction } from '../BioLabRuntimeUtils';
import CanvasTaskDetails from './CanvasTaskDetails';
import { saveView, workspaceView } from '../WorkspaceView';
import TaskRunningIndicator from './TaskRunningIndicator';
import TaskProgress from './TaskProgress';
import TaskDependencyEdge from './TaskDependencyEdge';
import { taskDependencyEdges } from '../TaskDependencyFocus';
import { createTaskLayoutCache, layoutTaskGraph, rememberTaskPositions, refreshTaskNodes } from '../TaskGraphInteraction';
import {
  Button,
  Drawer,
  Dropdown,
  Popconfirm,
  Popover,
  Space,
  Tag,
  Tooltip,
} from "antd";
import {
  AlertOutlined,
  CaretRightOutlined,
  CheckCircleOutlined,
  CloseOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  FullscreenExitOutlined,
  FullscreenOutlined,
  LoadingOutlined,
  MoreOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  ProjectOutlined,
  ReloadOutlined,
  StopOutlined,
  UserOutlined,
} from "@ant-design/icons";

// ── Public types (unchanged interface) ───────────────────────────────────────

type ExecutionModeLike = "auto" | "manual";

export interface PlanGraphWorkerOption {
  roster_entry_id?: string;
  specialist_instance_id?: string;
  worker_name?: string;
  worker_type?: string;
  worker_id?: number | string;
}

export interface PlanGraphWorkerRecommendation {
  roster_entry_id?: string;
  worker_type: string;
  recommended_worker_id?: number | null;
  recommended_worker_name?: string | null;
  recommended_reason?: string;
  can_create_from_template?: boolean;
  plan_worker?: { worker_name?: string; persona_prompt?: string };
}

export interface PlanGraphNodeLike {
  project_id?: string;
  card_revision?: number;
  control_version?: number;
  activity?: import('../BioLabTypes').ExecutionSessionAction['activity'];
  authority?: 'mapcore';
  output_dir?: string;
  task_root_dir?: string;
  id: string;
  type?: string;
  action_id?: string;
  action_version?: number;
  action_status?: string;
  result_status?: string;
  dispatch_id?: string;
  pause_state?: string;
  pause_requested?: boolean;
  cancel_requested?: boolean;
  stop_requested_at?: string;
  delivery_version?: number;
  execution_mode?: string | { role?: string; preflight_required?: boolean; can_execute_after_user_confirmation?: boolean };
  deleted?: boolean;
  merged_into_action_id?: string;
  merged_sources?: Array<{ action_id: string; task_no: string }>;
  merge_review_status?: string;
  execution_run_id?: string;
  execution_intent?: string;
  base_execution_run_id?: string;
  input_refs?: TaskSourceRef[];
  graph_baseline?: TaskGraphBaseline | null;
  run_history?: import('../TaskUpdateUtils').CompletedTaskRun[];
  execution_session_id?: string;
  task_uid?: string;
  task_no?: string;
  task_title?: string;
  label: string;
  step_name?: string;
  tool?: string;
  worker_type?: string;
  selected_roster_entry_id?: string;
  specialist_instance_id?: string;
  selected_specialist_instance_id?: string;
  selected_worker_id?: number | string;
  selected_worker_name?: string;
  dependencies?: string[];
  remediation?: {
    relation?: string;
    source_task_id?: string;
    source_task_uid?: string;
    source_task_no?: string;
    source_task_title?: string;
    source_review_id?: string;
    source_key?: string;
    gap_type?: string;
    task_aim_status?: string;
    depth?: number;
    status?: string;
  };
  inputs?: string[];
  outputs?: string[];
  expected_outputs?: string[];
  evidence?: string[];
  summary?: string;
  instruction?: string;
  reasoning?: string;
  description?: string;
  scientific_question?: string;
  objective?: string;
  method_hint?: string;
  completion_criteria?: string[];
  block_conditions?: string[];
  error_log?: string;
  dependency_status?: string;
  needs_rerun?: boolean;
  stale_upstream_action_ids?: string[];
  resume_required?: boolean;
  interruption_message?: string;
  execution_summary?: string;
  resolved_input_manifest?: {
    status?: string;
    resolution_mode?: string;
    items?: Array<{ status?: string; kind?: string; label?: string; path?: string }>;
  };
  task_scientific_result?: {
    answer?: string;
    completion_state?: string;
    completion_label?: string;
    completed_work_summary?: string;
    completed_work?: Array<{ label?: string; path?: string }>;
    artifact_count?: number;
    remaining_work_summary?: string;
    verdict?: string;
    verdict_label?: string;
    evidence?: Array<unknown>;
    limitations?: string[];
  };
  reference_links?: Array<{
    reference_id?: string;
    workflow_id?: string;
    workflow_step_id?: string;
    relation?: string;
    adaptation_note?: string;
  }>;
  status?: string;
  graph_state?: "ready" | "current" | "candidate" | "conditional" | "blocked" | "superseded" | "completed";
  read_only?: boolean;
  start_condition?: string;
  skip_condition?: string;
  candidate_order?: number;
  certainty?: number;
  capability_preflight?: {
    status?: string;
    auto_install_packages?: Array<{ name?: string; language?: string; version?: string }>;
  };
  runtime_dependency_setup?: {
    status?: string;
    installed_packages?: Array<{ name?: string; language?: string; version?: string }>;
    image_promotion?: { status?: string; image_id?: string };
  };
  contract_version?: number;
  contract_revision?: number;
  user_confirmed?: boolean;
}

export interface PlanGraphPlanLike {
  nodes: PlanGraphNodeLike[];
  plan_name?: string;
  plan_status?: string;
  created_at?: string;
  updated_at?: string;
}

export interface PlanGraphProps {
  projectPath?: string;
  apiBaseUrl?: string;
  onOpenInput?: (path: string) => void;
  plan: PlanGraphPlanLike | null;
  nodeStatuses: Record<string, string>;
  onRunNode: (node: any) => void;
  onApproveNode: (node: any, decision: "APPROVE" | "REJECT") => void;
  getNodeWorkerName: (node: any) => string;
  getNodeWorkerOptions: (node: any) => PlanGraphWorkerOption[];
  getNodeWorkerRecommendation?: (
    node: any,
  ) => PlanGraphWorkerRecommendation | null;
  onBindNodeWorker: (node: any, rosterEntryId: string) => void;
  onAcceptNodeRecommendation?: (
    node: any,
    recommendation: PlanGraphWorkerRecommendation,
  ) => void;
  onSkipNodeRecommendation?: (
    node: any,
    recommendation: PlanGraphWorkerRecommendation,
  ) => void;
  onAddWorkerFromCenter?: () => void;
  nodeBindingLoadingMap: Record<string, boolean>;
  workerRecommendationLoading?: boolean;
  onClearPlan: () => void;
  onNodeClick?: (node: any) => void;
  onQuoteNode?: (node: any) => void;
  activeNodeId?: string | null;
  onNodePause: (node: any) => void;
  onNodeCancel: (node: any) => void;
  onNodeDelete: (node: any) => void;
  onPauseRun: () => void;
  onResumeRun: () => void;
  onCancelRun: () => void;
  runControlLoading: boolean;
  executionMode: ExecutionModeLike;
  onExecutionModeChange: (mode: ExecutionModeLike) => void;
  runState?: string | null;
  collapsed: boolean;
  onToggleCollapse: () => void;
  renderPlanDetails: (node: any) => React.ReactNode;
  canvasMode?: boolean;
  emptyCanvas?: React.ReactNode;
}

// ── Density config ────────────────────────────────────────────────────────────

interface DensityConfig {
  minWidth: number;
  minHeight: number;
  padding: string;
  titleSize: number;
  metaSize: number;
}

function getDensityConfig(density: "full" | "compact" | "mini"): DensityConfig {
  if (density === "mini")
    return {
      minWidth: 148,
      minHeight: 74,
      padding: "10px 12px",
      titleSize: 12,
      metaSize: 10,
    };
  if (density === "compact")
    return {
      minWidth: 220,
      minHeight: 88,
      padding: "11px 13px",
      titleSize: 13,
      metaSize: 11,
    };
  return {
    minWidth: 270,
    minHeight: 104,
    padding: "12px 16px",
    titleSize: 14,
    metaSize: 12,
  };
}

const NODE_W = 284;
// Reserve room for wrapping controls, the live tool line and retained-result badges.
const NODE_H: Record<string, number> = { full: 222, compact: 216, mini: 222 };
const LEGACY_HEIGHT = { full: 420, compact: 390, mini: 190 };
function graphHeight(nodes: PlanGraphNodeLike[], density: 'full' | 'compact' | 'mini') {
  return nodes.every(node => node.type === 'execution_action') ? NODE_H[density] : LEGACY_HEIGHT[density];
}

// ── Status normalisation ──────────────────────────────────────────────────────

const normalizeExecStatus = (raw: string): string => {
  switch (raw) {
    case "done":
    case "succeeded":
    case "completed":
      return "success";
    case "failed":
      return "error";
    case "blocked":
      return "blocked";
    case "waiting approval":
    case "waiting_approval":
      return "waiting-approval";
    case "proposed":
    case "accepted":
    case "running":
    case "queued":
    case "success":
    case "error":
    case "cancelled":
    case "skipped":
    case "idle":
    case "ready":
    case "candidate":
    case "conditional":
    case "superseded":
      return raw;
    default:
      return raw || "idle";
  }
};

const COMPLETED_SPECIALIST_PALETTE = [
  { background: "#ecfdf5", border: "#6ee7b7", shadow: "rgba(16, 185, 129, 0.20)" },
  { background: "#f5f3ff", border: "#c4b5fd", shadow: "rgba(124, 58, 237, 0.18)" },
  { background: "#fffbeb", border: "#fcd34d", shadow: "rgba(217, 119, 6, 0.18)" },
  { background: "#fff1f2", border: "#fda4af", shadow: "rgba(225, 29, 72, 0.16)" },
  { background: "#ecfeff", border: "#67e8f9", shadow: "rgba(8, 145, 178, 0.18)" },
  { background: "#eef2ff", border: "#a5b4fc", shadow: "rgba(79, 70, 229, 0.17)" },
  { background: "#fff7ed", border: "#fdba74", shadow: "rgba(234, 88, 12, 0.16)" },
  { background: "#f0fdfa", border: "#5eead4", shadow: "rgba(13, 148, 136, 0.17)" },
] as const;

const completedSpecialistPalette = (identity: string) => {
  const normalized = String(identity || "unassigned-specialist").trim().toLowerCase();
  let hash = 2166136261;
  for (let index = 0; index < normalized.length; index += 1) {
    hash ^= normalized.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return COMPLETED_SPECIALIST_PALETTE[(hash >>> 0) % COMPLETED_SPECIALIST_PALETTE.length];
};

// ── Dagre auto-layout ─────────────────────────────────────────────────────────

function buildDagreLayout(
  planNodes: PlanGraphNodeLike[],
  edges: Edge[],
  density: "full" | "compact" | "mini",
): Record<string, { x: number; y: number }> {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({
    rankdir: "LR",
    ranksep: 80,
    nodesep: 24,
    marginx: 24,
    marginy: 24,
  });
  const h = graphHeight(planNodes, density);
  planNodes.forEach((n) => g.setNode(n.id, { width: NODE_W, height: h }));
  edges.forEach((e) => {
    try {
      g.setEdge(e.source, e.target);
    } catch (_) {
      /* ignore invalid refs */
    }
  });
  dagre.layout(g);
  const out: Record<string, { x: number; y: number }> = {};
  planNodes.forEach((n) => {
    const pos = g.node(n.id);
    if (pos) out[n.id] = { x: pos.x - NODE_W / 2, y: pos.y - h / 2 };
    else out[n.id] = { x: 0, y: 0 };
  });
  return out;
}

// ── Graph context ─────────────────────────────────────────────────────────────

interface GraphCtxValue {
  projectPath?: string;
  apiBaseUrl?: string;
  onOpenInput?: (path: string) => void;
  normalizedRunState: string;
  graphDensity: "full" | "compact" | "mini";
  densityConfig: DensityConfig;
  activeNodeId?: string | null;
  drawerHost: React.RefObject<HTMLDivElement>;
  pinnedDetailsNodeId: string | null;
  setPinnedDetailsNodeId: (id: string | null) => void;
  onFocusRelationships: (id: string) => void;
  bindingNodeId: string | null;
  setBindingNodeId: (id: string | null) => void;
  nodeStatuses: Record<string, string>;
  nodeBindingLoadingMap: Record<string, boolean>;
  workerRecommendationLoading: boolean;
  runControlLoading: boolean;
  onRunNode: (node: any) => void;
  onApproveNode: (node: any, decision: "APPROVE" | "REJECT") => void;
  onNodeClick?: (node: any) => void;
  onQuoteNode?: (node: any) => void;
  onBindNodeWorker: (node: any, val: string) => void;
  onNodePause: (node: any) => void;
  onNodeCancel: (node: any) => void;
  onNodeDelete: (node: any) => void;
  onResumeRun: () => void;
  onPauseRun: () => void;
  getNodeWorkerName: (node: any) => string;
  getNodeWorkerOptions: (node: any) => PlanGraphWorkerOption[];
  getNodeWorkerRecommendation?: (
    node: any,
  ) => PlanGraphWorkerRecommendation | null;
  onAcceptNodeRecommendation?: (
    node: any,
    rec: PlanGraphWorkerRecommendation,
  ) => void;
  onSkipNodeRecommendation?: (
    node: any,
    rec: PlanGraphWorkerRecommendation,
  ) => void;
  onAddWorkerFromCenter?: () => void;
  renderPlanDetails: (node: any) => React.ReactNode;
}

const GraphCtx = React.createContext<GraphCtxValue>({} as GraphCtxValue);

// ── Custom task node ──────────────────────────────────────────────────────────

const TaskFlowNode: React.FC<NodeProps> = ({ data, dragging }) => {
  const node = data.node as PlanGraphNodeLike;
  const ctx = useContext(GraphCtx);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsPinned = ctx.pinnedDetailsNodeId === node.id;
  const openDetails = () => {
    ctx.setPinnedDetailsNodeId(node.id);
    setDetailsOpen(false);
  };
  const closeDetails = () => {
    setDetailsOpen(false);
    setCardCommand(undefined);
    if (detailsPinned) ctx.setPinnedDetailsNodeId(null);
  };
  // A hover preview may disappear; an explicitly opened detail view must not.
  // Temporarily hide pinned details during dragging, then restore at the new position.
  useEffect(() => { if (dragging && !detailsPinned) setDetailsOpen(false); }, [dragging, detailsPinned]);
  useEffect(() => {
    if (ctx.pinnedDetailsNodeId && !detailsPinned) setDetailsOpen(false);
  }, [ctx.pinnedDetailsNodeId, detailsPinned]);
  useEffect(() => { setDetailsOpen(false); }, [detailsPinned]);
  useEffect(() => { setDetailsOpen(false); }, [ctx.projectPath]);
  const [cardCommand, setCardCommand] = useState<import('./TaskRunToolbar').TaskCardCommand>();
  useEffect(() => {
    setCardCommand(undefined);
  }, [node.id, node.execution_run_id, node.card_revision, node.action_version, node.control_version, ctx.projectPath]);
  useEffect(() => {
    if (!detailsPinned) setCardCommand(undefined);
  }, [detailsPinned]);
  const requestCardCommand = (type: import('./TaskRunToolbar').TaskCardCommand['type'], planningRunId?: string) => {
    openDetails();
    setCardCommand({ type, actionId: String(node.action_id || node.id), planningRunId,
      token: Date.now(), consumed: () => setCardCommand(undefined) });
  };
  const dataWorkerOptions = Array.isArray(data?.workerOptions)
    ? (data.workerOptions as PlanGraphWorkerOption[])
    : null;
  const {
    normalizedRunState,
    graphDensity,
    densityConfig,
    activeNodeId,
    bindingNodeId,
    setBindingNodeId,
    nodeStatuses,
    nodeBindingLoadingMap,
    workerRecommendationLoading,
    runControlLoading,
    onRunNode,
    onApproveNode,
    onNodeClick,
    onQuoteNode,
    onBindNodeWorker,
    onNodePause,
    onNodeCancel,
    onNodeDelete,
    onResumeRun,
    getNodeWorkerName,
    getNodeWorkerOptions,
    getNodeWorkerRecommendation,
    onAcceptNodeRecommendation,
    onSkipNodeRecommendation,
    onAddWorkerFromCenter,
    renderPlanDetails,
  } = ctx;

  const graphState = String(node.graph_state || "").trim().toLowerCase();
  const isReadOnlyPlanningNode = node.read_only === true
    || ["candidate", "conditional", "superseded"].includes(graphState);
  const rawStatus = String(nodeStatuses[node.id] || node.status || "proposed").toLowerCase();
  const execStatus = normalizeExecStatus(rawStatus);
  const isRunning = rawStatus === "running";
  const pauseLabel = taskPauseLabel(node);
  const [controlBusy, setControlBusy] = useState(false);
  const isQueued = rawStatus === "queued";
  const isSuccess = execStatus === "success";
  const isError = execStatus === "error";
  const isBlocked = graphState === "blocked" || execStatus === "blocked";
  const isCandidate = graphState === "candidate";
  const isConditional = graphState === "conditional";
  const isSuperseded = graphState === "superseded";
  const isReady = graphState === "ready";
  const isCurrent = graphState === "current";
  const candidateOrder = Math.max(1, Number(node.candidate_order || 1));
  const rawCertainty = Number(node.certainty);
  const normalizedCertainty = Number.isFinite(rawCertainty)
    ? Math.max(0, Math.min(1, rawCertainty > 1 ? rawCertainty / 100 : rawCertainty))
    : 0.6;
  const planningOpacity = isReadOnlyPlanningNode
    ? (
      isSuperseded
        ? 0.3
        : Math.max(
          0.34,
          Math.min(
            0.88,
            (isCurrent ? 0.86 : isConditional ? 0.56 : isBlocked ? 0.52 : 0.7)
              + (normalizedCertainty - 0.6) * 0.18
              - (candidateOrder - 1) * 0.055,
          ),
        )
    )
    : undefined;
  const isCancelled = rawStatus === "cancelled";
  const needsRerun = node.needs_rerun === true
    || String(node.dependency_status || "").trim().toLowerCase() === "stale_upstream";
  const isProposed = execStatus === "proposed";
  const isAccepted = execStatus === "accepted" || execStatus === "idle";
  const isResumeRequired = node.resume_required === true;
  const outputs = Array.isArray(node.outputs) ? node.outputs.filter(Boolean) : [];
  const evidence = Array.isArray(node.evidence) ? node.evidence.filter(Boolean) : [];
  const expectedOutputs = Array.isArray(node.expected_outputs) ? node.expected_outputs.filter(Boolean) : [];
  const taskResult = node.task_scientific_result && typeof node.task_scientific_result === "object"
    ? node.task_scientific_result
    : null;
  const inputManifest = node.resolved_input_manifest && typeof node.resolved_input_manifest === "object"
    ? node.resolved_input_manifest
    : null;
  const inputItems = Array.isArray(inputManifest?.items) ? inputManifest.items : [];
  const evidenceCount = outputs.length + evidence.length;
  const isWaitingApproval = execStatus === "waiting-approval";
  const isExecutionAction = String(node.type || "").trim().toLowerCase() === "execution_action"
    || Boolean(
      String(node.action_id || "").trim()
      && String(node.execution_session_id || "").trim(),
    );
  const isAwaitingActionConfirmation = isExecutionAction
    && String(node.action_status || "").trim().toLowerCase() === "awaiting_confirmation";
  const actionStatus = node.action_status || node.status || '';
  const actionPaused = actionStatus === 'paused' || node.pause_state === 'paused';
  const cardAction = isExecutionAction ? normalizeExecutionSessionAction({ ...node,
    action_id: node.action_id || node.id, status: actionStatus,
    title: node.task_title || node.label,
    summary: node.summary || node.execution_summary || node.task_scientific_result?.answer || node.task_scientific_result?.completed_work_summary,
    error: node.error_log || (node as any).error,
  }) : null;
  const cardView = cardAction ? taskCardState(cardAction) : null;
  const cardPhase = cardView?.phase;
  const waitingForInputs = cardAction?.dependency_status === 'waiting_upstream' || !!cardAction?.unmet_dependencies?.length;
  const hasIssue = ['failed', 'needs_attention'].includes(actionStatus);
  const canRejectPlan = !!cardAction && canRejectTaskPlan(cardAction);
  const updateView = taskUpdateView(node, useTaskUpdate(String(node.action_id || node.id)));
  const showsCompleted = isSuccess && !updateView.retained;
  const isActionLocked = isRunning || isQueued;
  const isBindingLockedByRuntime = isRunning || isQueued || isWaitingApproval;
  const canPauseNode = !isExecutionAction && !isReadOnlyPlanningNode && (isRunning || isWaitingApproval);
  const canCancelNode = !isExecutionAction && !isReadOnlyPlanningNode && (isRunning || isQueued || isWaitingApproval);
  const canDeleteNode = isExecutionAction ? canRecycleExecutionAction(node) : (
    !isReadOnlyPlanningNode
    && !isRunning
    && !isQueued
    && !isWaitingApproval
    && (!isExecutionAction || isSuccess || isError)
  );
  const isWorkflowPaused = normalizedRunState === "PAUSED";
  const canResumeFromNode = isRunning && isWorkflowPaused;
  const autoInstallPackages = Array.isArray(node.capability_preflight?.auto_install_packages)
    ? node.capability_preflight.auto_install_packages.filter((item) => String(item?.name || "").trim())
    : [];
  const autoInstallPackageNames = autoInstallPackages
    .map((item) => String(item?.name || "").trim())
    .filter(Boolean);
  const willAutoInstall = node.capability_preflight?.status === "ready_after_install"
    && autoInstallPackageNames.length > 0;
  const cardStatusLabel = cardView ? cardView.label : pauseLabel || (updateView.retained ? updateView.label : needsRerun
    ? "Upstream updated; rerun needed"
    : isSuperseded
    ? "Superseded"
    : isConditional
      ? "Conditional candidate"
      : isCandidate
        ? "Candidate task"
        : isBlocked
          ? "Blocked by dependencies"
          : isCurrent
            ? "Current task"
            : isAwaitingActionConfirmation
              ? "Awaiting approval"
            : isReady
              ? "Ready"
              : isProposed
    ? "Needs planning"
    : isAccepted
      ? (isResumeRequired ? "Ready to resume" : "Pending")
      : isRunning
        ? pauseLabel || "Running"
        : isQueued
          ? "Queued"
          : isSuccess
            ? (taskResult?.completion_state === "partial" ? "Partially completed" : "Completed")
            : isError
              ? "Failed"
              : isCancelled
                ? (node.stop_requested_at ? "Stopped" : "Cancelled")
                : execStatus);
  const cardOutcome = isResumeRequired && node.interruption_message
    ? node.interruption_message
    : taskResult?.completion_state === "partial"
    ? taskResult?.completed_work_summary
    : taskResult?.verdict !== "technical_prerequisite" && taskResult?.answer
      ? taskResult.answer
      : taskResult?.completed_work_summary || taskResult?.answer;
  const canRerunNode = !isExecutionAction
    && !isReadOnlyPlanningNode
    && (isSuccess || isError)
    && !isActionLocked;
  // Show the "start" run button for any status that is not explicitly active/terminal.
  // Using a negative guard rather than `rawStatus === 'idle'` prevents unknown backend
  // status values (e.g. 'pending', 'ready') from silently hiding the button.
  const canShowRunButton =
    !isExecutionAction &&
    !isRunning &&
    !isQueued &&
    !isSuccess &&
    !isError &&
    !isCancelled &&
    !isWaitingApproval &&
    !isBlocked &&
    !isReadOnlyPlanningNode;
  const isBindingOpen = bindingNodeId === node.id;
  const specialistColorKey = String(
    node.specialist_instance_id
      || node.selected_specialist_instance_id
      || node.selected_roster_entry_id
      || node.selected_worker_id
      || node.worker_type
      || getNodeWorkerName(node)
      || "unassigned-specialist",
  ).trim();
  const completedPalette = showsCompleted
    ? completedSpecialistPalette(specialistColorKey)
    : null;

  const cardClassName = [
    "task-card",
    isExecutionAction && "task-card-minimal",
    `status-${execStatus}`,
    updateView.retained && 'has-completed-delivery',
    graphState && `graph-${graphState}`,
    activeNodeId === node.id && "is-selected",
    (isActionLocked || isReadOnlyPlanningNode || isBlocked) && "is-action-locked",
  ]
    .filter(Boolean)
    .join(" ");

  const workerOptions = dataWorkerOptions || getNodeWorkerOptions(node);
  const selectedWorkerValue =
    node.selected_roster_entry_id ||
    (node.selected_worker_id ? `worker:${node.selected_worker_id}` : undefined);
  const selectedWorkerOption = workerOptions.find((item) => {
    const entryId = String(item.roster_entry_id || "").trim();
    const workerId = Number(item.worker_id || 0);
    const optVal = entryId || (workerId > 0 ? `worker:${workerId}` : "");
    return optVal && optVal === selectedWorkerValue;
  });
  const hasRealWorkerBinding =
    Number(node.selected_worker_id || 0) > 0 ||
    Number(selectedWorkerOption?.worker_id || 0) > 0;
  const recommendation = getNodeWorkerRecommendation?.(node) || null;
  const recWorkerId = Number(recommendation?.recommended_worker_id || 0);
  const canCreateRec =
    !!recommendation?.can_create_from_template && recWorkerId <= 0;
  const recWorkerName = String(
    recWorkerId > 0
      ? recommendation?.recommended_worker_name || `Specialist #${recWorkerId}`
      : recommendation?.plan_worker?.worker_name ||
          recommendation?.worker_type ||
          "new Specialist",
  ).trim();

  const compactItems = [
    onQuoteNode ? { key: "quote", label: "💬 Quote in Specialist chat" } : null,
    canResumeFromNode ? { key: "resume", label: "▶ Resume Run" } : null,
    canPauseNode && !isWorkflowPaused
      ? { key: "pause", label: "⏸ Pause Workflow" }
      : null,
    canRerunNode
      ? {
        key: "rerun",
        label: taskResult?.completion_state === "partial"
          ? "▶ Continue Task"
          : "↺ Rerun Task",
      }
      : null,
    canCancelNode ? { key: "cancel", label: "✕ Cancel Task" } : null,
    canDeleteNode
      ? { key: "delete", label: "Delete Task", danger: true }
      : null,
  ].filter((item) => Boolean(item) && !isReadOnlyPlanningNode) as Array<{ key: string; label: string; danger?: boolean }>;

  const handleStyle = {
    background: "#94a3b8",
    border: "none",
    width: 8,
    height: 8,
  };
  const detailsPopoverWidth = 360;
  const detailsPopoverMaxWidth = "calc(100vw - 32px)";

  return (
    <>
      <Handle type="target" position={Position.Left} style={handleStyle} />
      {detailsPinned && ctx.drawerHost.current && <Drawer
        open mask={false} closable={false} width="min(600px, 100%)" zIndex={940}
        rootClassName="task-center-drawer" getContainer={ctx.drawerHost.current}
        rootStyle={{ position: 'absolute' }} onClose={closeDetails}
        title={isReadOnlyPlanningNode ? 'Candidate task details' : 'Task details'}
        extra={<Button type="text" icon={<CloseOutlined />} aria-label="Close task details"
          onClick={closeDetails} />}
      >
        <CanvasTaskDetails node={node} folder={ctx.projectPath} base={ctx.apiBaseUrl} pinned
          command={cardCommand} render={renderPlanDetails} />
      </Drawer>}
      <Popover
        zIndex={930}
        content={<div className="nodrag nopan nowheel" style={{ maxHeight: '45vh', overflow: 'auto' }}>
          <CanvasTaskDetails node={node} folder={ctx.projectPath} base={ctx.apiBaseUrl} pinned={false}
            render={renderPlanDetails} />
          <Button data-bio-help="canvas.details" type="link" size="small" onClick={openDetails}>
            Open details
          </Button>
        </div>}
        open={detailsOpen && !dragging && !ctx.pinnedDetailsNodeId}
        fresh
        onOpenChange={open => {
          if (!dragging && !detailsPinned && !ctx.pinnedDetailsNodeId) setDetailsOpen(open);
        }}
        trigger={['hover']}
        mouseEnterDelay={0.35}
        mouseLeaveDelay={0.2}
        placement="right"
        overlayStyle={{ width: detailsPopoverWidth, maxWidth: detailsPopoverMaxWidth }}
        overlayInnerStyle={{ maxWidth: detailsPopoverMaxWidth }}
      >
        <div
          className={cardClassName}
          onClickCapture={() => ctx.onFocusRelationships(node.id)}
          style={{
            width: densityConfig.minWidth,
            maxWidth: densityConfig.minWidth,
            minHeight: densityConfig.minHeight,
            padding: densityConfig.padding,
            fontSize: densityConfig.metaSize,
            boxSizing: "border-box",
            opacity: planningOpacity,
            ...(completedPalette ? {
              "--task-completed-specialist-background": completedPalette.background,
              "--task-completed-specialist-border": completedPalette.border,
              "--task-completed-specialist-shadow": completedPalette.shadow,
            } as React.CSSProperties : {}),
          }}
          onClick={() => {
            if (!isExecutionAction) {
              openDetails();
              if (!isReadOnlyPlanningNode) onNodeClick?.(node);
            }
          }}
          onDoubleClick={event => {
            if (!isExecutionAction || (event.target as HTMLElement).closest('button, a, input, summary, .nodrag')) return;
            event.stopPropagation();
            openDetails();
          }}
        >
          {/* Title row */}
          <div
            style={{
              fontWeight: "bold",
              color: "#333",
              fontSize: densityConfig.titleSize,
              marginBottom: 8,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 10,
            }}
          >
            <span
              style={{
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "normal",
                display: "-webkit-box",
                WebkitLineClamp: 2,
                WebkitBoxOrient: "vertical",
                lineHeight: 1.25,
                wordBreak: "break-word",
                overflowWrap: "anywhere",
                flex: 1,
                minWidth: 0,
              }}
            >
              {node.task_no ? `${node.task_no} · ` : ''}{node.task_title || node.label}
            </span>
            {cardAction && <TaskRunningIndicator action={cardAction} compact={graphDensity === 'mini'} />}
            {isExecutionAction ? <span style={{ color: '#64748b', fontSize: 11, flexShrink: 0 }}>v{node.delivery_version || 1}</span> : Number(node.contract_revision || 1) > 1 && (
              <span
                title="This task has been revised"
                style={{ color: "#2563eb", fontSize: 10, flexShrink: 0 }}
              >
                r{Number(node.contract_revision || 1)}
              </span>
            )}
            {isSuccess && !updateView.retained && taskResult?.completion_state !== "partial" && (
              needsRerun
                ? <AlertOutlined style={{ color: "#d97706", flexShrink: 0 }} />
                : <CheckCircleOutlined
                  style={{ color: "#10b981", flexShrink: 0 }}
                />
            )}
            {isSuccess && taskResult?.completion_state === "partial" && (
              <AlertOutlined style={{ color: "#d97706", flexShrink: 0 }} />
            )}
            {isError && !updateView.retained && (
              <ExclamationCircleOutlined
                style={{ color: "#ef4444", flexShrink: 0 }}
              />
            )}
            {isCancelled && !updateView.retained && (
              <StopOutlined style={{ color: "#64748b", flexShrink: 0 }} />
            )}
          </div>

          {/* Keep one state and one owner on the card; inspect details in the panel. */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              flexWrap: 'wrap',
              fontSize: densityConfig.metaSize,
              marginBottom: 6,
            }}
          >
            <span
              title={cardStatusLabel}
              style={{
                color: updateView.retained ? (isError ? '#b45309' : '#2563eb') : needsRerun || (isSuccess && taskResult?.completion_state === "partial") ? "#b45309" : isSuccess ? "#047857" : isRunning ? "#0369a1" : "#64748b",
                background: updateView.retained ? (isError ? '#fffbeb' : '#eff6ff') : needsRerun || (isSuccess && taskResult?.completion_state === "partial") ? "#fffbeb" : isSuccess ? "#ecfdf5" : isRunning ? "#eff6ff" : "#f8fafc",
                padding: "3px 7px",
                borderRadius: 999,
                fontWeight: 600,
                maxWidth: '100%',
                boxSizing: 'border-box',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {cardStatusLabel}
            </span>
            <span title={isReadOnlyPlanningNode ? 'Planning candidate' : getNodeWorkerName(node)} style={{ color: "#64748b", minWidth: 0, maxWidth: '100%', overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              <UserOutlined style={{ marginRight: 4 }} />
              {isReadOnlyPlanningNode ? "Planning candidate" : getNodeWorkerName(node)}
            </span>
          </div>

          {isSuccess && !updateView.retained && updateView.candidateCount > 0 ? <Tag color="blue" style={{ maxWidth: '100%', whiteSpace: 'normal', marginInlineEnd: 0 }}>New results · {updateView.candidateCount}</Tag> : null}
          {node.authority !== 'mapcore' && <TaskProposalReviewButton card status={updateView.planningStatus} runId={updateView.planningRunId}
            error={updateView.planningError} onReview={id => requestCardCommand('review-proposal', id)} />}

          {cardAction && <TaskProgress action={cardAction} onTools={() => onNodeClick?.(node)} />}

          {graphDensity !== "mini" && !isExecutionAction && node.objective ? (
            <div className="task-card-aim">
              <strong>Task Aim</strong>
              <span>{node.objective}</span>
            </div>
          ) : null}

          {graphDensity !== "mini" && isReadOnlyPlanningNode && (node.start_condition || node.skip_condition) ? (
            <div className="task-card-gates">
              {node.start_condition ? <span><strong>Start:</strong>{node.start_condition}</span> : null}
              {node.skip_condition ? <span><strong>Redirect:</strong>{node.skip_condition}</span> : null}
            </div>
          ) : null}


          {graphDensity !== "mini" && !isExecutionAction && showsCompleted && cardOutcome ? (
            <div
              style={{
                marginTop: 8,
                padding: "7px 0 0",
                borderTop: "1px solid #e2e8f0",
                color: "#334155",
                lineHeight: 1.4,
              }}
            >
              <div
                style={{
                  display: "-webkit-box",
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: "vertical",
                  overflow: "hidden",
                  wordBreak: "break-word",
                }}
              >
                {cardOutcome}
              </div>
            </div>
          ) : null}

          {graphDensity !== "mini" && !isExecutionAction && !isSuccess && inputItems.length > 0 ? (
            <div style={{ marginTop: 8, fontSize: 11, color: inputManifest?.status === "missing" ? "#b91c1c" : "#475569" }}>
              <strong>Inputs:</strong> {inputItems.length}  data objects · {inputManifest?.status === "ready" ? "Resolved" : inputManifest?.status === "missing" ? "Missing inputs" : "Waiting for upstream inputs"}
            </div>
          ) : null}

          {graphDensity !== "mini" && !isExecutionAction && !taskResult && (outputs.length > 0 || evidence.length > 0 || expectedOutputs.length > 0) && (
            <div
              style={{
                marginTop: 8,
                width: "100%",
                fontSize: 11,
                color: outputs.length || evidence.length ? "#047857" : "#64748b",
                lineHeight: 1.35,
              }}
            >
              {!isAwaitingActionConfirmation && (outputs.length > 0 || evidence.length > 0) ? (
                <>
                  <strong>Output:</strong> {evidenceCount} item{evidenceCount > 1 ? "s" : ""}
                </>
              ) : (
                <>
                  <strong>Expected:</strong> {expectedOutputs.length} item{expectedOutputs.length > 1 ? "s" : ""}
                </>
              )}
            </div>
          )}

          {/* Status / run control */}
          {!isExecutionAction && <div className="nodrag nopan" style={{ marginTop: 12, fontSize: 12, fontWeight: 500 }}>
            {isWaitingApproval && (
              <span
                style={{
                  color: "#d48806",
                  display: "flex",
                  alignItems: "center",
                }}
              >
                <AlertOutlined style={{ marginRight: 6 }} />
                {graphDensity === "mini" ? "Approval" : "Waiting for approval"}
              </span>
            )}
            {canShowRunButton && (
              <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Button
                  size="small"
                  type="primary"
                  shape="circle"
                  icon={<CaretRightOutlined />}
                  style={{
                    background: "#38bdf8",
                    borderColor: "#38bdf8",
                    minWidth: 28,
                    width: 28,
                    height: 28,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                  onClick={(e) => {
                    e.stopPropagation();
                    onRunNode(node);
                  }}
                />
                <span
                  style={{ color: "#38bdf8", fontSize: densityConfig.metaSize }}
                >
                  {graphDensity === "mini"
                    ? "Run"
                    : willAutoInstall
                      ? `Install ${autoInstallPackageNames.join(", ")} then run`
                      : "Click ▶ to start"}
                </span>
              </span>
            )}
            {isQueued && (
              <span
                style={{
                  color: "#1890ff",
                  display: "flex",
                  alignItems: "center",
                }}
              >
                <LoadingOutlined spin style={{ marginRight: 6 }} />
                Queued...
              </span>
            )}
            {isRunning && !isQueued && isWorkflowPaused && (
              <span
                style={{
                  color: "#722ed1",
                  display: "flex",
                  alignItems: "center",
                }}
              >
                <PauseCircleOutlined style={{ marginRight: 6 }} />
                Paused — click ▶ to resume
              </span>
            )}
            {isRunning && !isQueued && !isWorkflowPaused && (
              <span
                style={{
                  color: "#0ea5e9",
                  display: "flex",
                  alignItems: "center",
                }}
              >
                {node.pause_state === 'paused' ? <PauseCircleOutlined style={{ marginRight: 6 }} /> : <LoadingOutlined spin style={{ marginRight: 6 }} />}
                {pauseLabel || "Running"}
              </span>
            )}
            {isSuccess && (
              <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {!isExecutionAction && (
                  <Tooltip title="Re-run task">
                    <Button
                      size="small"
                      shape="circle"
                      icon={<ReloadOutlined />}
                      style={{
                        borderColor: "#10b981",
                        color: "#10b981",
                        minWidth: 28,
                        width: 28,
                        height: 28,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRunNode(node);
                      }}
                    />
                  </Tooltip>
                )}
                <span
                  style={{ color: "#10b981", fontSize: densityConfig.metaSize }}
                >
                  Completed
                </span>
              </span>
            )}
            {isError && (
              <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {!isExecutionAction && (
                  <Tooltip title="Retry task">
                    <Button
                      size="small"
                      type="primary"
                      danger
                      shape="circle"
                      icon={<CaretRightOutlined />}
                      style={{
                        minWidth: 28,
                        width: 28,
                        height: 28,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRunNode(node);
                      }}
                    />
                  </Tooltip>
                )}
                <span
                  style={{ color: "#ef4444", fontSize: densityConfig.metaSize }}
                >
                  {updateView.retained ? "Update failed; original remains available" : isExecutionAction ? "Failed" : "Failed — click to retry"}
                </span>
              </span>
            )}
            {isCancelled && (
              <span
                style={{
                  color: "#64748b",
                  display: "flex",
                  alignItems: "center",
                }}
              >
                <StopOutlined style={{ marginRight: 6 }} />
                Cancelled
              </span>
            )}
            {isReadOnlyPlanningNode && (
              <span className="task-card-planning-note">
                {isSuperseded ? "Retained for planning audit" : "Wait for upstream results before deciding whether to run"}
              </span>
            )}
            {isBlocked && !isReadOnlyPlanningNode && (
              <span className="task-card-planning-note">Waiting for dependencies or required inputs</span>
            )}
          </div>}

          {/* Approval */}
          {isWaitingApproval && !isReadOnlyPlanningNode && (
            <Space className="nodrag nopan" size={8} style={{ marginTop: 10 }}>
              <Button
                size="small"
                type="primary"
                onClick={(e) => {
                  e.stopPropagation();
                  onApproveNode(node, "APPROVE");
                }}
              >
                Approve
              </Button>
              <Button
                size="small"
                danger
                onClick={(e) => {
                  e.stopPropagation();
                  onApproveNode(node, "REJECT");
                }}
              >
                Reject
              </Button>
            </Space>
          )}

          {/* Action buttons */}
          {(!isExecutionAction || isReadOnlyPlanningNode) && <Button data-bio-help="canvas.details" className="nodrag nopan" type="link" size="small"
            onClick={event => { event.stopPropagation(); openDetails(); }} style={{ padding: 0 }}>Details</Button>}
          {!isReadOnlyPlanningNode ? <div
            className="task-card-actions nodrag nopan"
            onClick={(e) => e.stopPropagation()}
          >
            {isExecutionAction && ['running', 'paused', 'reviewing'].includes(actionStatus) && node.execution_mode === 'tool_loop' && (
              <Button size="small" loading={controlBusy} disabled={!!node.cancel_requested || (!!pauseLabel && !actionPaused)}
                data-bio-help={actionPaused ? 'canvas.continue' : 'canvas.pause'}
                icon={actionPaused ? <PlayCircleOutlined /> : <PauseCircleOutlined />}
                onClick={async () => {
                  setControlBusy(true);
                  try { await onNodePause(node); } finally { setControlBusy(false); }
                }}>
                {actionPaused ? "Continue" : pauseLabel || "Pause"}
              </Button>
            )}
            {isExecutionAction ? <>
              {isAwaitingActionConfirmation && <Button data-bio-help="canvas.run" size="small" type="primary" disabled={waitingForInputs} onClick={() => requestCardCommand('start')}>Run</Button>}
              {isAwaitingActionConfirmation && <Button data-bio-help="canvas.edit" size="small" onClick={() => requestCardCommand('edit-plan')}>Edit</Button>}
              {node.authority !== 'mapcore' && ['confirmed', 'queued_resources'].includes(node.action_status || '') && !node.dispatch_id &&
                <Button data-bio-help="canvas.withdraw" size="small" onClick={() => requestCardCommand('withdraw')}>Withdraw start</Button>}
              {['cancelled', 'interrupted'].includes(actionStatus) && node.result_status !== 'discarded' &&
                <Button data-bio-help="canvas.resume" size="small" type="primary" disabled={!!node.cancel_requested} onClick={() => requestCardCommand('checkpoint')}>Resume</Button>}
              {node.authority === 'mapcore' && ['confirmed', 'queued_resources', 'queued', 'running', 'reviewing', 'paused', 'stopping', 'cancelled', 'interrupted'].includes(actionStatus) && node.execution_run_id &&
                <Button size="small" danger loading={!!node.cancel_requested}
                  disabled={!!node.cancel_requested || actionStatus === 'stopping'}
                  data-bio-help={node.cancel_requested ? 'canvas.cancelling' : 'canvas.cancel'}
                  onClick={() => requestCardCommand('cancel-run')}>{node.cancel_requested ? 'Cancelling' : 'Cancel run'}</Button>}
              {cardPhase === 'after' && <Button size="small" type="text" className="task-open-results"
                data-bio-help={hasIssue ? 'canvas.issue' : 'canvas.outputs'}
                onClick={() => requestCardCommand(hasIssue ? 'activity' : 'results')}>
                {hasIssue ? 'View issue' : node.result_status === 'discarded' ? 'View details' : 'View results'}
              </Button>}
              <Dropdown trigger={['click']} menu={{ items: [
                  ...(cardPhase === 'after' ? [
                    { key: 'modify', 'data-bio-help': 'canvas.update', label: 'Update', onClick: () => requestCardCommand('modify') },
                  ] : []),
                  { key: 'plan', 'data-bio-help': 'canvas.plan', label: 'Plan and inputs', onClick: () => requestCardCommand('plan') },
                  ...(!isAwaitingActionConfirmation ? [
                    { key: 'tools', 'data-bio-help': 'canvas.tools', label: 'Tool Calls', onClick: () => onNodeClick?.(node) },
                  ] : []),
                  ...(isAwaitingActionConfirmation ? [
                    { key: 'regenerate', 'data-bio-help': 'canvas.regenerate', label: 'Regenerate', onClick: () => requestCardCommand('regenerate') },
                    ...(node.authority === 'mapcore' ? [{ key: 'discard-plan', 'data-bio-help': 'canvas.rejectPlan', label: 'Reject plan', disabled: !canRejectPlan,
                      onClick: () => requestCardCommand('discard-plan') }] : []),
                  ] : []),
                  ...(cardPhase === 'after' ? [
                    { type: 'divider' as const },
                    ...(node.authority === 'mapcore' ? [{ key: 'discard-run', 'data-bio-help': 'canvas.rejectResults', label: 'Reject results', danger: true,
                      onClick: () => requestCardCommand('discard-run') }] : []),
                    { key: 'delete', 'data-bio-help': 'canvas.delete', label: 'Delete entire task', danger: true, onClick: () => requestCardCommand('delete') },
                  ] : []),
                ] }}><Button data-bio-help="canvas.actions" type="text" size="small" icon={<MoreOutlined />} aria-label="Task actions" /></Dropdown>
            </> : graphDensity === "full" ? (
              <>
                {canResumeFromNode && (
                  <Tooltip title="Resume workflow ▶">
                    <Button
                      size="small"
                      type="primary"
                      icon={<PlayCircleOutlined />}
                      loading={runControlLoading}
                      onClick={() => onResumeRun()}
                    />
                  </Tooltip>
                )}
                {canPauseNode && !isWorkflowPaused && (
                  <Tooltip title="Pause workflow ⏸">
                    <Button
                      size="small"
                      icon={<PauseCircleOutlined />}
                      onClick={() => onNodePause(node)}
                    />
                  </Tooltip>
                )}
                {canRerunNode && (
                  <Tooltip title="Rerun task ↺">
                    <Button
                      size="small"
                      icon={<ReloadOutlined />}
                      onClick={() => onRunNode(node)}
                    />
                  </Tooltip>
                )}
                {canCancelNode && (
                  <Tooltip title="Cancel task ✕">
                    <Button
                      size="small"
                      danger
                      icon={<StopOutlined />}
                      onClick={() => onNodeCancel(node)}
                    />
                  </Tooltip>
                )}
                {canDeleteNode && (
                  <Popconfirm
                    disabled={isExecutionAction}
                    title="Delete this task?"
                    description={isExecutionAction ? "The task, original results, and all execution folders will move to trash and can be restored. Downstream tasks will not be deleted." : 'This task and all downstream dependents will be removed.'}
                    okText="Delete"
                    okButtonProps={{ danger: true }}
                    cancelText="Cancel"
                    onConfirm={() => onNodeDelete(node)}
                  >
                    <Tooltip title="Delete task">
                      <Button
                        size="small"
                        danger
                        ghost
                        icon={<DeleteOutlined />}
                        onClick={(e) => { e.stopPropagation(); if (isExecutionAction) onNodeDelete(node); }}
                      />
                    </Tooltip>
                  </Popconfirm>
                )}
                {onQuoteNode && (
                  <Dropdown
                    trigger={["click"]}
                    menu={{
                      items: [{ key: "quote", label: "💬 Quote in Specialist chat" }],
                      onClick: ({ key, domEvent }) => {
                        domEvent.stopPropagation();
                        if (key === "quote") onQuoteNode?.(node);
                      },
                    }}
                  >
                    <Button
                      size="small"
                      icon={<MoreOutlined />}
                      onClick={(e) => e.stopPropagation()}
                    />
                  </Dropdown>
                )}
              </>
            ) : (
              compactItems.length > 0 && (
                <Dropdown
                  trigger={["click"]}
                  menu={{
                    items: compactItems,
                    onClick: ({ key, domEvent }) => {
                      domEvent.stopPropagation();
                      if (key === "quote") onQuoteNode?.(node);
                      else if (key === "resume") onResumeRun();
                      else if (key === "pause") onNodePause(node);
                      else if (key === "rerun") onRunNode(node);
                      else if (key === "cancel") onNodeCancel(node);
                      else if (key === "delete") onNodeDelete(node);
                    },
                  }}
                >
                  <Button
                    size="small"
                    icon={<MoreOutlined />}
                    onClick={(e) => e.stopPropagation()}
                  >
                    Actions
                  </Button>
                </Dropdown>
              )
            )}
          </div> : null}
        </div>
      </Popover>
      <Handle type="source" position={Position.Right} style={handleStyle} />
    </>
  );
};

const nodeTypes = { task: React.memo(TaskFlowNode) };
const edgeTypes = { taskDependency: TaskDependencyEdge };

// ── Inner component (needs ReactFlowProvider) ─────────────────────────────────

const PlanGraphInner: React.FC<PlanGraphProps> = ({
  plan,
  projectPath,
  apiBaseUrl,
  onOpenInput,
  nodeStatuses,
  onRunNode,
  onApproveNode,
  getNodeWorkerName,
  getNodeWorkerOptions,
  getNodeWorkerRecommendation,
  onBindNodeWorker,
  onAcceptNodeRecommendation,
  onSkipNodeRecommendation,
  onAddWorkerFromCenter,
  nodeBindingLoadingMap,
  workerRecommendationLoading = false,
  onClearPlan,
  onNodeClick,
  onQuoteNode,
  activeNodeId,
  onNodePause,
  onNodeCancel,
  onNodeDelete,
  onPauseRun,
  onResumeRun,
  onCancelRun,
  runControlLoading,
  executionMode,
  onExecutionModeChange,
  runState,
  collapsed,
  onToggleCollapse,
  renderPlanDetails,
  canvasMode = false,
  emptyCanvas,
}) => {
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [bindingNodeId, setBindingNodeId] = useState<string | null>(null);
  const [rfNodes, setRfNodes, onNodesChange] = useNodesState([]);
  const [rfEdges, setRfEdges, onEdgesChange] = useEdgesState([]);
  const [relationNodeId, setRelationNodeId] = useState<string | null>(null);
  const drawerHost = useRef<HTMLDivElement>(null);
  const [pinnedDetailsNodeId, setPinnedDetailsNodeId] = useState<string | null>(null);
  useEffect(() => { setRelationNodeId(null); setPinnedDetailsNodeId(null); }, [projectPath]);
  const focusNode = useCallback((node: PlanGraphNodeLike) => {
    setRelationNodeId(node.id);
    onNodeClick?.(node);
  }, [onNodeClick, setRelationNodeId]);
  const { fitView, setViewport, setCenter, getNode } = useReactFlow();
  const restoredProject = useRef<string>();
  const initialView = useMemo(() => workspaceView(projectPath), [projectPath]);
  const [historySelection, setHistorySelection] = useState<{
    actionId: string; currentExecutionRunId?: string; run: TaskSourceRun;
  } | null>(null);
  useEffect(() => {
    setHistorySelection(null);
    const selectHistory = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (!projectPath || detail?.projectPath !== projectPath) return;
      if (detail.run) setHistorySelection(detail);
      else setHistorySelection((previous) => previous?.actionId === detail.actionId ? null : previous);
    };
    window.addEventListener('task-run-selected', selectHistory);
    return () => window.removeEventListener('task-run-selected', selectHistory);
  }, [projectPath]);

  // Preserve user-dragged positions so layout doesn't jump on re-render
  const userPosRef = useRef<Record<string, { x: number; y: number }>>({});
  useEffect(() => {
    restoredProject.current = undefined;
    userPosRef.current = { ...initialView.positions };
  }, [initialView]);
  const handleNodesChange = useCallback((changes: NodeChange[]) => {
    rememberTaskPositions(userPosRef.current, changes);
    onNodesChange(changes);
  }, [onNodesChange]);

  const normalizedRunState = (runState || "").toUpperCase();
  const layoutFor = useMemo(() => createTaskLayoutCache(), [projectPath]);
  const displaySources = useMemo(() => createTaskSourceResolver(
    Array.isArray(plan?.nodes) ? plan.nodes : [],
  ), [plan?.nodes]);
  const graphPlanNodes = useMemo<PlanGraphNodeLike[]>(() => {
    const formalNodes = Array.isArray(plan?.nodes) ? plan!.nodes : [];
    const visibleFormalNodes = formalNodes.filter((node) =>
      isTaskCanvasVisible(node, nodeStatuses[node.id], taskUpdateView(node).retained));
    const doneIds = new Set(
      formalNodes
        .filter((node) => ["success", "done", "completed", "succeeded"].includes(
          String(nodeStatuses[node.id] || node.status || "").trim().toLowerCase(),
        ))
        .map((node) => node.id),
    );
    const normalizedFormalNodes = visibleFormalNodes.map((node) => {
      const status = String(nodeStatuses[node.id] || node.status || "").trim().toLowerCase();
      const dependencies = Array.isArray(node.dependencies) ? node.dependencies.filter(Boolean) : [];
      const dependenciesReady = dependencies.every((dependencyId) => doneIds.has(dependencyId));
      const inferredGraphState: PlanGraphNodeLike["graph_state"] = node.graph_state
        || (["success", "done", "completed", "succeeded"].includes(status)
          ? "completed"
          : ["running", "queued", "waiting approval", "waiting_approval"].includes(status)
            ? "current"
            : status === "blocked" || !dependenciesReady
              ? "blocked"
              : "ready");
      const selectedRun = historySelection?.actionId === (node.action_id || node.id)
        && historySelection.currentExecutionRunId === node.execution_run_id ? historySelection.run : null;
      // Baseline edges are visual provenance only. Readiness above still uses
      // the current execution's real dependencies, even while viewing history.
      return { ...node, dependencies: displaySources(node, selectedRun), graph_state: inferredGraphState };
    });

    return normalizedFormalNodes;
  }, [plan?.nodes, nodeStatuses, historySelection, displaySources]);

  const nodeIds = useMemo(() => graphPlanNodes.map(node => node.id), [graphPlanNodes]);
  // When the selected card is removed, it must not keep suppressing every
  // other hover preview or reopen a stale detail panel on the next refresh.
  useEffect(() => {
    if (!plan) return;
    if (pinnedDetailsNodeId && !nodeIds.includes(pinnedDetailsNodeId)) setPinnedDetailsNodeId(null);
    if (relationNodeId && !nodeIds.includes(relationNodeId)) setRelationNodeId(null);
  }, [plan, nodeIds, pinnedDetailsNodeId, relationNodeId]);
  const focusedId = useMemo(() => relationNodeId && nodeIds.includes(relationNodeId)
    ? relationNodeId : null, [nodeIds, relationNodeId]);
  // Selection is presentation only: no layout rebuild, task write, or network request.
  const displayEdges = useMemo(() => taskDependencyEdges(rfEdges, focusedId), [rfEdges, focusedId]);

  const nodeCount = graphPlanNodes.length;
  const graphDensity: "full" | "compact" | "mini" =
    nodeCount >= 16 ? "mini" : nodeCount >= 9 ? "compact" : "full";
  const densityConfig = useMemo(
    () => getDensityConfig(graphDensity),
    [graphDensity],
  );

  const canPause =
    normalizedRunState === "RUNNING" ||
    normalizedRunState === "WAITING_APPROVAL";
  const canResume = normalizedRunState === "PAUSED";
  const canCancel = ["RUNNING", "WAITING_APPROVAL", "PAUSED", "READY"].includes(
    normalizedRunState,
  );
  const showRunControl = canPause || canResume;

  const runStateLabel = (() => {
    if (!plan) return "Waiting for plan";
    if (!normalizedRunState) return "Ready to run";
    if (normalizedRunState === "RUNNING") return "Running";
    if (normalizedRunState === "WAITING_APPROVAL")
      return "Waiting for approval";
    if (normalizedRunState === "SUCCEEDED") return "Run succeeded";
    if (normalizedRunState === "FAILED") return "Run failed";
    if (normalizedRunState === "PAUSED") return "Paused";
    if (normalizedRunState === "CANCELLED") return "Cancelled";
    return normalizedRunState;
  })();

  const runStateColor = (() => {
    if (!plan) return "#999";
    if (normalizedRunState === "RUNNING") return "#1890ff";
    if (normalizedRunState === "WAITING_APPROVAL") return "#faad14";
    if (normalizedRunState === "SUCCEEDED") return "#52c41a";
    if (normalizedRunState === "FAILED") return "#ff4d4f";
    if (normalizedRunState === "PAUSED") return "#722ed1";
    if (normalizedRunState === "CANCELLED") return "#8c8c8c";
    return "#1890ff";
  })();

  const hasTasks = nodeIds.length > 0;
  // Include roster changes for the worker selector, but keep them out of layout.
  useEffect(() => {
    if (!graphPlanNodes.length) {
      setRfNodes([]);
      setRfEdges([]);
      return;
    }
    const planNodes = graphPlanNodes;

    // Only resolved dependencies between visible cards can produce an edge.
    const nodeById = new Map<string, PlanGraphNodeLike>(
      planNodes.map((node): [string, PlanGraphNodeLike] => [node.id, node]),
    );
    const edges: Edge[] = [];
    planNodes.forEach((n) => {
      (n.dependencies || []).forEach((depId) => {
        const sourceNode = nodeById.get(depId);
        if (sourceNode) {
          const planningEdge = Boolean(sourceNode.read_only || n.read_only);
          const remediationEdge = Boolean(
            n.remediation?.source_task_id === depId,
          );
          edges.push({
            id: `${depId}→${n.id}`,
            source: depId,
            target: n.id,
            type: "smoothstep",
            animated: false,
            label: remediationEdge ? "Validate / fill gaps" : undefined,
            ariaLabel: `${sourceNode.task_no || depId} → ${n.task_no || n.id} · Data source`,
            data: { planningEdge, remediationEdge },
            style: {
              stroke: remediationEdge
                ? "#d97706"
                : planningEdge
                  ? "#b8c1ce"
                  : "#94a3b8",
              strokeWidth: planningEdge ? 1.5 : 2,
              strokeDasharray: planningEdge || remediationEdge ? "5 5" : undefined,
            },
          });
        }
      });
    });

    // Clear user positions if plan is completely new (all new node IDs)
    const isWholeNewPlan = !planNodes.some((n) => userPosRef.current[n.id]);
    if (planNodes.length && isWholeNewPlan) userPosRef.current = {};

    const layout = layoutFor(nodeIds, edges, graphDensity,
      () => layoutTaskGraph(nodeIds, edges, NODE_W, graphHeight(planNodes, graphDensity),
        () => buildDagreLayout(planNodes, edges, graphDensity)));
    const nodes: Node[] = planNodes.map((n) => ({
      id: n.id,
      type: "task",
      position: userPosRef.current[n.id] ?? layout[n.id] ?? { x: 0, y: 0 },
      data: { node: n, workerOptions: getNodeWorkerOptions(n) },
      draggable: true,
    }));

    setRfNodes(previous => refreshTaskNodes(previous, nodes, userPosRef.current));
    setRfEdges(previous => previous.length === edges.length && edges.every((edge, index) => {
      const old = previous[index];
      return old.source === edge.source && old.target === edge.target && old.ariaLabel === edge.ariaLabel
        && old.data?.planningEdge === edge.data.planningEdge && old.data?.remediationEdge === edge.data.remediationEdge;
    }) ? previous : edges);
  }, [graphPlanNodes, nodeIds, graphDensity, layoutFor, getNodeWorkerOptions, setRfEdges, setRfNodes]);

  useEffect(() => {
    if (!hasTasks || restoredProject.current === (projectPath || '')) return;
    const timer = window.setTimeout(() => {
      restoredProject.current = projectPath || '';
      if (initialView.viewport) setViewport(initialView.viewport);
      else fitView({ padding: 0.12, duration: 0 });
    }, 60);
    return () => window.clearTimeout(timer);
  }, [projectPath, hasTasks, initialView, fitView, setViewport]);

  useEffect(() => {
    const focus = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (!projectPath || detail?.project !== projectPath) return;
      const node = getNode(detail.id);
      if (!node) return;
      setRelationNodeId(node.id);
      setPinnedDetailsNodeId(detail.open ? node.id : null);
      setCenter(node.position.x + (node.width || 240) / 2, node.position.y + (node.height || 200) / 2,
        { zoom: 1, duration: 220 });
    };
    window.addEventListener('biogpt:focus-task', focus);
    return () => window.removeEventListener('biogpt:focus-task', focus);
  }, [projectPath, setCenter, getNode]);

  const onNodeDragStop = useCallback((_: any, node: Node) => {
    userPosRef.current[node.id] = node.position;
    saveView(projectPath, { positions: userPosRef.current });
  }, [projectPath]);

  // Fullscreen keyboard shortcut
  useEffect(() => {
    if (!isFullscreen) return;
    const prev = document.body.style.overflow;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setIsFullscreen(false);
    };
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prev;
      window.removeEventListener("keydown", onKey);
    };
  }, [isFullscreen]);

  const ctxValue = useMemo<GraphCtxValue>(
    () => ({
      projectPath,
      apiBaseUrl,
      onOpenInput,
      normalizedRunState,
      graphDensity,
      densityConfig,
      activeNodeId,
      drawerHost,
      pinnedDetailsNodeId,
      setPinnedDetailsNodeId,
      onFocusRelationships: setRelationNodeId,
      bindingNodeId,
      setBindingNodeId,
      nodeStatuses,
      nodeBindingLoadingMap,
      workerRecommendationLoading,
      runControlLoading,
      onRunNode,
      onApproveNode,
      onNodeClick: focusNode,
      onQuoteNode,
      onBindNodeWorker,
      onNodePause,
      onNodeCancel,
      onNodeDelete,
      onResumeRun,
      onPauseRun,
      getNodeWorkerName,
      getNodeWorkerOptions,
      getNodeWorkerRecommendation,
      onAcceptNodeRecommendation,
      onSkipNodeRecommendation,
      onAddWorkerFromCenter,
      renderPlanDetails,
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }),
    [
      projectPath,
      apiBaseUrl,
      onOpenInput,
      normalizedRunState,
      graphDensity,
      densityConfig,
      activeNodeId,
      pinnedDetailsNodeId,
      bindingNodeId,
      nodeStatuses,
      nodeBindingLoadingMap,
      workerRecommendationLoading,
      runControlLoading,
      onRunNode,
      onApproveNode,
      focusNode,
      onQuoteNode,
      onBindNodeWorker,
      onNodePause,
      onNodeCancel,
      onNodeDelete,
      onResumeRun,
      onPauseRun,
      getNodeWorkerName,
      getNodeWorkerOptions,
      getNodeWorkerRecommendation,
      onAcceptNodeRecommendation,
      onSkipNodeRecommendation,
      onAddWorkerFromCenter,
      renderPlanDetails,
    ],
  );

  return (
    <div
      ref={drawerHost}
      className={`graph-section plan-graph-container ${collapsed ? "is-collapsed" : ""} ${isFullscreen ? "is-fullscreen" : ""}`}
      style={{ height: "100%", minHeight: 0, position: isFullscreen ? "fixed" : "relative" }}
    >
      {/* ── Header toolbar (unchanged) ── */}
      {!canvasMode && (
        <div className="graph-header" style={{ background: "#ffffff" }}>
          <h3>
            <ProjectOutlined style={{ marginRight: 8, color: "#38bdf8" }} />{" "}
            Plan Strategy
          </h3>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <Tag color="default">Layout {graphDensity}</Tag>
            <select
              style={{
                fontSize: 12,
                padding: "2px 6px",
                borderRadius: 4,
                border: "1px solid #d9d9d9",
                cursor: "pointer",
              }}
              value={executionMode}
              onChange={(e) =>
                onExecutionModeChange(
                  e.target.value === "manual" ? "manual" : "auto",
                )
              }
            >
              <option value="auto">Auto</option>
              <option value="manual">Manual</option>
            </select>
            <Tooltip title={collapsed ? "Expand panel" : "Collapse panel"}>
              <Button
                type="text"
                size="small"
                icon={<CaretRightOutlined rotate={collapsed ? 0 : 90} />}
                onClick={onToggleCollapse}
              />
            </Tooltip>
            <Tooltip
              title={isFullscreen ? "Exit fullscreen (Esc)" : "Fullscreen"}
            >
              <Button
                type="text"
                size="small"
                icon={
                  isFullscreen ? (
                    <FullscreenExitOutlined />
                  ) : (
                    <FullscreenOutlined />
                  )
                }
                onClick={() => setIsFullscreen((p) => !p)}
              />
            </Tooltip>
            <div
              style={{
                background: plan ? `${runStateColor}22` : "rgba(0,0,0,0.05)",
                color: plan ? runStateColor : "#999",
                border: `1px solid ${plan ? `${runStateColor}66` : "#d9d9d9"}`,
                padding: "4px 10px",
                borderRadius: 12,
                fontSize: 12,
                fontWeight: 500,
              }}
            >
              {runStateLabel}
            </div>
            {plan?.plan_status && (
              <span
                style={{
                  fontSize: 11,
                  color: "#64748b",
                  background: "#f1f5f9",
                  border: "1px solid #e2e8f0",
                  borderRadius: 8,
                  padding: "3px 8px",
                }}
              >
                Plan: <b>{plan.plan_status}</b>
              </span>
            )}
            {plan?.updated_at && (
              <span style={{ fontSize: 10, color: "#94a3b8" }}>
                {new Date(plan.updated_at).toLocaleTimeString()}
              </span>
            )}
            {showRunControl && (
              <Tooltip title={canResume ? "Resume Run ▶" : "Pause Workflow ⏸"}>
                <Button
                  size="small"
                  type={canResume ? "primary" : "default"}
                  icon={
                    canResume ? <PlayCircleOutlined /> : <PauseCircleOutlined />
                  }
                  onClick={canResume ? onResumeRun : onPauseRun}
                  loading={runControlLoading}
                />
              </Tooltip>
            )}
            {canCancel && (
              <Popconfirm
                title="Cancel the current run?"
                description="Queued tasks and subsequent dispatches will stop."
                onConfirm={onCancelRun}
                okText="Confirm"
                cancelText="Cancel"
                disabled={runControlLoading}
              >
                <Tooltip title="Cancel Run ✕">
                  <Button
                    size="small"
                    danger
                    icon={<StopOutlined />}
                    loading={runControlLoading}
                  />
                </Tooltip>
              </Popconfirm>
            )}
            <Tooltip title="Clear plan and team">
              <Popconfirm
                title="Clear the current strategy?"
                description="This removes the current plan and project Specialist roster."
                onConfirm={onClearPlan}
                okText="Confirm"
                cancelText="Cancel"
                disabled={!plan}
              >
                <Button
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  disabled={!plan}
                  size="small"
                />
              </Popconfirm>
            </Tooltip>
          </div>
        </div>
      )}

      {/* ── Canvas ── */}
      {(canvasMode || !collapsed) && (
        <div
          className="graph-canvas"
          style={{
            flex: 1,
            minHeight: 0,
            position: "relative",
            background: "#f8fafc",
          }}
        >
          {canvasMode && nodeCount === 0 && emptyCanvas !== undefined ? emptyCanvas : !plan ? (
            <div
              style={{
                width: "100%",
                height: "100%",
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                color: "#94a3b8",
              }}
            >
              <div style={{ fontSize: 48, marginBottom: 16, opacity: 0.5 }}>
                🧬
              </div>
              <span style={{ fontSize: 14, fontWeight: 500 }}>
                Choose Chat in Team and ask a Specialist for a task plan.
              </span>
            </div>
          ) : (
            <GraphCtx.Provider value={ctxValue}>
              <ReactFlow
                nodes={rfNodes}
                edges={displayEdges}
                onNodesChange={handleNodesChange}
                onEdgesChange={onEdgesChange}
                onNodeDragStop={onNodeDragStop}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onPaneClick={() => setRelationNodeId(null)}
                zoomOnDoubleClick={false}
                defaultViewport={initialView.viewport || { x: 0, y: 0, zoom: 1 }}
                onMoveEnd={(_, viewport) => {
                  if (restoredProject.current === (projectPath || '')) saveView(projectPath, { viewport });
                }}
                minZoom={0.15}
                maxZoom={2}
                nodeDragThreshold={4}
                nodesConnectable={false}
                proOptions={{ hideAttribution: true }}
                style={{ background: "#f8fafc" }}
              >
                <Background
                  variant={BackgroundVariant.Dots}
                  gap={20}
                  size={1}
                  color="#dde3eb"
                />
                <Controls showInteractive={false} />
                {nodeCount >= 8 && (
                  <MiniMap
                    nodeStrokeWidth={3}
                    zoomable
                    pannable
                    style={{
                      background: "#f1f5f9",
                      border: "1px solid #e2e8f0",
                      borderRadius: 8,
                    }}
                  />
                )}
              </ReactFlow>
            </GraphCtx.Provider>
          )}
        </div>
      )}
    </div>
  );
};

// ── Export (wrapped in provider) ──────────────────────────────────────────────

const PlanGraph: React.FC<PlanGraphProps> = (props) => (
  <ReactFlowProvider key={props.projectPath}>
    <PlanGraphInner {...props} />
  </ReactFlowProvider>
);

export default PlanGraph;
