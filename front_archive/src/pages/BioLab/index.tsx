import React, { useState, useEffect, useRef, useCallback } from "react";
import { Socket } from "socket.io-client";
import {
  Input,
  Button,
  message,
  Modal,
  Tag,
  Tooltip,
  Popconfirm,
  Popover,
  Drawer,
  Select,
  Spin,
  Empty,
  Checkbox,
} from "antd";
import {
  DeleteOutlined,
  LeftOutlined,
  MoreOutlined,
  LoadingOutlined,
  UpOutlined,
  DownOutlined,
} from "@ant-design/icons";
import "./index.scss";
import ConsoleTerminal from "./components/ConsoleTerminal";
import WorkerChatDrawer from "./components/WorkerChatDrawer";
import WorkerTrainDrawer from "./components/WorkerTrainDrawer";
import ArtifactPreviewDrawer from "./components/ArtifactPreviewDrawer";
import ProjectFilesFloatPanel from "./components/ProjectFilesFloatPanel";
import CanvasStarter from "./components/CanvasStarter";
import WorkspaceSearch from "./components/WorkspaceSearch";
import WorkspaceGuide from "./components/WorkspaceGuide";
import WorkerMemoryDrawer from "./components/WorkerMemoryDrawer";
import WorkerBindingModal from "./components/WorkerBindingModal";
import GatewayBindingsDrawer from "./components/GatewayBindingsDrawer";
import ProjectMapPanel from "../SpecialistStudio/ProjectMapPanel";
import type {
  ContextTokenStats,
  ExecutionMode,
  ExecutionLog,
  HybridGraphNode,
  Message,
  NodeStatus,
  ReactCell,
  StrategyNode,
  StrategyPlan,
  ToolCallInfo,
  WorkerProfile,
  WorkerChatSessionState,
  WorkerRecommendationEntry,
  WorkerScopeRef,
  WorkerTaskBrief,
} from "./BioLabTypes";

import {
  getPathBaseName,
  getResponsiveOverlayWidth,
  normalizeUiPath,
  renderPlanDetails,
  ToolCallCard,
} from "./BioLabProjectHelpers";
import {
  compressScriptSnippet,
  createMessage,
  makeEmptyWorkerChatSession,
  normalizeContextTokenStats,
  normalizeExecutionSessionAction,
  normalizeExecutionLog,
  normalizeExecutionLogType,
  reconcileExecutionActionSnapshots,
} from "./BioLabRuntimeUtils";
import PlanGraph from "./components/PlanGraph";
import TaskUpdatesProvider from "./components/TaskUpdatesProvider";
import { taskBundleChanged, taskBundleRequest, controlTaskExecution } from "./components/TaskRunToolbar";
import { authoritativeActionNodeStatus } from './TaskLifecycleUtils';
import { canRecycleExecutionAction } from "./TaskLifecycleUtils";
import WorkspaceChatBar from "./components/WorkspaceChatBar";
import { workspaceRoster, chatDraftKey } from "./WorkspaceRoster";
import WorkerRoster from "./components/WorkerRoster";
import { readWorkerTeamResponse } from "./workerTeamResponse";
import { taskWorkerIdentity } from "./WorkerChatStateUtils";
import {
  getRoleAvatar,
  renderBindingSourceTag,
  renderContextTokenSummary,
  renderWorkerDetails,
} from "./components/BioLabUiHelpers";
import { useArtifactsPanel } from "./hooks/useArtifactsPanel";
import { usePlanSync } from "./hooks/usePlanSync";
import { useRuntimeSource } from "./hooks/useRuntimeSource";
import { useWorkerBinding } from "./hooks/useWorkerBinding";
import { useWorkerChat } from "./hooks/useWorkerChat";
import { useExecutionSessionActions } from "./hooks/useExecutionSessionActions";
import { useExecutionSessionState } from "./hooks/useExecutionSessionState";
import { useExecutionSessionPolling } from "./hooks/useExecutionSessionPolling";
import { useProjectBootstrap } from "./hooks/useProjectBootstrap";
import {
  makeEmptyWorkerMemorySnapshot,
  useWorkerMemory,
} from "./hooks/useWorkerMemory";
import {
  readProjectWorkspaceFolder,
  writeProjectWorkspaceFolder,
} from "../../utils/projectWorkspaceStorage";
import { useNavigate } from "react-router";
import { TASK_STUDIO } from "../../routers/pageNavigation";

const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || "").replace(
  /\/$/,
  "",
);
const SOCKET_IO_BASE_URL =
  API_BASE_URL || (typeof window !== "undefined" ? window.location.origin : "");
// Use WebSocket as the primary realtime channel to avoid SSE reconnect storms.
const ENABLE_SSE_FALLBACK = false;
const BioLabPage: React.FC<{
  authority?: string;
  projectName?: string;
  onOverview?: () => void;
  resources?: React.ReactNode;
  onSettingsOpen?: (open: boolean) => void;
}> = ({ authority, projectName, onOverview, resources, onSettingsOpen }) => {
  const navigate = useNavigate();
  // [Step 1] Current working directory (no local cache; user must select manually)
  const [currentFolder, setCurrentFolder] = useState<string>(() => {
    if (typeof window === "undefined") return "";
    try {
      return normalizeUiPath(
        readProjectWorkspaceFolder(),
      );
    } catch {
      return "";
    }
  });
  const [workspaceContextTokens, setWorkspaceContextTokens] =
    useState<ContextTokenStats | null>(null);
  const [currentPlan, setCurrentPlan] = useState<StrategyPlan | null>(null);
  const runtimeImagePromotionModalOpenRef = useRef(false);
  const runtimeImagePromotionPromptedRef = useRef<Record<string, boolean>>({});
  const [savedWorkerTypes, setSavedWorkers] = useState<string[]>([]);
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeStatus>>(
    {},
  );
  const [hybridNodeStates, setHybridNodeStates] = useState<
    Record<string, string>
  >({});
  const [currentRunId, setCurrentRunId] = useState<number | null>(null);
  const [currentRunState, setCurrentRunState] = useState<string | null>(null);

  // Single source of truth for PlanGraph rendering.
  // hybridNodeStates (from live run graph) takes priority, but must be translated
  // to the same lowercase NodeStatus vocabulary as nodeStatuses before merging —
  // hybridNodeStates stores raw uppercase backend values ('SUCCEEDED', 'RUNNING', …).
  const mergedNodeStatuses = React.useMemo<Record<string, string>>(() => {
    const terminalPlanStatuses = new Set(["success", "done", "completed", "error", "failed", "cancelled", "skipped"]);
    const transientStatuses = new Set(["running", "queued", "waiting approval", "waiting_approval"]);
    const runState = String(currentRunState || "").trim().toUpperCase();
    const runIsActive = ["RUNNING", "QUEUED", "PAUSED", "WAITING_APPROVAL"].includes(runState);
    const hybridToNodeStatus = (s: string): string => {
      switch (s.toUpperCase()) {
        case "RUNNING":
        case "QUEUED":
          return "running";
        case "SUCCEEDED":
          return "success";
        case "FAILED":
          return "error";
        case "CANCELLED":
        case "SKIPPED":
          return "cancelled";
        case "WAITING_APPROVAL":
          return "waiting approval";
        default:
          return "";
      }
    };
    const merged: Record<string, string> = { ...nodeStatuses };
    Object.entries(hybridNodeStates).forEach(([id, state]) => {
      const mapped = hybridToNodeStatus(String(state || ""));
      if (mapped) merged[id] = mapped; // only overwrite when we have a concrete mapping
    });
    if (!runIsActive && Array.isArray(currentPlan?.nodes)) {
      currentPlan.nodes.forEach((node: any) => {
        const planStatus = String(node?.status || "").trim().toLowerCase();
        if (!node?.id || !terminalPlanStatuses.has(planStatus)) return;
        const current = String(merged[node.id] || "").trim().toLowerCase();
        if (!current || transientStatuses.has(current)) {
          merged[node.id] = planStatus === "failed" ? "error" : planStatus;
        }
      });
    }
    // Legacy workflow events can arrive after the latest plan. The Session
    // Action's current version still wins, including a newly proposed resume.
    currentPlan?.nodes?.forEach((node: any) => {
      const status = authoritativeActionNodeStatus(node);
      if (node.id && status !== undefined) merged[node.id] = status;
    });
    return merged;
  }, [nodeStatuses, hybridNodeStates, currentPlan, currentRunState]);

  useEffect(() => {
    currentRunIdRef.current = currentRunId;
  }, [currentRunId]);

  useEffect(() => {
    currentRunStateRef.current = currentRunState;
  }, [currentRunState]);

  useEffect(() => {
    if (!currentFolder || !Array.isArray(currentPlan?.nodes) || runtimeImagePromotionModalOpenRef.current) return;
    const targetNode = currentPlan.nodes.find((node: any) => {
      const status = String(node?.status || "").trim().toLowerCase();
      const promotionStatus = String(node?.runtime_dependency_setup?.image_promotion?.status || "").trim().toLowerCase();
      const installed = Array.isArray(node?.runtime_dependency_setup?.installed_packages)
        ? node.runtime_dependency_setup.installed_packages
        : [];
      return ["success", "succeeded", "done", "completed"].includes(status)
        && promotionStatus === "pending"
        && installed.length > 0;
    }) as StrategyNode | undefined;
    if (!targetNode) return;
    const setup = targetNode.runtime_dependency_setup || {};
    const promotionKey = `${currentFolder}:${targetNode.id}:${Number(setup.completed_at || 0)}`;
    if (runtimeImagePromotionPromptedRef.current[promotionKey]) return;
    runtimeImagePromotionPromptedRef.current[promotionKey] = true;
    runtimeImagePromotionModalOpenRef.current = true;
    const packageLabels = (setup.installed_packages || [])
      .map((item) => {
        const name = String(item?.name || "").trim();
        const version = String(item?.version || "").trim();
        return version ? `${name} ${version}` : name;
      })
      .filter(Boolean);
    const workerId = Number(setup.worker_id || targetNode.selected_worker_id || 0);
    const workerName = String(setup.worker_name || targetNode.selected_worker_name || `Worker #${workerId}`).trim();

    const resolvePromotion = async (decision: "save" | "skip") => {
      const res = await fetch(`${API_BASE_URL}/api/worker/runtime-dependencies/image-promotion`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_folder: currentFolder,
          task_id: targetNode.id,
          worker_id: workerId,
          decision,
        }),
      });
      const data = await res.json();
      if (data?.code !== 200) {
        throw new Error(data?.msg || (decision === "save" ? "Unable to save the Specialist environment version." : "Unable to record the decision not to save."));
      }
      if (data?.data?.plan && Array.isArray(data.data.plan.nodes)) {
        setCurrentPlan(data.data.plan);
      }
      return data;
    };

    Modal.confirm({
      title: `Save a new image version for ${workerName} ?`,
      content: `This task automatically installed ${packageLabels.join(", ")}. Saving retains these packages when the Specialist container is recreated.`,
      okText: "Save new version",
      cancelText: "Not now",
      onOk: async () => {
        try {
          const data = await resolvePromotion("save");
          message.success(`Saved as ${String(data?.data?.image_id || "a new Specialist environment version")}.`);
          runtimeImagePromotionModalOpenRef.current = false;
        } catch (err: any) {
          message.error(err?.message ? String(err.message) : "Unable to save the Specialist environment version.");
          throw err;
        }
      },
      onCancel: () => {
        runtimeImagePromotionModalOpenRef.current = false;
        void resolvePromotion("skip").catch((err: any) => {
          message.error(err?.message ? String(err.message) : "Unable to record the decision not to save.");
        });
      },
    });
  }, [currentFolder, currentPlan]);

  const [workerLogs, setWorkerLogs] = useState<Record<string, ExecutionLog[]>>(
    {},
  );
  const [workerCells, setWorkerCells] = useState<Record<string, ReactCell[]>>(
    {},
  );
  // Per-node (task_id-keyed) log and cell storage for console isolation
  const [nodeTaskLogs, setNodeTaskLogs] = useState<
    Record<string, ExecutionLog[]>
  >({});
  const [nodeTaskCells, setNodeTaskCells] = useState<
    Record<string, ReactCell[]>
  >({});
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedWorker, setSelectedWorker] = useState<string | null>(null);
  const [projectMapTarget, setProjectMapTarget] = useState<{
    specialistInstanceId: string;
    workerName: string;
  } | null>(null);
  const [nodeBindingLoadingMap, setNodeBindingLoadingMap] = useState<
    Record<string, boolean>
  >({});
  const [skippedNodeRecommendationMap, setSkippedNodeRecommendationMap] =
    useState<Record<string, string>>({});
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("manual");
  const [runControlLoading, setRunControlLoading] = useState(false);
  const executionSessionScopeMigrationRef = useRef<
    (sourceScopeKey: string, targetRef: WorkerScopeRef) => void
  >(() => {});
  const optimisticRunningUntilRef = useRef<Record<string, number>>({});
  const workerRecommendationsRef = useRef<WorkerRecommendationEntry[]>([]);

  // WorkerCenter picker drawer
  const [workerCenterPickerOpen, setWorkerCenterPickerOpen] = useState(false);
  const [workerCenterPickerItems, setWorkerCenterPickerItems] = useState<any[]>(
    [],
  );
  const [workerCenterPickerLoading, setWorkerCenterPickerLoading] =
    useState(false);
  const [workerCenterPickerQuery, setWorkerCenterPickerQuery] = useState("");
  const [gatewayBindingsOpen, setGatewayBindingsOpen] = useState(false);
  const [workerCenterAddingId, setWorkerCenterAddingId] = useState<
    number | null
  >(null);
  const [workerTeamRemovingKey, setWorkerTeamRemovingKey] = useState<
    string | null
  >(null);
  const [workerTeamSyncingKey, setWorkerTeamSyncingKey] = useState<
    string | null
  >(null);
  const [workerProfileSyncStatusMap, setWorkerProfileSyncStatusMap] = useState<
    Record<string, any>
  >({});
  const [workerProfileSyncRefreshNonce, setWorkerProfileSyncRefreshNonce] =
    useState(0);
  const projectSpecialistInstanceIds = React.useMemo(() => {
    const ids = new Set<string>();
    (Array.isArray(currentPlan?.team_roster) ? currentPlan.team_roster : []).forEach(
      (item: any) => {
        const instanceId = String(item?.specialist_instance_id || "").trim();
        if (instanceId) ids.add(instanceId);
      },
    );
    return Array.from(ids).sort();
  }, [currentPlan?.team_roster]);
  const projectSpecialistInstanceIdsKey = projectSpecialistInstanceIds.join("|");

  useEffect(() => {
    if (!currentFolder || projectSpecialistInstanceIds.length === 0) {
      setWorkerProfileSyncStatusMap({});
      return;
    }
    let cancelled = false;
    setWorkerProfileSyncStatusMap((previous) => {
      const next: Record<string, any> = {};
      projectSpecialistInstanceIds.forEach((instanceId) => {
        next[instanceId] = { ...(previous[instanceId] || {}), loading: true, error: "" };
      });
      return next;
    });
    // This comparison can take seconds on a slow project disk. Never let polls
    // overlap or run in a hidden tab: queued polls use up the browser's
    // per-host connections and delay Run/Stop requests. Only the first call
    // after a change asks for a fresh comparison; later polls may reuse the
    // server's recent result.
    let inFlight = false;
    const refreshProfileStatuses = async (fresh = false) => {
      if (inFlight || (!fresh && document.hidden)) return;
      inFlight = true;
      try {
      const entries = await Promise.all(projectSpecialistInstanceIds.map(async (instanceId) => {
        const params = new URLSearchParams({
          project_path: currentFolder,
          specialist_instance_id: instanceId,
          ...(fresh ? { fresh: "1" } : {}),
        });
        try {
          const response = await fetch(
            `${API_BASE_URL}/api/worker/project_specialist_sync?${params.toString()}`,
          );
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || Number(payload?.code || 0) !== 200) {
            throw new Error(payload?.msg || `HTTP ${response.status}`);
          }
          return [instanceId, { ...(payload?.data || {}), loading: false, error: "" }] as const;
        } catch (error: any) {
          return [
            instanceId,
            {
              loading: false,
              error: error?.message || "Could not compare with Specialist Center",
            },
          ] as const;
        }
      }));
      if (!cancelled) setWorkerProfileSyncStatusMap(Object.fromEntries(entries));
      } finally {
        inFlight = false;
      }
    };
    void refreshProfileStatuses(true);
    const intervalId = window.setInterval(() => {
      void refreshProfileStatuses();
    }, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [
    currentFolder,
    projectSpecialistInstanceIdsKey,
    workerProfileSyncRefreshNonce,
  ]);

  // Worker training drawer state
  const [workerTrainVisible, setWorkerTrainVisible] = useState(false);
  const [workerTrainTarget, setWorkerTrainTarget] = useState<{
    workerId: number;
    workerName: string;
  } | null>(null);

  // Full-screen layout state
  const [bottomTab, setBottomTab] = useState<"workers" | "console">("workers");
  const [bottomCollapsed, setBottomCollapsed] = useState(true);
  const [bottomPanelHeight, setBottomPanelHeight] = useState(360);
  const [toolCallsSelectionRequest, setToolCallsSelectionRequest] = useState(0);
  const bottomDragRef = React.useRef<{ startY: number; startH: number } | null>(
    null,
  );
  const [bottomDragging, setBottomDragging] = useState(false);

  const [messages, setMessages] = useState<Message[]>([
    {
      id: "1",
      role: "boss",
      content:
        "Hello. Select a project folder, then open a Specialist chat to drive the work. Project flow, decisions, evidence, Sessions, and Runtime state will stay visible here.",
      timestamp: Date.now(),
    },
  ]);

  // Initial status
  const [isInitializing, setIsInitializing] = useState(false);
  const [initStatus, setInitStatus] = useState("");
  const initSourceRef = useRef<EventSource | null>(null);
  const initWatchdogRef = useRef<number | null>(null);
  const lastInitRequestRef = useRef<{ folder: string; ts: number } | null>(
    null,
  );

  // Plan SSE live updates
  const planSourceRef = useRef<EventSource | null>(null);

  // Worker log SSE live updates
  const workerLogSourceRef = useRef<EventSource | null>(null);
  const workflowEventCursorRef = useRef<number>(0);
  const runtimeSyncTimerRef = useRef<number | null>(null);
  const runtimeSyncInFlightRef = useRef(false);
  const currentRunIdRef = useRef<number | null>(null);
  const currentRunStateRef = useRef<string | null>(null);
  const lastRunIdRef = useRef<number | null>(null);
  const nodeRunClickLockRef = useRef<Record<string, number>>({});
  const nodeDispatchInFlightRef = useRef<Record<string, boolean>>({});
  const graphWorkerIdMapRef = useRef<Record<string, number>>({});

  // WebSocket connection
  const socketRef = useRef<Socket | null>(null);

  const workerDbIdMap = useRef<Record<string, number>>({});
  const workerDisplayIndexMap = useRef<Record<string, number>>({});
  const nextWorkerDisplayIndex = useRef(1);

  const {
    normalizeWorkerKey,
    buildWorkerScopeKey,
    getWorkerType,
    setResolvedWorkerDbId,
    resolveWorkerDbId,
    workerMemoryMap,
    setWorkerMemoryMap,
    memoryDrawerWorkerKey,
    memoryDrawerWorkerRef,
    handleOpenWorkerMemory,
    handleCloseWorkerMemory,
    handleRefreshWorkerMemory,
    handleImportClawHubSkill,
  } = useWorkerMemory({
    apiBaseUrl: API_BASE_URL,
    currentPlan,
    graphWorkerIdMapRef,
    workerDbIdMapRef: workerDbIdMap,
  });

  const {
    runArtifacts,
    setRunArtifacts,
    artifactsLoading,
    artifactPreviewVisible,
    artifactPreviewLoading,
    artifactPreviewItem,
    artifactPreviewData,
    artifactPreviewResolvedPath,
    artifactPreviewError,
    resetArtifactPreview,
    fetchRunArtifacts,
    handleOpenArtifactPreview,
    handleRefreshArtifactPreview,
    handleCloseArtifactPreview,
  } = useArtifactsPanel({
    apiBaseUrl: API_BASE_URL,
    currentFolder,
  });

  const findWorkerProfileByScopeKey = React.useCallback(
    (scopeKey?: string | null): WorkerProfile | null => {
      const safeScopeKey = String(scopeKey || "").trim();
      if (
        !safeScopeKey ||
        !currentPlan ||
        !Array.isArray(currentPlan.team_roster)
      )
        return null;
      const roster = currentPlan.team_roster;
      if (safeScopeKey.startsWith("roster:")) {
        const entryId = safeScopeKey.slice("roster:".length);
        return (
          roster.find(
            (item) => String(item?.roster_entry_id || "").trim() === entryId,
          ) || null
        );
      }
      if (safeScopeKey.startsWith("worker:")) {
        const workerId = Number(safeScopeKey.slice("worker:".length));
        return (
          roster.find((item) => Number(item?.worker_id || 0) === workerId) ||
          null
        );
      }
      const normalizedScope = safeScopeKey.startsWith("type:")
        ? safeScopeKey.slice("type:".length)
        : normalizeWorkerKey(safeScopeKey);
      const matchedByType = roster.filter(
        (item) =>
          normalizeWorkerKey(item?.worker_type || "") === normalizedScope,
      );
      return matchedByType.length === 1 ? matchedByType[0] : null;
    },
    [currentPlan, normalizeWorkerKey],
  );

  const toWorkerScopeRef = React.useCallback(
    (workerLike?: any): WorkerScopeRef | null => {
      if (!workerLike) return null;
      if (typeof workerLike === "string") {
        const safeValue = workerLike.trim();
        if (!safeValue) return null;
        const byScope = findWorkerProfileByScopeKey(safeValue);
        if (byScope) {
          const scopeKey = buildWorkerScopeKey({
            workerType: byScope.worker_type,
            workerId: byScope.worker_id,
            rosterEntryId: byScope.roster_entry_id,
          });
          return {
            scopeKey,
            workerType: String(byScope.worker_type || "").trim(),
            rosterEntryId:
              String(byScope.roster_entry_id || "").trim() || undefined,
            workerId: Number(byScope.worker_id || 0) || undefined,
            workerName: String(byScope.worker_name || "").trim() || undefined,
            bindingSource:
              String(byScope.binding_source || "").trim() || undefined,
            personaPrompt:
              String(byScope.persona_prompt || "").trim() || undefined,
          };
        }
        const scopeKey = buildWorkerScopeKey({ workerType: safeValue });
        return {
          scopeKey,
          workerType: safeValue,
        };
      }
      const workerType = String(
        workerLike?.worker_type || workerLike?.workerType || "",
      ).trim();
      const rosterEntryId = String(
        workerLike?.roster_entry_id || workerLike?.rosterEntryId || "",
      ).trim();
      const workerId =
        Number(workerLike?.worker_id || workerLike?.workerId || 0) || undefined;
      const scopeKey =
        String(workerLike?.scopeKey || "").trim() ||
        buildWorkerScopeKey({
          workerType,
          workerId,
          rosterEntryId,
        });
      if (!scopeKey || !workerType) return null;
      return {
        scopeKey,
        workerType,
        executionSessionId: workerLike.executionSessionId,
        rosterEntryId: rosterEntryId || undefined,
        workerId,
        workerName:
          String(
            workerLike?.worker_name || workerLike?.workerName || "",
          ).trim() || undefined,
        bindingSource:
          String(
            workerLike?.binding_source || workerLike?.bindingSource || "",
          ).trim() || undefined,
        personaPrompt:
          String(
            workerLike?.persona_prompt || workerLike?.personaPrompt || "",
          ).trim() || undefined,
      };
    },
    [buildWorkerScopeKey, findWorkerProfileByScopeKey],
  );

  const getWorkerDisplayName = React.useCallback(
    (workerType?: string) => {
      const byScope = findWorkerProfileByScopeKey(workerType);
      if (byScope?.worker_name) return byScope.worker_name;
      if (!workerType) return "Specialist";

      if (currentPlan && currentPlan.team_roster) {
        const cleanType = workerType.replace(/[\s._-]+/g, "").toLowerCase();
        const matchedWorkers = currentPlan.team_roster.filter(
          (w) =>
            w.worker_type &&
            String(w.worker_type)
              .replace(/[\s._-]+/g, "")
              .toLowerCase() === cleanType,
        );
        if (matchedWorkers.length === 1 && matchedWorkers[0]?.worker_name) {
          return matchedWorkers[0].worker_name;
        }
      }

      const key = normalizeWorkerKey(workerType);
      if (!key) return "Specialist";
      if (!workerDisplayIndexMap.current[key]) {
        workerDisplayIndexMap.current[key] = nextWorkerDisplayIndex.current++;
      }
      return `Worker ${workerDisplayIndexMap.current[key]}`;
    },
    [currentPlan, findWorkerProfileByScopeKey, normalizeWorkerKey],
  );

  const getWorkerDisplayNameByScopeKey = React.useCallback(
    (scopeKey?: string | null, fallbackType?: string) => {
      const profile = findWorkerProfileByScopeKey(scopeKey);
      if (profile?.worker_name) return profile.worker_name;
      return getWorkerDisplayName(fallbackType || scopeKey || "");
    },
    [findWorkerProfileByScopeKey, getWorkerDisplayName],
  );

  const getWorkerBindingSource = React.useCallback(
    (workerLike?: any) => {
      const ref = toWorkerScopeRef(workerLike);
      if (ref?.bindingSource) return ref.bindingSource;
      if (!ref) return "";
      const profile = findWorkerProfileByScopeKey(ref.scopeKey);
      return typeof profile?.binding_source === "string"
        ? profile.binding_source
        : "";
    },
    [findWorkerProfileByScopeKey, toWorkerScopeRef],
  );

  const getNodeAssignedWorkerProfile = React.useCallback(
    (node?: StrategyNode | null): WorkerProfile | null => {
      if (!node || !currentPlan || !Array.isArray(currentPlan.team_roster))
        return null;
      const roster = currentPlan.team_roster;
      const selectedEntryId = String(
        node.selected_roster_entry_id || "",
      ).trim();
      if (selectedEntryId) {
        const byEntry = roster.find(
          (item) =>
            String(item?.roster_entry_id || "").trim() === selectedEntryId,
        );
        if (byEntry && Number(byEntry?.worker_id || 0) > 0) return byEntry;
      }
      const selectedWorkerId = Number(node.selected_worker_id || 0);
      if (Number.isFinite(selectedWorkerId) && selectedWorkerId > 0) {
        const byId = roster.find(
          (item) => Number(item?.worker_id || 0) === selectedWorkerId,
        );
        if (byId) return byId;
      }
      const selectedWorkerName = String(node.selected_worker_name || "")
        .trim()
        .toLowerCase();
      const workerTypeKey = normalizeWorkerKey(node.worker_type || "");
      if (selectedWorkerName) {
        const byName = roster.find((item) => {
          const itemName = String(item?.worker_name || "")
            .trim()
            .toLowerCase();
          const itemTypeKey = normalizeWorkerKey(item?.worker_type || "");
          return (
            itemName === selectedWorkerName &&
            (!workerTypeKey || itemTypeKey === workerTypeKey)
          );
        });
        if (byName && Number(byName?.worker_id || 0) > 0) return byName;
      }
      const matchedByType = roster.filter(
        (item) => normalizeWorkerKey(item?.worker_type || "") === workerTypeKey,
      );
      const boundMatchedByType = matchedByType.filter(
        (item) => Number(item?.worker_id || 0) > 0,
      );
      if (boundMatchedByType.length === 1) return boundMatchedByType[0];
      return matchedByType.length === 1 ? matchedByType[0] : null;
    },
    [currentPlan, normalizeWorkerKey],
  );

  const getNodeWorkerOptions = React.useCallback(
    (node: StrategyNode): WorkerProfile[] => {
      if (!currentPlan || !Array.isArray(currentPlan.team_roster)) return [];
      const workerTypeKey = normalizeWorkerKey(node?.worker_type || "");
      const selectedEntryId = String(
        node?.selected_roster_entry_id || "",
      ).trim();
      const selectedWorkerId = Number(node?.selected_worker_id || 0);
      const optionMap = new Map<string, WorkerProfile>();

      currentPlan.team_roster.forEach((item) => {
        const entryId = String(item?.roster_entry_id || "").trim();
        const itemWorkerId = Number(item?.worker_id || 0);
        const itemTypeKey = normalizeWorkerKey(item?.worker_type || "");
        const isSelected =
          (selectedEntryId && entryId === selectedEntryId) ||
          (!selectedEntryId &&
            selectedWorkerId > 0 &&
            itemWorkerId === selectedWorkerId);
        const isSameType = itemTypeKey === workerTypeKey;
        const isBoundWorker = Number.isFinite(itemWorkerId) && itemWorkerId > 0;

        // Keep type-matched slots, but also expose every recruited real worker so
        // WorkerCenter imports can be manually bound to any task card.
        if (!isSelected && !isSameType && !isBoundWorker) return;

        const key =
          entryId ||
          (isBoundWorker ? `worker:${itemWorkerId}` : `type:${itemTypeKey}`);
        if (key) optionMap.set(key, item);
      });

      return Array.from(optionMap.values()).sort((left, right) => {
        const leftEntryId = String(left?.roster_entry_id || "").trim();
        const rightEntryId = String(right?.roster_entry_id || "").trim();
        const leftSelected =
          selectedEntryId && leftEntryId === selectedEntryId ? 1 : 0;
        const rightSelected =
          selectedEntryId && rightEntryId === selectedEntryId ? 1 : 0;
        if (leftSelected !== rightSelected) return rightSelected - leftSelected;

        const leftSameType =
          normalizeWorkerKey(left?.worker_type || "") === workerTypeKey ? 1 : 0;
        const rightSameType =
          normalizeWorkerKey(right?.worker_type || "") === workerTypeKey
            ? 1
            : 0;
        if (leftSameType !== rightSameType) return rightSameType - leftSameType;

        const leftBound = Number(left?.worker_id || 0) > 0 ? 1 : 0;
        const rightBound = Number(right?.worker_id || 0) > 0 ? 1 : 0;
        if (leftBound !== rightBound) return rightBound - leftBound;

        return String(
          left?.worker_name || left?.worker_type || "",
        ).localeCompare(
          String(right?.worker_name || right?.worker_type || ""),
          undefined,
          { sensitivity: "base" },
        );
      });
    },
    [currentPlan, normalizeWorkerKey],
  );

  const getNodeRecommendationKey = React.useCallback(
    (
      node: StrategyNode,
      recommendation?: WorkerRecommendationEntry | null,
    ): string => {
      const rec = recommendation || null;
      return [
        node?.id || "",
        rec?.roster_entry_id || "",
        rec?.worker_type || node?.worker_type || "",
        rec?.recommended_worker_id ||
          (rec?.can_create_from_template ? "create" : ""),
      ].join("|");
    },
    [],
  );

  const nodeHasExplicitRealWorker = React.useCallback(
    (node?: StrategyNode | null): boolean => {
      if (!node || !currentPlan || !Array.isArray(currentPlan.team_roster)) {
        return Number(node?.selected_worker_id || 0) > 0;
      }
      const selectedWorkerId = Number(node.selected_worker_id || 0);
      if (Number.isFinite(selectedWorkerId) && selectedWorkerId > 0)
        return true;
      const selectedEntryId = String(
        node.selected_roster_entry_id || "",
      ).trim();
      if (!selectedEntryId) return false;
      const rosterEntry = currentPlan.team_roster.find(
        (item) =>
          String(item?.roster_entry_id || "").trim() === selectedEntryId,
      );
      return Number(rosterEntry?.worker_id || 0) > 0;
    },
    [currentPlan],
  );

  const getNodeWorkerRecommendation = React.useCallback(
    (node: StrategyNode): WorkerRecommendationEntry | null => {
      if (!node || nodeHasExplicitRealWorker(node)) return null;

      // Worker recommendations are meant to help unresolved/new task cards. When a new
      // card is added to a plan whose older cards share the same roster entry/type, the
      // project flow may return one roster-level recommendation; without this terminal-status
      // guard every already-completed card renders the same “Accept worker” prompt.
      const nodeStatus = String(
        mergedNodeStatuses[node.id] || node.status || "",
      ).toLowerCase();
      if (
        nodeStatus === "success" ||
        nodeStatus === "error" ||
        nodeStatus === "failed" ||
        nodeStatus === "cancelled"
      ) {
        return null;
      }

      const nodeEntryId = String(node.selected_roster_entry_id || "").trim();
      const nodeTypeKey = normalizeWorkerKey(node.worker_type || "");
      const actionable = workerRecommendationsRef.current.filter((entry) => {
        const currentWorkerId = Number(entry?.current_worker_id || 0);
        const recommendedWorkerId = Number(entry?.recommended_worker_id || 0);
        const canCreate = !!entry?.can_create_from_template;
        return (
          (!Number.isFinite(currentWorkerId) || currentWorkerId <= 0) &&
          ((Number.isFinite(recommendedWorkerId) && recommendedWorkerId > 0) ||
            canCreate)
        );
      });

      const matched =
        actionable.find((entry) => {
          const recEntryId = String(entry?.roster_entry_id || "").trim();
          if (nodeEntryId && recEntryId && nodeEntryId === recEntryId)
            return true;
          return normalizeWorkerKey(entry?.worker_type || "") === nodeTypeKey;
        }) || null;
      if (!matched) return null;
      const skipKey = getNodeRecommendationKey(node, matched);
      if (skippedNodeRecommendationMap[node.id] === skipKey) return null;
      return matched;
    },
    [
      getNodeRecommendationKey,
      mergedNodeStatuses,
      nodeHasExplicitRealWorker,
      normalizeWorkerKey,
      skippedNodeRecommendationMap,
    ],
  );

  const getNodeWorkerDisplayName = React.useCallback(
    (node: StrategyNode): string => {
      const profile = getNodeAssignedWorkerProfile(node);
      if (profile?.worker_name) return profile.worker_name;
      if (node?.selected_worker_name) return String(node.selected_worker_name);
      return getWorkerDisplayName(node?.worker_type || "");
    },
    [getNodeAssignedWorkerProfile, getWorkerDisplayName],
  );

  const ensureSelectedWorker = (workerLike?: any) => {
    const ref = toWorkerScopeRef(workerLike);
    if (!ref?.scopeKey) return;
    setSelectedWorker((prev) => prev || ref.scopeKey);
  };

  const {
    workerExecutionSessions,
    workerExecutionSessionDetails,
    workerExecutionSessionsRef,
    workerExecutionSessionDetailsRef,
    setWorkerExecutionSessions,
    setWorkerExecutionSessionDetails,
    resetExecutionSessionState,
    applyWorkerExecutionSession,
    applyWorkerExecutionSessionDetails,
    fetchWorkerExecutionSessionDetails,
  } = useExecutionSessionState({
    apiBaseUrl: API_BASE_URL,
    currentFolder,
    toWorkerScopeRef,
    setResolvedWorkerDbId,
    onScopeMigrated: (sourceScopeKey, targetRef) =>
      executionSessionScopeMigrationRef.current(sourceScopeKey, targetRef),
  });

  const {
    workerSessionActionLoading,
    resetExecutionSessionActionState,
    refreshWorkerExecutionSession,
  } = useExecutionSessionActions({
    toWorkerScopeRef,
    fetchWorkerExecutionSessionDetails,
    onSessionMissing: (scopeKey) => {
      setWorkerExecutionSessions((prev) => {
        const next = { ...prev };
        delete next[scopeKey];
        return next;
      });
      setWorkerExecutionSessionDetails((prev) => {
        const next = { ...prev };
        delete next[scopeKey];
        return next;
      });
    },
  });

  const handleSelectWorker = React.useCallback(
    (workerLike?: any) => {
      const ref = toWorkerScopeRef(workerLike);
      if (!ref?.scopeKey) return;
      setSelectedWorker(ref.scopeKey);
      if (
        currentFolder &&
        workerExecutionSessions[ref.scopeKey] &&
        !workerExecutionSessionDetails[ref.scopeKey]
      ) {
        void fetchWorkerExecutionSessionDetails(ref).catch(() => {});
      }
    },
    [
      currentFolder,
      fetchWorkerExecutionSessionDetails,
      toWorkerScopeRef,
      workerExecutionSessionDetails,
      workerExecutionSessions,
    ],
  );

  const handleOpenWorkerProjectMap = React.useCallback((workerLike?: any) => {
    const specialistInstanceId = String(
      workerLike?.specialist_instance_id || workerLike?.specialistInstanceId || "",
    ).trim();
    if (!specialistInstanceId) {
      message.warning("This project Worker is not bound to a Specialist instance yet.");
      return;
    }
    setProjectMapTarget({
      specialistInstanceId,
      workerName: String(
        workerLike?.worker_name || workerLike?.workerName || workerLike?.worker_type || "Worker",
      ).trim() || "Worker",
    });
  }, []);

  const isUniqueWorkerTypeInRoster = React.useCallback(
    (workerType?: string): boolean => {
      if (!currentPlan || !Array.isArray(currentPlan.team_roster)) return false;
      const normalizedType = normalizeWorkerKey(workerType || "");
      if (!normalizedType) return false;
      const matched = currentPlan.team_roster.filter(
        (item) =>
          normalizeWorkerKey(item?.worker_type || "") === normalizedType,
      );
      return matched.length === 1;
    },
    [currentPlan, normalizeWorkerKey],
  );

  const getAssignedTasksForWorker = React.useCallback(
    (workerLike: any): WorkerTaskBrief[] => {
      if (!currentPlan || !Array.isArray(currentPlan.nodes)) return [];
      const ref = toWorkerScopeRef(workerLike);
      if (!ref) return [];
      const allowTypeFallback = isUniqueWorkerTypeInRoster(ref.workerType);
      return currentPlan.nodes
        .filter((node) => {
          const entryId = String(node?.selected_roster_entry_id || "").trim();
          if (ref.rosterEntryId) {
            return entryId === ref.rosterEntryId;
          }
          if (ref.workerId && Number(node?.selected_worker_id || 0) > 0) {
            return Number(node?.selected_worker_id || 0) === ref.workerId;
          }
          if (!allowTypeFallback) return false;
          return (
            normalizeWorkerKey(node?.worker_type || "") ===
            normalizeWorkerKey(ref.workerType)
          );
        })
        .map((node) => ({
          node_id: String(node?.id || ""),
          label: String(node?.label || node?.step_name || "æªå½åä»»å¡"),
          status: String(
            node?.hybrid_state ||
              node?.status ||
              nodeStatuses[node.id] ||
              "IDLE",
          ).toUpperCase(),
          instruction: String(node?.instruction || "")
            .trim()
            .slice(0, 240),
        }));
    },
    [
      currentPlan,
      isUniqueWorkerTypeInRoster,
      nodeStatuses,
      normalizeWorkerKey,
      toWorkerScopeRef,
    ],
  );

  const getLatestScriptSnippetForWorker = React.useCallback(
    (workerLike: any): string => {
      const ref = toWorkerScopeRef(workerLike);
      if (!ref?.scopeKey) return "";
      const merged = workerLogs[ref.scopeKey] || [];
      for (let idx = merged.length - 1; idx >= 0; idx -= 1) {
        const item = merged[idx];
        if (item?.type !== "code") continue;
        const content = String(item?.content || "").trim();
        if (!content) continue;
        return compressScriptSnippet(content);
      }
      return "";
    },
    [workerLogs, toWorkerScopeRef],
  );

  const {
    workerChatVisible,
    workerChatDraft,
    workerDraftScope,
    sendWorkspaceMessage,
    hasDraftAttachments,
    workerChatWorker,
    workerChatAttachments,
    workerChatAttachmentUploading,
    workerChatSessions,
    resetWorkerChatState,
    migrateWorkerChatScope,
    loadWorkerChatSession,
    handleOpenWorkerChat,
    handleCloseWorkerChat,
    handleSendWorkerChatMessage,
    handleUploadWorkerChatAttachment,
    handleRemoveWorkerChatAttachment,
    handleStopWorkerChatReply,
    handleConfirmExecutionAction,
    handleCancelExecutionAction,
    handleStopExecutionAction,
    handlePauseExecutionAction,
    handleResumeExecutionAction,
    handleClearWorkerChat,
    appendWorkerRuntimeChatMessage,
  } = useWorkerChat({
    apiBaseUrl: API_BASE_URL,
    currentFolder,
    toWorkerScopeRef,
    getAssignedTasksForWorker,
    getLatestScriptSnippetForWorker,
    resolveWorkerDbId,
    getWorkerDisplayNameByScopeKey,
    buildWorkerScopeKey,
    setResolvedWorkerDbId,
    applyWorkerExecutionSessionDetails,
    onSelectWorkerScope: (scopeKey) => setSelectedWorker(scopeKey),
  });

  const chatDrafts = React.useMemo(() => new Map<string, string>(), [currentFolder]);
  const [chatSelection, setChatSelection] = useState<{ folder: string; key: string }>();
  const chatWorkers = React.useMemo(() => workspaceRoster(currentPlan, getWorkerDisplayName)
    .filter(worker => Number(worker.worker_id) > 0)
    .map(worker => toWorkerScopeRef(worker))
    .filter((worker): worker is WorkerScopeRef => Boolean(worker)), [currentPlan, getWorkerDisplayName, toWorkerScopeRef]);
  useEffect(() => {
    if (workerChatVisible && workerChatWorker?.scopeKey) {
      setChatSelection({ folder: currentFolder, key: workerChatWorker.scopeKey });
    }
  }, [workerChatVisible, workerChatWorker?.scopeKey, currentFolder]);

  function resetWorkerExecutionUiState() {
    chatDrafts.clear();
    setChatSelection(undefined);
    setWorkerLogs({});
    setWorkerCells({});
    resetExecutionSessionState();
    resetExecutionSessionActionState();
    setSelectedWorker(null);
    resetWorkerChatState();
    setSavedWorkers([]);
    setNodeBindingLoadingMap({});
  }

  function resetArtifactPreviewState() {
    resetArtifactPreview();
  }

  function resetWorkerIdentityCaches() {
    workerDbIdMap.current = {};
    workerDisplayIndexMap.current = {};
    nextWorkerDisplayIndex.current = 1;
    graphWorkerIdMapRef.current = {};
  }

  executionSessionScopeMigrationRef.current = (sourceScopeKey, targetRef) => {
    setSelectedWorker((current) =>
      current === sourceScopeKey ? targetRef.scopeKey : current,
    );
    migrateWorkerChatScope(sourceScopeKey, targetRef);
  };

  const mapHybridStateToNodeStatus = (state?: string): NodeStatus => {
    const normalized = (state || "").toUpperCase();
    if (normalized === "RUNNING" || normalized === "QUEUED") return "running";
    if (normalized === "SUCCEEDED") return "success";
    if (normalized === "FAILED") return "error";
    if (normalized === "CANCELLED" || normalized === "SKIPPED")
      return "cancelled";
    return "idle";
  };

  const isTerminalNodeStatus = (status?: string): boolean =>
    ["success", "error", "cancelled"].includes(
      String(status || "").toLowerCase(),
    );

  const isTerminalHybridState = (state?: string): boolean =>
    ["SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED"].includes(
      String(state || "").toUpperCase(),
    );

  const shouldKeepOptimisticRunning = (
    nodeId: string,
    incomingStatus?: string,
  ): boolean => {
    const until = Number(optimisticRunningUntilRef.current[nodeId] || 0);
    return Date.now() < until && !isTerminalNodeStatus(incomingStatus);
  };

  const isNodeBindingRuntimeLocked = React.useCallback(
    (node?: StrategyNode | null): boolean => {
      if (!node?.id) return false;
      const hybridState = String(
        hybridNodeStates[node.id] || node.hybrid_state || "",
      ).toUpperCase();
      const nodeStatus = String(
        nodeStatuses[node.id] || node.status || "",
      ).toLowerCase();
      return (
        ["RUNNING", "QUEUED", "WAITING_APPROVAL"].includes(hybridState) ||
        nodeStatus === "running"
      );
    },
    [hybridNodeStates, nodeStatuses],
  );

  const hasConcreteHybridState = (state?: string): boolean => {
    const normalized = (state || "").toUpperCase();
    return !!normalized && normalized !== "UNKNOWN";
  };

  const applyHybridGraph = (graphData: any) => {
    if (!graphData?.nodes || !Array.isArray(graphData.nodes)) return;
    const hybridNodes: HybridGraphNode[] = graphData.nodes;
    const nextStatuses: Record<string, NodeStatus> = {};
    const nextHybridStates: Record<string, string> = {};
    // If the overall run is in a terminal state, treat stale RUNNING/QUEUED nodes as idle.
    // This prevents nodes from appearing stuck in "running" after a server restart.
    const runState = String(graphData.run?.state || "").toUpperCase();
    const runIsTerminal = ["SUCCEEDED", "FAILED", "CANCELLED"].includes(
      runState,
    );
    const runIsCancelled = runState === "CANCELLED";
    // Tracks nodes that need their stale RUNNING entry cleared from hybridNodeStates
    const staleClearIds = new Set<string>();
    hybridNodes.forEach((node) => {
      const normalizedState = (node.state || "").toUpperCase();
      if (!hasConcreteHybridState(normalizedState)) return;
      const isStaleRunning =
        runIsTerminal &&
        (normalizedState === "RUNNING" || normalizedState === "QUEUED");
      if (isStaleRunning) {
        // If the whole run was cancelled, mark dangling RUNNING/QUEUED nodes as cancelled too
        if (runIsCancelled) {
          nextStatuses[node.id] = "cancelled";
          nextHybridStates[node.id] = "CANCELLED";
        } else {
          // SUCCEEDED/FAILED run: clear stale RUNNING so plan.json status (nodeStatuses) wins.
          // Without this, hybridNodeStates['RUNNING'] overrides nodeStatuses['success'] in
          // mergedNodeStatuses and the card stays stuck in "running" forever.
          staleClearIds.add(node.id);
        }
        return;
      }
      nextStatuses[node.id] = mapHybridStateToNodeStatus(normalizedState);
      nextHybridStates[node.id] = normalizedState;
    });
    setNodeStatuses((prev) => {
      const next = { ...prev };
      Object.entries(nextStatuses).forEach(([nodeId, status]) => {
        if (
          prev[nodeId] === "running" &&
          shouldKeepOptimisticRunning(nodeId, status)
        )
          return;
        // Don't downgrade a terminal status (success/error/cancelled) to idle.
        // This happens when a new bioflow run is created after the project flow changes —
        // the fresh run has all nodes as PENDING/BLOCKED which maps to idle, but the
        // previous run's completed nodes should keep their status until explicitly re-run.
        if (isTerminalNodeStatus(prev[nodeId]) && status === "idle") return;
        next[nodeId] = status;
        if (isTerminalNodeStatus(status))
          delete optimisticRunningUntilRef.current[nodeId];
      });
      return next;
    });
    setHybridNodeStates((prev) => {
      const next = { ...prev };
      // Clear stale RUNNING entries — lets nodeStatuses (from plan.json) take over
      staleClearIds.forEach((nodeId) => {
        delete next[nodeId];
        delete optimisticRunningUntilRef.current[nodeId];
      });
      Object.entries(nextHybridStates).forEach(([nodeId, state]) => {
        const incomingStatus = mapHybridStateToNodeStatus(state);
        if (
          prev[nodeId] === "RUNNING" &&
          shouldKeepOptimisticRunning(nodeId, incomingStatus) &&
          !isTerminalHybridState(state)
        )
          return;
        // Don't downgrade a terminal hybrid state to a non-terminal state (e.g. PENDING from a new run).
        if (
          isTerminalHybridState(prev[nodeId]) &&
          !isTerminalHybridState(state)
        )
          return;
        next[nodeId] = state;
        if (isTerminalHybridState(state))
          delete optimisticRunningUntilRef.current[nodeId];
      });
      return next;
    });

    const workerBindings = Array.isArray(graphData.worker_bindings)
      ? graphData.worker_bindings
      : [];
    const nextMap: Record<string, number> = {};
    workerBindings.forEach((binding: any) => {
      const workerType =
        typeof binding?.worker_type === "string"
          ? binding.worker_type.trim()
          : "";
      const workerKey = buildWorkerScopeKey({
        workerType,
        workerId: binding?.worker_id,
        rosterEntryId: binding?.roster_entry_id,
      });
      const workerId = Number(binding?.worker_id || 0);
      if (!workerKey || !Number.isFinite(workerId) || workerId <= 0) return;
      nextMap[workerKey] = workerId;
    });
    graphWorkerIdMapRef.current = nextMap;
    if (workerBindings.length > 0) {
      setWorkerMemoryMap((prev) => {
        const next = { ...prev };
        workerBindings.forEach((binding: any) => {
          const workerType =
            typeof binding?.worker_type === "string"
              ? binding.worker_type.trim()
              : "";
          const workerKey = buildWorkerScopeKey({
            workerType,
            workerId: binding?.worker_id,
            rosterEntryId: binding?.roster_entry_id,
          });
          const workerId = Number(binding?.worker_id || 0);
          if (
            !workerKey ||
            !workerType ||
            !Number.isFinite(workerId) ||
            workerId <= 0
          )
            return;
          setResolvedWorkerDbId(
            {
              scopeKey: workerKey,
              workerType,
              workerId,
              rosterEntryId:
                String(binding?.roster_entry_id || "").trim() || undefined,
            },
            workerId,
          );
          next[workerKey] = {
            ...(next[workerKey] || makeEmptyWorkerMemorySnapshot(workerId)),
            workerId,
            ...(next[workerKey]?.workerId !== workerId
              ? { loaded: false, loading: false, error: "" }
              : {}),
          };
        });
        return next;
      });
    }

    setCurrentPlan((prev) => {
      const runtimePlan = graphData?.definition?.source_plan_json || null;
      const basePlan =
        prev && Array.isArray(prev.nodes)
          ? prev
          : runtimePlan && Array.isArray(runtimePlan.nodes)
            ? {
                ...runtimePlan,
                plan_name:
                  runtimePlan.plan_name ||
                  graphData?.definition?.definition_name ||
                  "Runtime Plan",
                team_roster: Array.isArray(runtimePlan.team_roster)
                  ? runtimePlan.team_roster
                  : [],
                nodes: runtimePlan.nodes.map((node: any) => ({
                  ...node,
                  label: node.label || node.id || "Task",
                  // Older .biolab runtime plans may only persist id/label/worker_type.
                  // Manual execution still requires an instruction, so use the visible
                  // label as a safe fallback instead of dispatching an invalid payload.
                  instruction: String(
                    node.instruction ||
                      node.description ||
                      node.label ||
                      node.id ||
                      "",
                  ).trim(),
                  inputs: Array.isArray(node.inputs) ? node.inputs : [],
                  dependencies: Array.isArray(node.dependencies)
                    ? node.dependencies
                    : [],
                })),
              }
            : null;
      if (!basePlan || !Array.isArray(basePlan.nodes)) return prev;

      const byId = new Map(hybridNodes.map((node) => [node.id, node]));
      const mergedNodes = basePlan.nodes.map((node: any) => {
        const runtimeNode = byId.get(node.id);
        if (!runtimeNode) return node;
        const runtimeState = String(runtimeNode.state || "").toUpperCase();
        const shouldOverrideStatus = hasConcreteHybridState(runtimeState);
        return {
          ...node,
          status: shouldOverrideStatus
            ? nextStatuses[node.id] || node.status
            : node.status,
          error_log:
            runtimeState === "FAILED" || runtimeState === "CANCELLED"
              ? runtimeNode.error_message || node.error_log
              : undefined,
          worker_type: runtimeNode.worker_type || node.worker_type,
          selected_roster_entry_id:
            node.selected_roster_entry_id ||
            runtimeNode.selected_roster_entry_id,
          selected_worker_id:
            node.selected_worker_id || runtimeNode.selected_worker_id,
          selected_worker_name:
            node.selected_worker_name || runtimeNode.selected_worker_name,
          binding_locked:
            typeof node.binding_locked === "boolean"
              ? node.binding_locked
              : runtimeNode.binding_locked,
          node_type: runtimeNode.node_type || node.node_type,
          label: runtimeNode.label || node.label,
          hybrid_state: shouldOverrideStatus ? runtimeState : node.hybrid_state,
        };
      });
      return { ...basePlan, nodes: mergedNodes };
    });
  };

  const fetchHybridGraphByRunId = async (runId: number): Promise<boolean> => {
    if (!Number.isFinite(runId) || runId <= 0) return false;
    try {
      const graphRes = await fetch(
        `${API_BASE_URL}/api/workflows/runs/${runId}/graph`,
      );
      const graphData = await graphRes.json();
      if (graphData.code === 200 && graphData.data) {
        setCurrentRunState(graphData.data?.run?.state || null);
        applyHybridGraph(graphData.data);
        return true;
      }
      return false;
    } catch (e) {
      console.warn("Hybrid graph fetch by run_id failed", e);
      return false;
    }
  };

  const scheduleRuntimeSync = (
    runId: number,
    opts?: { fetchArtifacts?: boolean; delayMs?: number },
  ) => {
    const fetchArtifacts = opts?.fetchArtifacts !== false;
    const delayMs = opts?.delayMs ?? 220;
    if (!Number.isFinite(runId) || runId <= 0) return;
    if (runtimeSyncTimerRef.current) return;

    runtimeSyncTimerRef.current = window.setTimeout(async () => {
      runtimeSyncTimerRef.current = null;
      if (runtimeSyncInFlightRef.current || currentRunIdRef.current !== runId) return;
      runtimeSyncInFlightRef.current = true;
      try {
        await fetchHybridGraphByRunId(runId);
        if (fetchArtifacts) await fetchRunArtifacts(runId);
      } finally {
        runtimeSyncInFlightRef.current = false;
      }
    }, delayMs);
  };

  const applyWorkflowEventDelta = (eventObj: any) => {
    if (!eventObj || typeof eventObj !== "object") return;
    const eventType = String(eventObj.event_type || "").toUpperCase();
    const nodeId = String(eventObj.node_id || "").trim();
    const payload = eventObj.payload || {};

    const runStateFromEvent =
      eventType === "RUN_STATE_CHANGED" && payload?.state
        ? String(payload.state).toUpperCase()
        : null;
    if (runStateFromEvent) {
      setCurrentRunState(runStateFromEvent);
    }

    const nodeStateMap: Record<string, string> = {
      NODE_QUEUED: "QUEUED",
      NODE_DISPATCHED: "RUNNING",
      NODE_RUNNING: "RUNNING",
      NODE_SUCCEEDED: "SUCCEEDED",
      NODE_FAILED: "FAILED",
      NODE_CANCELLED: "CANCELLED",
      NODE_WAITING_APPROVAL: "WAITING_APPROVAL",
      NODE_APPROVED: "SUCCEEDED",
      NODE_REJECTED: "FAILED",
      NODE_SKIPPED: "SKIPPED",
      NODE_RERUN_RESET: "PENDING",
    };

    const nextNodeState = nodeStateMap[eventType];
    if (nodeId && nextNodeState) {
      if (isTerminalHybridState(nextNodeState)) {
        delete optimisticRunningUntilRef.current[nodeId];
      }
      setHybridNodeStates((prev) => ({ ...prev, [nodeId]: nextNodeState }));
      setNodeStatuses((prev) => ({
        ...prev,
        [nodeId]: mapHybridStateToNodeStatus(nextNodeState),
      }));
      setCurrentPlan((prev) => {
        if (!prev?.nodes) return prev;
        return {
          ...prev,
          nodes: prev.nodes.map((node) =>
            node.id === nodeId
              ? {
                  ...node,
                  hybrid_state: nextNodeState,
                  status: mapHybridStateToNodeStatus(nextNodeState),
                  error_log:
                    nextNodeState === "FAILED" || nextNodeState === "CANCELLED"
                      ? String(
                          payload?.error ||
                            payload?.error_message ||
                            payload?.reason ||
                            node.error_log ||
                            (nextNodeState === "CANCELLED"
                              ? "Cancelled by user"
                              : ""),
                        )
                      : undefined,
                }
              : node,
          ),
        };
      });
    }
  };

  const {
    workflowEventSourceRef,
    workflowEventReconnectTimerRef,
    workflowEventStreamAliveRef,
    setWorkflowEventStreamAlive,
  } = useRuntimeSource({
    apiBaseUrl: API_BASE_URL,
    currentFolder,
    currentRunId,
    currentRunState,
    currentRunIdRef,
    currentRunStateRef,
    lastRunIdRef,
    workflowEventCursorRef,
    scheduleRuntimeSync,
    applyWorkflowEventDelta,
    fetchRunArtifacts,
    setRunArtifacts,
  });

  const {
    planRefreshTimerRef,
    shouldUseRuntimeOnlySource,
    syncStatusesFromPlan,
    fetchLatestHybridGraph,
    refreshPlanAndHybrid,
    schedulePlanRuntimeRefresh,
  } = usePlanSync({
    currentFolder,
    apiBaseUrl: API_BASE_URL,
    setCurrentPlan,
    setCurrentRunId,
    setCurrentRunState,
    setHybridNodeStates,
    setRunArtifacts,
    setNodeStatuses,
    currentRunIdRef,
    currentRunStateRef,
    scheduleRuntimeSync,
    fetchHybridGraphByRunId,
    fetchRunArtifacts,
  });

  const {
    workerRecommendationLoading,
    workerRecommendations,
    workerBindingSelection,
    workerBindingModalOpen,
    workerBindingDrag,
    workerBindingApplyLoading,
    showRecommendBanner,
    getWorkerBindingSelectionKey,
    setWorkerBindingModalOpen,
    setWorkerBindingDrag,
    setShowRecommendBanner,
    updateWorkerBindingSelection,
    clearWorkerBindingSelection,
    markWorkerBindingCreateFromTemplate,
    resetWorkerBindingState,
    handleOpenWorkerBindingModal,
    handleApplyWorkerBindings,
    handleAcceptRecommendation,
    handleSkipRecommendation,
  } = useWorkerBinding({
    currentFolder,
    currentPlan,
    currentRunId,
    apiBaseUrl: API_BASE_URL,
    normalizeWorkerKey,
    buildWorkerScopeKey,
    getWorkerDisplayName,
    setResolvedWorkerDbId,
    setCurrentPlan,
    refreshPlanAndHybrid,
  });
  workerRecommendationsRef.current = workerRecommendations;

  // Browser background tabs throttle timers and an app-level tab switch can
  // temporarily hide the project surface. On return, perform an immediate
  // authoritative catch-up so the canvas and active Runtime state do
  // not appear frozen even if realtime events were missed while hidden.
  useEffect(() => {
    if (!currentFolder) return;
    const recoverVisibleProject = () => {
      if (document.visibilityState !== "visible") return;
      void refreshPlanAndHybrid(currentFolder);
      const runId = Number(currentRunIdRef.current || currentRunId || 0);
      if (runId > 0) {
        scheduleRuntimeSync(runId, { fetchArtifacts: true, delayMs: 0 });
      }
    };
    document.addEventListener("visibilitychange", recoverVisibleProject);
    window.addEventListener("focus", recoverVisibleProject);
    window.addEventListener("task-bundle-updated", recoverVisibleProject);
    return () => {
      document.removeEventListener("visibilitychange", recoverVisibleProject);
      window.removeEventListener("focus", recoverVisibleProject);
      window.removeEventListener("task-bundle-updated", recoverVisibleProject);
    };
  }, [currentFolder, currentRunId, refreshPlanAndHybrid, scheduleRuntimeSync]);

  useEffect(() => {
    // A Details-toolbar deletion also needs to release the selected task;
    // otherwise the hidden card can linger in the bottom panel after refresh.
    if (selectedNodeId && currentPlan?.nodes.some((node) => node.id === selectedNodeId && node.deleted)) {
      setSelectedNodeId(null);
    }
  }, [currentPlan?.nodes, selectedNodeId]);

  // Bottom panel drag-to-resize
  useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      if (!bottomDragRef.current) return;
      const delta = bottomDragRef.current.startY - e.clientY;
      const next = Math.min(
        700,
        Math.max(160, bottomDragRef.current.startH + delta),
      );
      setBottomPanelHeight(next);
    };
    const onMouseUp = () => {
      if (!bottomDragRef.current) return;
      bottomDragRef.current = null;
      setBottomDragging(false);
    };
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, []);

  // 2. Watch folder changes -> init stream + load plan + runtime context
  useProjectBootstrap({
    apiBaseUrl: API_BASE_URL,
    socketBaseUrl: SOCKET_IO_BASE_URL,
    enableSseFallback: ENABLE_SSE_FALLBACK,
    currentFolder,
    initSourceRef,
    initWatchdogRef,
    lastInitRequestRef,
    planSourceRef,
    workerLogSourceRef,
    workflowEventSourceRef,
    workflowEventReconnectTimerRef,
    workflowEventStreamAliveRef,
    runtimeSyncTimerRef,
    planRefreshTimerRef,
    currentRunIdRef,
    currentRunStateRef,
    socketRef,
    setMessages,
    setWorkspaceContextTokens,
    resetWorkerExecutionUiState,
    setNodeStatuses,
    setCurrentPlan,
    setCurrentRunId,
    setCurrentRunState,
    setRunArtifacts,
    resetArtifactPreviewState,
    setWorkerMemoryMap,
    handleCloseWorkerMemory,
    resetWorkerBindingState,
    resetWorkerIdentityCaches,
    setIsInitializing,
    setInitStatus,
    setWorkerLogs,
    setWorkerCells,
    setNodeTaskLogs,
    setNodeTaskCells,
    setWorkflowEventStreamAlive,
    fetchLatestHybridGraph,
    syncStatusesFromPlan,
    shouldUseRuntimeOnlySource,
    scheduleRuntimeSync,
    schedulePlanRuntimeRefresh,
    refreshPlanAndHybrid,
    normalizeExecutionLogType,
    normalizeExecutionLog,
    buildWorkerScopeKey,
    toWorkerScopeRef,
    ensureSelectedWorker,
    applyWorkerExecutionSession,
    appendWorkerRuntimeChatMessage,
    onSpecialistToolCallCompleted: () => {
      setWorkerProfileSyncRefreshNonce((value) => value + 1);
    },
    createMessage,
    getPathBaseName,
  });

  useEffect(() => {
    if (!currentFolder) {
      setExecutionMode("manual");
      return;
    }
    const saved = localStorage.getItem(
      `biolab_execution_mode::${currentFolder}`,
    );
    if (saved === "manual" || saved === "auto") {
      setExecutionMode(saved);
      return;
    }
    setExecutionMode("manual");
  }, [currentFolder]);

  useEffect(() => {
    if (!currentFolder) return;
    localStorage.setItem(
      `biolab_execution_mode::${currentFolder}`,
      executionMode,
    );
  }, [currentFolder, executionMode]);

  const handleClearMemory = async () => {
    if (!currentFolder) return;
    message.loading({ content: "Resetting project state...", key: "clear_mem" });
    try {
      const res = await fetch(`${API_BASE_URL}/api/biolab/reset_project_state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder: currentFolder }),
      });
      const data = await res.json();
      if (data.code === 200) {
        message.success({ content: "Project state reset.", key: "clear_mem" });
        // Clear local runtime panels so stale project-flow / worker failures do not linger visually.
        resetWorkerExecutionUiState();
        setWorkspaceContextTokens(null);
        setCurrentPlan(null);
        setCurrentRunId(null);
        setCurrentRunState(null);
        setNodeStatuses({});
        setHybridNodeStates({});
        setSkippedNodeRecommendationMap({});
        setRunArtifacts([]);
        resetWorkerBindingState();
        resetWorkerIdentityCaches();
        setMessages([
          {
            id: Date.now().toString(),
            role: "boss",
            content: "Project state reset. We can start over.",
            timestamp: Date.now(),
          },
        ]);
      } else {
        message.error({
          content: `Reset failed: ${data.msg}`,
          key: "clear_mem",
        });
      }
    } catch (e) {
      message.error({ content: "Network error.", key: "clear_mem" });
    }
  };

  const handleClearPlan = async () => {
    if (!currentFolder) return;
    message.loading({
      content: "Clearing plan and team...",
      key: "clear_plan",
    });
    try {
      const res = await fetch(`${API_BASE_URL}/api/biolab/clear_plan`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder: currentFolder }),
      });
      const data = await res.json();
      if (data.code === 200) {
        message.success({ content: "Plan cleared.", key: "clear_plan" });
        setCurrentPlan(null);
        setWorkspaceContextTokens(null);
        setCurrentRunId(null);
        setCurrentRunState(null);
        setNodeStatuses({});
        setHybridNodeStates({});
        setSkippedNodeRecommendationMap({});
        setRunArtifacts([]);
        resetWorkerExecutionUiState();
        resetWorkerBindingState();
        resetWorkerIdentityCaches();
      } else {
        message.error({
          content: `Clear failed: ${data.msg}`,
          key: "clear_plan",
        });
      }
    } catch (e) {
      message.error({ content: "Network error.", key: "clear_plan" });
    }
  };

  const fetchLatestWorkflowRunForControl = async (): Promise<{
    runId: number;
    state: string;
  } | null> => {
    if (!currentFolder) return null;
    try {
      const latestRes = await fetch(
        `${API_BASE_URL}/api/workflows/runs/latest?project_path=${encodeURIComponent(currentFolder)}`,
      );
      const latestData = await latestRes.json();
      const latestRunId = Number(latestData?.data?.run_id || 0);
      if (
        latestData?.code === 200 &&
        Number.isFinite(latestRunId) &&
        latestRunId > 0
      ) {
        const latestState = String(latestData?.data?.state || "").toUpperCase();
        setCurrentRunId(latestRunId);
        currentRunIdRef.current = latestRunId;
        setCurrentRunState(latestState || null);
        currentRunStateRef.current = latestState || null;
        return { runId: latestRunId, state: latestState };
      }
    } catch (err) {
      console.warn("[BioLab] latest workflow run lookup failed", err);
    }
    return null;
  };

  const isControllableRunState = (state?: string | null): boolean => {
    const normalized = String(state || "").toUpperCase();
    return (
      normalized === "RUNNING" ||
      normalized === "WAITING_APPROVAL" ||
      normalized === "PAUSED"
    );
  };

  const handleRunControlAction = async (
    action: "pause" | "resume" | "cancel",
    opts?: { suppressError?: boolean; preferLatest?: boolean },
  ): Promise<boolean> => {
    const loadingKey = `run_control_${action}`;
    const actionLabel =
      action === "pause" ? "Pause" : action === "resume" ? "Resume" : "Cancel";
    let runId = Number(currentRunIdRef.current || currentRunId || 0);
    if ((!runId || opts?.preferLatest) && currentFolder) {
      const latest = await fetchLatestWorkflowRunForControl();
      if (latest?.runId) runId = latest.runId;
    }
    if (!Number.isFinite(runId) || runId <= 0) {
      if (!opts?.suppressError)
        message.warning("There is no active workflow run.");
      return false;
    }

    message.loading({
      content: `${actionLabel}...`,
      key: loadingKey,
      duration: 0,
    });
    setRunControlLoading(true);
    try {
      let targetRunId = runId;
      let res = await fetch(
        `${API_BASE_URL}/api/workflows/runs/${targetRunId}/${action}`,
        { method: "POST" },
      );
      let data = await res.json();
      const firstMsg = String(data?.msg || "").toLowerCase();

      // The task card can outlive a stale currentRunId. If the server says the
      // run does not exist, re-resolve latest by project and retry once.
      if (
        data?.code !== 200 &&
        firstMsg.includes("run not found") &&
        currentFolder
      ) {
        const latest = await fetchLatestWorkflowRunForControl();
        if (latest?.runId && latest.runId !== targetRunId) {
          targetRunId = latest.runId;
          res = await fetch(
            `${API_BASE_URL}/api/workflows/runs/${targetRunId}/${action}`,
            { method: "POST" },
          );
          data = await res.json();
        }
      }

      if (data?.code !== 200) {
        throw new Error(data?.msg || `${actionLabel} failed.`);
      }

      if (typeof data?.data?.state === "string" && data.data.state) {
        setCurrentRunState(data.data.state);
        currentRunStateRef.current = data.data.state;
      }
      setCurrentRunId(targetRunId);
      currentRunIdRef.current = targetRunId;
      await fetchHybridGraphByRunId(targetRunId);
      await fetchRunArtifacts(targetRunId);

      const doneMsg =
        action === "pause"
          ? "Run paused."
          : action === "resume"
            ? "Run resumed."
            : "Run cancelled.";
      message.success({ content: doneMsg, key: loadingKey, duration: 2 });
      return true;
    } catch (e) {
      const errMsg = e instanceof Error ? e.message : `${actionLabel} failed.`;
      if (!opts?.suppressError) {
        message.error({ content: errMsg, key: loadingKey, duration: 3 });
      } else {
        message.destroy(loadingKey);
      }
      return false;
    } finally {
      setRunControlLoading(false);
    }
  };

  const handleNodePause = async (node: StrategyNode) => {
    if (node.action_id && node.execution_session_id) {
      const action = normalizeExecutionSessionAction({ ...node, version: node.action_version, status: node.action_status });
      if (!action) return;
      try {
        await controlTaskExecution(API_BASE_URL, currentFolder, node.execution_session_id, action,
          node.pause_state === 'paused' || node.action_status === 'paused' ? 'resume' : 'pause');
        message.success(node.pause_state === 'paused' || node.action_status === 'paused' ? "Execution resumed" : "Pause requested. Waiting for the current operation to finish.");
      } catch (error) { message.error(String(error)); }
      return;
    }
    const hybridState = String(
      hybridNodeStates[node.id] || node.hybrid_state || "",
    ).toUpperCase();
    const nodeStatus = String(
      nodeStatuses[node.id] || node.status || "",
    ).toLowerCase();
    if (
      !(
        hybridState === "RUNNING" ||
        hybridState === "QUEUED" ||
        hybridState === "WAITING_APPROVAL" ||
        nodeStatus === "running"
      )
    ) {
      message.info("This task is not running.");
      return;
    }

    const latest = await fetchLatestWorkflowRunForControl();
    const activeRunId = Number(
      latest?.runId || currentRunIdRef.current || currentRunId || 0,
    );
    const activeRunState = String(
      latest?.state || currentRunStateRef.current || currentRunState || "",
    ).toUpperCase();
    if (activeRunId > 0 && isControllableRunState(activeRunState)) {
      const paused = await handleRunControlAction("pause", {
        suppressError: true,
      });
      if (paused) return;
    }

    message.info(
      "Historical workflow nodes cannot control a Specialist Runtime. Use Stop on the active Action card.",
    );
  };

  const handleNodeCancel = async (node: StrategyNode) => {
    const hybridState = String(
      hybridNodeStates[node.id] || node.hybrid_state || "",
    ).toUpperCase();
    const nodeStatus = String(
      nodeStatuses[node.id] || node.status || "",
    ).toLowerCase();
    if (
      !(
        hybridState === "RUNNING" ||
        hybridState === "QUEUED" ||
        hybridState === "WAITING_APPROVAL" ||
        nodeStatus === "running"
      )
    ) {
      message.info("This task is not active.");
      return;
    }
    if (!currentRunId) {
      message.error("There is no active workflow run.");
      if (currentFolder) {
        await fetchLatestHybridGraph(currentFolder);
      }
      return;
    }
    const loadingKey = `cancel_node_${node.id}`;
    message.loading({
      content: `Running Cancel ${node.label}...`,
      key: loadingKey,
      duration: 0,
    });
    try {
      const res = await fetch(
        `${API_BASE_URL}/api/workflows/runs/${currentRunId}/nodes/${node.id}/cancel`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            include_downstream: true,
            reason: "Cancelled from task card",
          }),
        },
      );
      const data = await res.json();
      if (data?.code !== 200) {
        throw new Error(data?.msg || "CancelTaskFailed.");
      }
      if (typeof data?.data?.state === "string" && data.data.state) {
        setCurrentRunState(data.data.state);
      }
      await fetchHybridGraphByRunId(currentRunId);
      await fetchRunArtifacts(currentRunId);
      message.success({
        content: "Task cancelled.",
        key: loadingKey,
        duration: 2,
      });
    } catch (e) {
      const errMsg = e instanceof Error ? e.message : "CancelTaskFailed.";
      message.error({ content: errMsg, key: loadingKey, duration: 3 });
    }
  };

  const handleDeleteNode = async (node: StrategyNode) => {
    if (!currentFolder) {
      message.error("Select a project folder first.");
      return;
    }
    if (node.type === 'execution_action' || (node.action_id && node.execution_session_id)) {
      if (!canRecycleExecutionAction(node)) {
        message.warning("Stop the active execution before deleting the entire task.");
        return;
      }
      // New Actions must never mutate just the legacy canvas projection.
      Modal.confirm({
        title: `Delete entire task ${node.task_no || node.label}？`,
        content: "Original and updated result folders move to trash and can be restored. Downstream tasks remain. To stop only the update, use Cancel update.",
        okText: "Move to trash", cancelText: "Keep", okButtonProps: { danger: true },
        onOk: async () => {
          try {
            await taskBundleRequest(API_BASE_URL, currentFolder,
              `/${encodeURIComponent(node.action_id || node.id)}/trash`, 'POST',
              { expected_action_version: node.action_version });
            if (selectedNodeId === node.id) setSelectedNodeId(null);
            taskBundleChanged();
            await refreshPlanAndHybrid(currentFolder);
            message.success("Task and folder moved to trash. They can be restored.");
          } catch (error) {
            message.error(error instanceof Error ? error.message : "Deletion failed");
            throw error;
          }
        },
      });
      return;
    }
    const hybridState = String(
      hybridNodeStates[node.id] || node.hybrid_state || "",
    ).toUpperCase();
    const nodeStatus = String(
      nodeStatuses[node.id] || node.status || "",
    ).toLowerCase();
    if (
      ["RUNNING", "QUEUED", "WAITING_APPROVAL"].includes(hybridState) ||
      nodeStatus === "running"
    ) {
      message.warning(
        "Running or queued tasks cannot be deleted. Please cancel them first.",
      );
      return;
    }

    const loadingKey = `delete_node_${node.id}`;
    message.loading({
      content: `Deleting ${node.label}...`,
      key: loadingKey,
      duration: 0,
    });
    try {
      const res = await fetch(`${API_BASE_URL}/api/worker/delete_node`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_folder: currentFolder,
          node_id: node.id,
          ...(currentRunId && currentRunId > 0 ? { run_id: currentRunId } : {}),
        }),
      });
      const data = await res.json();
      if (data?.code !== 200)
        throw new Error(data?.msg || "Failed to delete task.");
      if (data?.data?.plan) setCurrentPlan(data.data.plan);

      const deletedIds: string[] = Array.isArray(data?.data?.deleted_node_ids)
        ? (data.data.deleted_node_ids as unknown[]).map(String)
        : [node.id];
      setNodeStatuses((prev) => {
        const next = { ...prev };
        deletedIds.forEach((id) => delete next[id]);
        return next;
      });
      setHybridNodeStates((prev) => {
        const next = { ...prev };
        deletedIds.forEach((id) => delete next[id]);
        return next;
      });
      deletedIds.forEach((id) => {
        delete nodeRunClickLockRef.current[id];
        delete nodeDispatchInFlightRef.current[id];
      });

      message.success({
        content: `Deleted ${deletedIds.length} task(s).`,
        key: loadingKey,
        duration: 2,
      });
      await refreshPlanAndHybrid(currentFolder);

      const downstreamCount = deletedIds.length - 1;
      setMessages((prev) => [
        ...prev,
        createMessage({
          id: `pi_delete_${Date.now()}`,
          role: "boss",
          content: `Task **${node.label}**${downstreamCount > 0 ? ` and its ${downstreamCount} downstream dependenc${downstreamCount === 1 ? "y" : "ies"}` : ""} deleted. The workflow is now interrupted. Re-plan the next steps based on the current data?`,
          timestamp: Date.now(),
        }),
      ]);
    } catch (e) {
      const errMsg = e instanceof Error ? e.message : "Failed to delete task.";
      message.error({ content: errMsg, key: loadingKey, duration: 3 });
    }
  };

  const handleApproveNode = async (
    node: StrategyNode,
    decision: "APPROVE" | "REJECT",
  ) => {
    if (!currentFolder) {
      message.error("Current project folder is missing.");
      return;
    }
    if (!currentRunId) {
      message.error("There is no active workflow run.");
      await fetchLatestHybridGraph(currentFolder);
      return;
    }

    const comment =
      decision === "REJECT"
        ? window.prompt(
            `Enter a reason for rejecting  "${node.label}" (optional):`,
          ) || ""
        : "";

    const loadingKey = `approve_${node.id}`;
    message.loading({
      key: loadingKey,
      content:
        decision === "APPROVE" ? "Reviewing node..." : "Rejecting node...",
    });

    try {
      const res = await fetch(
        `${API_BASE_URL}/api/workflows/runs/${currentRunId}/approve`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            node_id: node.id,
            decision,
            assignee: "ProjectFlow",
            comment,
          }),
        },
      );
      const data = await res.json();
      if (data.code !== 200) {
        message.error({
          key: loadingKey,
          content: data.msg || "Review failed.",
        });
        return;
      }
      message.success({
        key: loadingKey,
        content: decision === "APPROVE" ? "Node approved." : "Node rejected.",
      });
      await refreshPlanAndHybrid(currentFolder);
    } catch (e) {
      message.error({ key: loadingKey, content: "Approval request failed." });
    }
  };

  const ensureWorkflowRunForExecution = async (opts?: {
    autostart?: boolean;
  }): Promise<number | null> => {
    if (!currentFolder) return null;
    const shouldAutostart = opts?.autostart !== false;
    let runId = currentRunId && currentRunId > 0 ? currentRunId : null;

    if (!runId) {
      const latestRes = await fetch(
        `${API_BASE_URL}/api/workflows/runs/latest?project_path=${encodeURIComponent(currentFolder)}`,
      );
      const latestData = await latestRes.json();
      const latestRunId = Number(latestData?.data?.run_id || 0);
      if (latestData?.code === 200 && latestRunId > 0) {
        runId = latestRunId;
        setCurrentRunId(latestRunId);
        setCurrentRunState(latestData?.data?.state || null);
      }
    }

    if (!runId) {
      const createRes = await fetch(`${API_BASE_URL}/api/workflows/runs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_path: currentFolder }),
      });
      const createData = await createRes.json();
      const createdRunId = Number(createData?.data?.run_id || 0);
      if (createData?.code !== 200 || createdRunId <= 0) {
        return null;
      }
      runId = createdRunId;
      setCurrentRunId(createdRunId);
      setCurrentRunState(createData?.data?.state || null);
    }

    if (!runId || runId <= 0) return null;

    if (shouldAutostart) {
      try {
        const startRes = await fetch(
          `${API_BASE_URL}/api/workflows/runs/${runId}/start`,
          { method: "POST" },
        );
        const startData = await startRes.json();
        if (startData?.code === 200 && startData?.data?.state) {
          setCurrentRunState(startData.data.state);
        }
      } catch (e) {
        // no-op: run may already be running
      }
    }

    await fetchHybridGraphByRunId(runId);
    return runId;
  };

  const handleBindNodeWorker = async (
    node: StrategyNode,
    rosterEntryId: string,
  ) => {
    if (!currentFolder) {
      message.error("Select a project folder first.");
      return;
    }
    if (isNodeBindingRuntimeLocked(node)) {
      message.warning(
        "This task is running or queued. Change binding after it finishes or is cancelled.",
      );
      return;
    }
    const nextBindingValue = String(rosterEntryId || "").trim();
    const workerIdMatch = nextBindingValue.match(/^worker:(\d+)$/);
    const nextWorkerId = workerIdMatch ? Number(workerIdMatch[1]) : 0;
    const nextEntryId = workerIdMatch ? "" : nextBindingValue;
    if (!nextEntryId && (!Number.isFinite(nextWorkerId) || nextWorkerId <= 0)) {
      message.warning("Select a project Specialist.");
      return;
    }

    setNodeBindingLoadingMap((prev) => ({ ...prev, [node.id]: true }));
    try {
      const res = await fetch(`${API_BASE_URL}/api/worker/bind_node`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_folder: currentFolder,
          node_id: node.id,
          ...(nextEntryId ? { roster_entry_id: nextEntryId } : {}),
          ...(nextWorkerId > 0 ? { worker_id: nextWorkerId } : {}),
          binding_locked: true,
          ...(currentRunId && currentRunId > 0 ? { run_id: currentRunId } : {}),
        }),
      });
      const data = await res.json();
      if (data?.code !== 200) {
        throw new Error(data?.msg || "Failed to bind the Specialist to this task.");
      }
      if (data?.data?.plan) {
        setCurrentPlan(data.data.plan);
      }
      await refreshPlanAndHybrid(currentFolder);
    } catch (err: any) {
      message.error(
        err?.message ? String(err.message) : "Failed to bind the Specialist to this task.",
      );
    } finally {
      setNodeBindingLoadingMap((prev) => ({ ...prev, [node.id]: false }));
    }
  };

  const handleAcceptNodeRecommendation = async (
    node: StrategyNode,
    recommendation: any,
  ) => {
    if (!currentFolder) {
      message.error("Select a project folder first.");
      return;
    }
    if (isNodeBindingRuntimeLocked(node)) {
      message.warning(
        "This task is running or queued. Change binding after it finishes or is cancelled.",
      );
      return;
    }
    const workerType = String(
      recommendation?.worker_type || node.worker_type || "",
    ).trim();
    const recommendedWorkerId = Number(
      recommendation?.recommended_worker_id || 0,
    );
    const shouldCreate =
      !!recommendation?.can_create_from_template &&
      (!Number.isFinite(recommendedWorkerId) || recommendedWorkerId <= 0);
    if (
      !workerType ||
      (!shouldCreate &&
        (!Number.isFinite(recommendedWorkerId) || recommendedWorkerId <= 0))
    ) {
      message.warning("No actionable Specialist recommendation is available.");
      return;
    }

    setNodeBindingLoadingMap((prev) => ({ ...prev, [node.id]: true }));
    try {
      const rawRosterEntryId = String(
        recommendation?.roster_entry_id || node.selected_roster_entry_id || "",
      ).trim();
      const rosterEntryIsShared =
        !!rawRosterEntryId &&
        !!currentPlan?.nodes?.some(
          (item) =>
            item.id !== node.id &&
            String(item.selected_roster_entry_id || "").trim() ===
              rawRosterEntryId,
        );
      // If multiple tasks still point at the same project placeholder, do
      // not update that shared slot. Create/use a concrete roster entry and
      // bind only this task card to it.
      const rosterEntryId = rosterEntryIsShared ? "" : rawRosterEntryId;
      const acceptRes = await fetch(
        `${API_BASE_URL}/api/worker/accept_node_recommendation`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            current_folder: currentFolder,
            node_id: node.id,
            worker_type: workerType,
            worker_id:
              Number.isFinite(recommendedWorkerId) && recommendedWorkerId > 0
                ? recommendedWorkerId
                : 0,
            ...(rosterEntryId ? { roster_entry_id: rosterEntryId } : {}),
            binding_locked: true,
            ...(currentRunId && currentRunId > 0
              ? { run_id: currentRunId }
              : {}),
            ...(shouldCreate
              ? {
                  create_if_missing: true,
                  worker_name: String(
                    recommendation?.plan_worker?.worker_name ||
                      `Specialist_${workerType}`,
                  ).trim(),
                  persona_prompt: String(
                    recommendation?.plan_worker?.persona_prompt ||
                      `You are a helpful expert in ${workerType}.`,
                  ).trim(),
                }
              : {}),
          }),
        },
      );
      const acceptData = await acceptRes.json();
      if (!acceptRes.ok || acceptData?.code !== 200) {
        throw new Error(
          acceptData?.msg || "Failed to accept Specialist recommendation.",
        );
      }

      const updatedPlan = acceptData?.data?.plan;
      const resolvedWorkerId = Number(
        acceptData?.data?.worker_id || recommendedWorkerId || 0,
      );
      const resolvedRosterEntryId = String(
        acceptData?.data?.roster_entry_id || rosterEntryId || "",
      ).trim();
      if (!Number.isFinite(resolvedWorkerId) || resolvedWorkerId <= 0) {
        throw new Error(
          "Recommended Specialist was accepted but no profile id was returned.",
        );
      }

      if (updatedPlan) {
        setCurrentPlan(updatedPlan);
      }
      setResolvedWorkerDbId(
        {
          workerType,
          workerId: resolvedWorkerId,
          rosterEntryId: resolvedRosterEntryId || undefined,
        },
        resolvedWorkerId,
      );
      setSkippedNodeRecommendationMap((prev) => {
        const next = { ...prev };
        delete next[node.id];
        return next;
      });
      message.success(`Specialist #${resolvedWorkerId} bound to "${node.label}".`);
      window.setTimeout(() => {
        refreshPlanAndHybrid(currentFolder);
      }, 0);
    } catch (err: any) {
      message.error(
        err?.message
          ? String(err.message)
          : "Failed to accept Specialist recommendation.",
      );
    } finally {
      setNodeBindingLoadingMap((prev) => ({ ...prev, [node.id]: false }));
    }
  };

  const handleSkipNodeRecommendation = (
    node: StrategyNode,
    recommendation: any,
  ) => {
    setSkippedNodeRecommendationMap((prev) => ({
      ...prev,
      [node.id]: getNodeRecommendationKey(node, recommendation),
    }));
  };

  // 4. Handle worker task execution
  const handleRunTask = async (_node: StrategyNode) => {
    message.info(
      "Task execution is managed by the unified Action card. Historical nodes are read-only.",
    );
  };
  const handleOpenWorkerCenterPicker = async () => {
    if (!currentFolder) {
      message.warning("Please select a project folder first.");
      return;
    }
    setWorkerCenterPickerOpen(true);
    setWorkerCenterPickerLoading(true);
    setWorkerCenterPickerQuery("");
    try {
      const res = await fetch(
        `${API_BASE_URL}/api/worker/saved?saved_only=1&limit=100`,
      );
      const payload = await res.json();
      if (!res.ok || payload?.code !== 200) {
        throw new Error(payload?.msg || `HTTP ${res.status}`);
      }
      setWorkerCenterPickerItems(
        Array.isArray(payload?.data) ? payload.data : [],
      );
    } catch (err: any) {
      message.error(
        `Failed to load Specialist Hub: ${err?.message || "unknown error"}`,
      );
    } finally {
      setWorkerCenterPickerLoading(false);
    }
  };

  const handleAddWorkerFromCenter = async (workerItem: any) => {
    if (!currentFolder) {
      message.warning("Please select a project folder first.");
      return;
    }
    const workerId = Number(workerItem?.id || 0);
    const workerType = String(workerItem?.worker_type || "").trim();
    if (!Number.isFinite(workerId) || workerId <= 0 || !workerType) {
      message.error("This saved Specialist is missing a valid profile id or type.");
      return;
    }
    setWorkerCenterAddingId(workerId);
    try {
      const res = await fetch(`${API_BASE_URL}/api/worker/bind_team`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_folder: currentFolder,
          run_id: currentRunId || undefined,
          selections: [
            {
              worker_type: workerType,
              worker_id: workerId,
              worker_name: workerItem.worker_name || `Worker ${workerId}`,
              roster_only: true,
            },
          ],
        }),
      });
      const payload = await readWorkerTeamResponse(res);
      message.success(
        `Added ${workerItem.worker_name || `Worker ${workerId}`} to the project team.`,
      );
      setWorkerCenterPickerOpen(false);
      if (payload?.data?.plan && typeof payload.data.plan === "object") {
        setCurrentPlan(payload.data.plan);
      }
      await refreshPlanAndHybrid(currentFolder);
    } catch (err: any) {
      message.error(`Failed to add Specialist: ${err?.message || "unknown error"}`);
    } finally {
      setWorkerCenterAddingId(null);
    }
  };

  const handleRemoveWorkerFromProject = (workerItem: any) => {
    if (!currentFolder) {
      message.warning("Please select a project folder first.");
      return;
    }
    const workerRef = toWorkerScopeRef(workerItem);
    const rosterEntryId = String(workerItem?.roster_entry_id || "").trim();
    const specialistInstanceId = String(
      workerItem?.specialist_instance_id || "",
    ).trim();
    const workerId = Number(workerItem?.worker_id || 0);
    const scopeKey = String(
      workerItem?.scopeKey || workerItem?.__key || workerRef?.scopeKey || "",
    ).trim();
    const displayName = String(
      workerItem?.worker_name || workerItem?.worker_type || "this Specialist",
    ).trim();

    Modal.confirm({
      title: `Remove ${displayName} from this project?`,
      content:
        "This removes the project roster assignment and conversation bindings. " +
        "The reusable Specialist profile, packages, snapshot, and preserved instance workspace are not deleted.",
      okText: "Remove",
      okButtonProps: { danger: true },
      cancelText: "Keep",
      onOk: async () => {
        setWorkerTeamRemovingKey(scopeKey || rosterEntryId || String(workerId));
        try {
          const response = await fetch(
            `${API_BASE_URL}/api/worker/remove_from_team`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                current_folder: currentFolder,
                run_id: currentRunId || undefined,
                roster_entry_id: rosterEntryId || undefined,
                specialist_instance_id: specialistInstanceId || undefined,
                worker_id:
                  Number.isFinite(workerId) && workerId > 0
                    ? workerId
                    : undefined,
              }),
            },
          );
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || Number(payload?.code || 0) !== 200) {
            throw new Error(payload?.msg || `HTTP ${response.status}`);
          }
          if (payload?.data?.plan && typeof payload.data.plan === "object") {
            setCurrentPlan(payload.data.plan);
          }
          if (scopeKey && selectedWorker === scopeKey) {
            setSelectedWorker(null);
          }
          const openChatScope = toWorkerScopeRef(workerChatWorker)?.scopeKey;
          if (scopeKey && openChatScope === scopeKey) {
            handleCloseWorkerChat();
          }
          if (
            specialistInstanceId &&
            projectMapTarget?.specialistInstanceId === specialistInstanceId
          ) {
            setProjectMapTarget(null);
          }
          message.success(`${displayName} removed from the project team.`);
          await refreshPlanAndHybrid(currentFolder);
        } catch (error: any) {
          message.error(
            `Failed to remove Specialist: ${error?.message || "unknown error"}`,
          );
          throw error;
        } finally {
          setWorkerTeamRemovingKey(null);
        }
      },
    });
  };

  const handleSyncWorkerFromProfile = async (workerItem: any) => {
    if (!currentFolder) {
      message.warning("Please select a project folder first.");
      return;
    }
    const specialistInstanceId = String(
      workerItem?.specialist_instance_id || "",
    ).trim();
    if (!specialistInstanceId) {
      message.warning("This project Specialist has no bound instance yet.");
      return;
    }
    const workerRef = toWorkerScopeRef(workerItem);
    const scopeKey = String(
      workerItem?.scopeKey || workerItem?.__key || workerRef?.scopeKey || "",
    ).trim();
    const displayName = String(
      workerItem?.worker_name || workerItem?.worker_type || "this Specialist",
    ).trim();

    setWorkerTeamSyncingKey(scopeKey || specialistInstanceId);
    let status: any;
    try {
      const params = new URLSearchParams({
        project_path: currentFolder,
        specialist_instance_id: specialistInstanceId,
        fresh: "1", // the user is about to act on this comparison
      });
      const response = await fetch(
        `${API_BASE_URL}/api/worker/project_specialist_sync?${params.toString()}`,
      );
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `HTTP ${response.status}`);
      }
      status = payload?.data || {};
      setWorkerProfileSyncStatusMap((previous) => ({
        ...previous,
        [specialistInstanceId]: { ...status, loading: false, error: "" },
      }));
    } catch (error: any) {
      setWorkerTeamSyncingKey(null);
      message.error(
        `Could not inspect Specialist updates: ${error?.message || "unknown error"}`,
      );
      return;
    }
    setWorkerTeamSyncingKey(null);

    const localConfigChanges = Array.isArray(status?.local_config_changes)
      ? status.local_config_changes.filter((row: any) => row && row.path)
      : [];
    const localSkillChanges = Array.isArray(status?.local_skill_changes)
      ? status.local_skill_changes.filter((row: any) => row && row.path)
      : [];
    const addedSkillIds = Array.from(
      new Set<string>(
        localSkillChanges
          .filter(
            (row: any) =>
              String(row?.change || "").toLowerCase() === "added" &&
              String(row?.skill_id || "").trim(),
          )
          .map((row: any) => String(row.skill_id).trim()),
      ),
    );
    const individualSkillChanges = localSkillChanges.filter(
      (row: any) =>
        !addedSkillIds.includes(String(row?.skill_id || "").trim()),
    );
    const environmentChanges = Array.isArray(
      status?.environment_change_details?.changes,
    )
      ? status.environment_change_details.changes.filter(Boolean)
      : [];
    const hasProjectChanges = Boolean(
      status?.project_modified ||
        status?.environment_modified ||
        localConfigChanges.length > 0 ||
        localSkillChanges.length > 0,
    );

    if (hasProjectChanges) {
      const projectName = String(
        currentFolder.split(/[\\/]/).filter(Boolean).pop() || "Project",
      ).trim();
      let saveAsName = `${displayName} · ${projectName}`;
      let reviewModal: any;
      const hasActiveSessions =
        (Array.isArray(status?.active_sessions) &&
          status.active_sessions.length > 0) ||
        (Array.isArray(status?.active_chat_run_ids) &&
          status.active_chat_run_ids.length > 0);

      const describeChange = (row: any) => {
        const rawChange = String(row?.change || "modified")
          .trim()
          .toLowerCase();
        const changeLabel: Record<string, string> = {
          added: "added",
          modified: "modified",
          deleted: "deleted",
        };
        return `${String(row?.path || "unknown file")} · ${
          changeLabel[rawChange] || rawChange
        }`;
      };

      const applyProjectChanges = async (
        action: "save_as" | "overwrite" | "discard",
      ) => {
        if (action === "save_as" && !saveAsName.trim()) {
          message.warning("Enter a name for the new Specialist.");
          return;
        }
        setWorkerTeamSyncingKey(scopeKey || specialistInstanceId);
        try {
          const response = await fetch(
            `${API_BASE_URL}/api/worker/project_specialist_changes`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                project_path: currentFolder,
                specialist_instance_id: specialistInstanceId,
                action,
                new_name: action === "save_as" ? saveAsName.trim() : undefined,
                include_config: Boolean(status?.project_config_modified),
                include_skills: Boolean(status?.project_skills_modified),
                include_environment: Boolean(status?.environment_modified),
              }),
            },
          );
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || Number(payload?.code || 0) !== 200) {
            throw new Error(payload?.msg || `HTTP ${response.status}`);
          }
          if (payload?.data?.plan && typeof payload.data.plan === "object") {
            setCurrentPlan(payload.data.plan);
          }
          const latestStatus = payload?.data?.status || {};
          setWorkerProfileSyncStatusMap((previous) => ({
            ...previous,
            [specialistInstanceId]: {
              ...latestStatus,
              loading: false,
              error: "",
            },
          }));
          reviewModal?.destroy?.();
          const warnings = Array.isArray(payload?.data?.warnings)
            ? payload.data.warnings.filter(Boolean)
            : [];
          const successText =
            action === "save_as"
              ? `Saved as new Specialist: ${saveAsName.trim()}`
              : action === "overwrite"
                ? `${displayName} was backed up and overwritten.`
                : `Specialist changes were discarded and ${displayName} was synced to the latest version.`;
          if (warnings.length > 0) {
            message.warning(`${successText} ${warnings.join(" ")}`);
          } else {
            message.success(successText);
          }
          await refreshPlanAndHybrid(currentFolder);
          await handleRefreshWorkerMemory(workerItem);
        } catch (error: any) {
          message.error(
            `Could not apply Specialist changes: ${
              error?.message || "unknown error"
            }`,
          );
        } finally {
          setWorkerTeamSyncingKey(null);
        }
      };

      const confirmDestructiveAction = (
        action: "overwrite" | "discard",
      ) => {
        Modal.confirm({
          title:
            action === "overwrite"
              ? `Overwrite ${displayName}?`
              : "Discard all Specialist modifications?",
          content:
            action === "overwrite"
              ? "The current reusable Specialist will be backed up before its Profile and package environment are updated."
              : "This project copy's Profile, Skills, and package changes will be removed, then the Specialist will sync to the latest reusable version.",
          okText:
            action === "overwrite"
              ? "Back up and overwrite"
              : "Discard and sync latest",
          okButtonProps: { danger: action === "discard" },
          cancelText: "Cancel",
          onOk: () => applyProjectChanges(action),
        });
      };

      reviewModal = Modal.confirm({
        title: `${displayName} · Specialist modified`,
        width: 640,
        icon: null,
        footer: null,
        content: (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div style={{ color: "#64748b", fontSize: 12 }}>
              This project instance differs from its reusable Specialist. Review the
              concrete changes, then choose how to resolve them.
            </div>

            <div
              style={{
                border: "1px solid #e2e8f0",
                borderRadius: 8,
                padding: "10px 12px",
                maxHeight: 230,
                overflowY: "auto",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              {localConfigChanges.map((row: any) => (
                <div key={`config-${row.path}`} style={{ fontSize: 12 }}>
                  <Tag color="blue">Profile</Tag>
                  {describeChange(row)}
                </div>
              ))}
              {addedSkillIds.map((skillId) => (
                <div key={`new-skill-${skillId}`} style={{ fontSize: 12 }}>
                  <Tag color="purple">Skill</Tag>
                  New Skill: {skillId}
                </div>
              ))}
              {individualSkillChanges.map((row: any) => (
                <div key={`skill-${row.path}`} style={{ fontSize: 12 }}>
                  <Tag color="purple">Skill</Tag>
                  {describeChange(row)}
                </div>
              ))}
              {status?.environment_modified ? (
                <div style={{ fontSize: 12 }}>
                  <Tag color="orange">Environment</Tag>
                  Environment modified
                  {environmentChanges.length > 0 ? (
                    <div
                      style={{
                        color: "#64748b",
                        marginTop: 5,
                        paddingLeft: 6,
                        display: "flex",
                        flexDirection: "column",
                        gap: 3,
                      }}
                    >
                      {environmentChanges.slice(-10).map((row: any, index: number) => (
                        <span key={`environment-${index}`}>
                          {String(
                            row?.summary ||
                              row?.package_name ||
                              row?.tool ||
                              "Package environment changed",
                          )}
                        </span>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
              {localConfigChanges.length === 0 &&
              localSkillChanges.length === 0 &&
              !status?.environment_modified ? (
                <div style={{ color: "#94a3b8", fontSize: 12 }}>
                  No detailed change records are available.
                </div>
              ) : null}
            </div>

            {Array.isArray(status?.conflict_paths) &&
            status.conflict_paths.length > 0 ? (
              <div style={{ color: "#dc2626", fontSize: 12 }}>
                Both the project and Specialist Center changed: {" "}
                {status.conflict_paths.join(", ")}. Choose explicitly which version
                to keep.
              </div>
            ) : null}
            {status?.baseline_known === false ? (
              <div style={{ color: "#b45309", fontSize: 11 }}>
                This is a legacy instance without a saved baseline; differences are
                compared with the current Specialist Center version.
              </div>
            ) : null}
            {hasActiveSessions ? (
              <div style={{ color: "#dc2626", fontSize: 12 }}>
                Stop active tasks and chat replies before resolving these changes.
              </div>
            ) : null}

            <div
              style={{
                borderTop: "1px solid #e2e8f0",
                paddingTop: 12,
                display: "flex",
                flexDirection: "column",
                gap: 9,
              }}
            >
              <Input
                defaultValue={saveAsName}
                maxLength={160}
                placeholder="New Specialist name"
                onChange={(event) => {
                  saveAsName = event.target.value;
                }}
              />
              <Button
                type="primary"
                disabled={hasActiveSessions}
                onClick={() => void applyProjectChanges("save_as")}
              >
                1. Save as new Specialist
              </Button>
              <Button
                disabled={hasActiveSessions}
                onClick={() => confirmDestructiveAction("overwrite")}
              >
                2. Overwrite original Specialist (backup first)
              </Button>
              <Button
                danger
                disabled={hasActiveSessions}
                onClick={() => confirmDestructiveAction("discard")}
              >
                3. Discard Specialist changes and sync latest
              </Button>
            </div>
          </div>
        ),
      });
      return;
    }

    let syncConfig = Boolean(status?.config_update_available);
    let syncSkills = Boolean(status?.skills_update_available);
    let syncEnvironment = Boolean(status?.environment_update_available);
    const initiallyUpToDate = !syncConfig && !syncSkills && !syncEnvironment;
    const hasLatestEnvironment = Boolean(status?.latest_environment_version_id);
    if (!hasLatestEnvironment) syncEnvironment = false;
    const hasActiveSessions =
      (Array.isArray(status?.active_sessions) && status.active_sessions.length > 0) ||
      (Array.isArray(status?.active_chat_run_ids) &&
        status.active_chat_run_ids.length > 0);

    Modal.confirm({
      title: `Sync ${displayName} to the latest Profile?`,
      width: 520,
      content: (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ color: "#64748b", fontSize: 12 }}>
            Only this project instance will be updated. Other projects remain pinned.
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Tag color={initiallyUpToDate ? "success" : "orange"}>
              {initiallyUpToDate ? "Already up to date" : "Update available"}
            </Tag>
            {status?.last_sync_at ? (
              <span style={{ color: "#94a3b8", fontSize: 11 }}>
                Last sync: {new Date(status.last_sync_at).toLocaleString()}
              </span>
            ) : null}
          </div>
          <Checkbox
            defaultChecked={syncConfig}
            onChange={(event) => {
              syncConfig = event.target.checked;
            }}
          >
            Configuration — {status?.config_update_available ? "different" : "same as Center"}
          </Checkbox>
          <Checkbox
            defaultChecked={syncSkills}
            onChange={(event) => {
              syncSkills = event.target.checked;
            }}
          >
            Skills — {status?.skills_update_available ? "different" : "same as Center"}
          </Checkbox>
          <Checkbox
            defaultChecked={syncEnvironment}
            disabled={!hasLatestEnvironment}
            onChange={(event) => {
              syncEnvironment = event.target.checked;
            }}
          >
            Package environment — {status?.environment_update_available ? "different" : "same as Center"}
          </Checkbox>
          <div style={{ color: "#94a3b8", fontSize: 11, wordBreak: "break-all" }}>
            Current image: {status?.current_environment_version_id || "base image"}
            <br />
            Latest image: {status?.latest_environment_version_id || "no saved snapshot"}
          </div>
          {hasActiveSessions ? (
            <div style={{ color: "#dc2626", fontSize: 12 }}>
              This Specialist has active tasks. Stop or cancel them before syncing.
            </div>
          ) : null}
          <div style={{ color: "#64748b", fontSize: 11 }}>
            If its container is running, it will be stopped and restarted. A local
            backup of replaced configuration and Skills is retained in the project.
          </div>
        </div>
      ),
      okText: initiallyUpToDate ? "Close" : "Sync latest",
      cancelText: "Cancel",
      okButtonProps: { disabled: hasActiveSessions },
      onOk: async () => {
        if (!syncConfig && !syncSkills && !syncEnvironment) {
          if (initiallyUpToDate) return;
          message.warning("Select at least one item to sync.");
          return Promise.reject(new Error("No sync item selected"));
        }
        setWorkerTeamSyncingKey(scopeKey || specialistInstanceId);
        try {
          const response = await fetch(
            `${API_BASE_URL}/api/worker/project_specialist_sync`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                project_path: currentFolder,
                specialist_instance_id: specialistInstanceId,
                sync_config: syncConfig,
                sync_skills: syncSkills,
                sync_environment: syncEnvironment,
                restart: true,
              }),
            },
          );
          const payload = await response.json().catch(() => ({}));
          if (!response.ok || Number(payload?.code || 0) !== 200) {
            throw new Error(payload?.msg || `HTTP ${response.status}`);
          }
          if (payload?.data?.plan && typeof payload.data.plan === "object") {
            setCurrentPlan(payload.data.plan);
          }
          const latestStatus = payload?.data?.status || {};
          setWorkerProfileSyncStatusMap((previous) => ({
            ...previous,
            [specialistInstanceId]: {
              ...latestStatus,
              loading: false,
              error: "",
            },
          }));
          const warnings = Array.isArray(payload?.data?.warnings)
            ? payload.data.warnings.filter(Boolean)
            : [];
          if (warnings.length > 0) {
            message.warning(warnings.join(" "));
          } else {
            message.success(
              payload?.data?.restarted
                ? `${displayName} synced and restarted.`
                : `${displayName} synced. The latest environment will be used on next start.`,
            );
          }
          const syncedParts = [
            syncConfig ? "Configuration" : "",
            syncSkills ? "Skills" : "",
            syncEnvironment ? "Package environment" : "",
          ].filter(Boolean);
          Modal.success({
            title: `${displayName} is now up to date`,
            content: (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div>Synced: {syncedParts.join(", ")}</div>
                <div style={{ color: "#64748b", fontSize: 12 }}>
                  {payload?.data?.restarted
                    ? "The project Specialist container was restarted."
                    : "The synchronized version is ready for the next start."}
                </div>
              </div>
            ),
          });
          await refreshPlanAndHybrid(currentFolder);
          await handleRefreshWorkerMemory(workerItem);
        } catch (error: any) {
          message.error(
            `Failed to sync Specialist: ${error?.message || "unknown error"}`,
          );
          throw error;
        } finally {
          setWorkerTeamSyncingKey(null);
        }
      },
    });
  };

  const handleSaveWorker = async (
    workerLike: any,
    saveType: "recipe" | "snapshot",
  ) => {
    const workerRef = toWorkerScopeRef(workerLike);
    const workerType =
      workerRef?.workerType ||
      (typeof workerLike === "string" ? workerLike : "");
    const dbId = workerRef
      ? resolveWorkerDbId(workerRef)
      : resolveWorkerDbId(workerType);
    if (!dbId) {
      message.error("Cannot save an environment version: this Specialist has not run yet.");
      return;
    }
    const tips =
      saveType === "snapshot" ? "Saving snapshot..." : "Saving recipe...";
    message.loading({ content: tips, key: "saving_worker", duration: 0 });

    try {
      const res = await fetch(`${API_BASE_URL}/api/worker/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          worker_id: dbId,
          save_type: saveType,
          folder: currentFolder || undefined,
        }),
      });
      const data = await res.json();
      if (data.code === 200) {
        message.success({
          content: `Saved successfully: ${data.msg}`,
          key: "saving_worker",
          duration: 3,
        });
        if (saveType === "snapshot") {
          const savedKey = workerRef?.scopeKey || workerType;
          setSavedWorkers((prev) =>
            prev.includes(savedKey) ? prev : [...prev, savedKey],
          );
        }
      } else {
        message.error({
          content: `Save failed: ${data.msg}`,
          key: "saving_worker",
          duration: 4,
        });
      }
    } catch (e) {
      message.error({
        content: "Network error.",
        key: "saving_worker",
        duration: 4,
      });
    }
  };

  // ─── Worker training ──────────────────────────────────────────────────────
  const handleTrainWorker = React.useCallback(
    (workerLike: any) => {
      const workerRef = toWorkerScopeRef(workerLike);
      const dbId = workerRef ? resolveWorkerDbId(workerRef) : null;
      if (!dbId) {
        message.warning("Specialist has no compatibility profile ID yet; run a task first.");
        return;
      }
      const name = workerRef?.workerName || workerRef?.workerType || "Specialist";
      setWorkerTrainTarget({ workerId: dbId, workerName: name });
      setNodeTaskLogs((prev) => ({ ...prev, __train__: [] }));
      setWorkerTrainVisible(true);
    },
    [toWorkerScopeRef, resolveWorkerDbId],
  );

  const handleTrainSnapshotSave = React.useCallback(
    async (workerId: number) => {
      if (!workerId) return;
      message.loading({
        content: "Saving snapshot…",
        key: "saving_worker",
        duration: 0,
      });
      try {
        const res = await fetch(`${API_BASE_URL}/api/worker/save`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            worker_id: workerId,
            save_type: "snapshot",
            folder: currentFolder || undefined,
          }),
        });
        const data = await res.json();
        if (data.code === 200) {
          message.success({
            content: `Snapshot saved: ${data.msg || data.image_id || ""}`,
            key: "saving_worker",
            duration: 3,
          });
        } else {
          message.error({
            content: `Snapshot failed: ${data.msg}`,
            key: "saving_worker",
            duration: 4,
          });
        }
      } catch {
        message.error({
          content: "Network error saving snapshot.",
          key: "saving_worker",
          duration: 4,
        });
      }
    },
    [currentFolder],
  );

  // ─── Load notebook cells for completed tasks and synthesize events ───────
  const loadCompletedNodeData = React.useCallback(
    async (nodeId: string) => {
      if (!currentFolder || !nodeId || currentPlan?.authority === 'mapcore') return;
      try {
        const url = `${API_BASE_URL}/api/worker/notebook_cells?folder=${encodeURIComponent(currentFolder)}&task_id=${encodeURIComponent(nodeId)}`;
        const res = await fetch(url);
        if (!res.ok) return;
        const data = await res.json();
        const cells: ReactCell[] = data.cells || [];
        setNodeTaskCells((p) => ({ ...p, [nodeId]: cells }));
        setNodeTaskLogs((prev) => {
          if ((prev[nodeId] || []).length > 0) return prev; // keep live logs
          const synthesized: ExecutionLog[] = [];
          cells.forEach((cell) => {
            const ts = "";
            // Detect container-script cells: no thought + title looks like a filename (has extension).
            // These cells contain the entire script as code — showing that in Events is noisy.
            // Only synthesize output/status for them; the full code lives in the Notebook tab.
            // react_thought and react_code belong to the Notebook tab only.
            // Do NOT push them into nodeTaskLogs (Events source) — ConsoleTerminal
            // doesn't recognise these types and renders the raw code text as a plain log.
            if (cell.stdout)
              synthesized.push({
                type: "stdout",
                content: cell.stdout,
                timestamp: ts,
              });
            if (cell.stderr)
              synthesized.push({
                type: "stderr",
                content: cell.stderr,
                timestamp: ts,
              });
            if (cell.error) {
              const errText = [cell.error, cell.traceback]
                .filter(Boolean)
                .join("\n");
              synthesized.push({
                type: "error",
                content: errText,
                timestamp: ts,
              });
            }
            synthesized.push({
              type: "done",
              content: `[${cell.status.toUpperCase()}] Step ${cell.turnNumber}: ${cell.title}`,
              timestamp: ts,
            });
          });
          if (synthesized.length === 0) return prev;
          return { ...prev, [nodeId]: synthesized };
        });
      } catch (_) {}
    },
    [currentFolder, currentPlan?.authority],
  );

  const taskWorkerRef = React.useCallback(
    (node: StrategyNode) => taskWorkerIdentity(node, getNodeAssignedWorkerProfile(node))
      || toWorkerScopeRef({ worker_type: node.worker_type }),
    [getNodeAssignedWorkerProfile, toWorkerScopeRef],
  );

  // ─── Task card click: switch bottom console to the task content ───────────
  const handleNodeClick = React.useCallback(
    async (node: StrategyNode) => {
      if (!currentFolder) return;
      const workerRef = taskWorkerRef(node);
      const scopeKey =
        workerRef?.scopeKey ||
        buildWorkerScopeKey({ workerType: node.worker_type });
      setSelectedWorker(scopeKey);
      setSelectedNodeId(node.id);
      setBottomCollapsed(false);
      setBottomTab("console");
      if (String(node.type || '').toLowerCase() === 'execution_action') {
        setToolCallsSelectionRequest(request => request + 1);
      }

      // A card click is an explicit request for this Run's persisted receipts.
      // Do not depend on worker changes, live socket events, or Session.status.
      if (String(node.type || '').toLowerCase() === 'execution_action' && workerRef) {
        void fetchWorkerExecutionSessionDetails(workerRef, node.action_id || node.id).catch(() => {});
      }

      // Always reload this node's specific notebook cells unless it's currently running
      // (live cell updates come through socket events in that case).
      const nodeHybridState = String(
        hybridNodeStates[node.id] || "",
      ).toUpperCase();
      const nodeIsRunning = ["RUNNING", "QUEUED"].includes(nodeHybridState);
      if (!nodeIsRunning) {
        loadCompletedNodeData(node.id);
      }
    },
    [
      currentFolder,
      hybridNodeStates,
      taskWorkerRef,
      buildWorkerScopeKey,
      fetchWorkerExecutionSessionDetails,
      loadCompletedNodeData,
    ],
  );

  // When the selected node transitions from running → terminal (success/error/cancelled),
  // automatically load its notebook cells + synthesize events.
  // This handles the case where the user clicked the card while it was still running
  // (so handleNodeClick skipped the load), and the task finishes shortly after.
  const prevSelectedNodeStatusRef = React.useRef<string>("");
  React.useEffect(() => {
    if (!selectedNodeId || !currentFolder) return;
    const status = String(
      mergedNodeStatuses[selectedNodeId] || "idle",
    ).toLowerCase();
    const wasRunning = ["running", "queued"].includes(
      prevSelectedNodeStatusRef.current,
    );
    const isNowTerminal = [
      "success",
      "error",
      "cancelled",
      "done",
      "failed",
    ].includes(status);
    prevSelectedNodeStatusRef.current = status;
    if (!wasRunning || !isNowTerminal) return;

    // Node just finished — load notebook cells and synthesize events
    loadCompletedNodeData(selectedNodeId);
  }, [
    mergedNodeStatuses,
    selectedNodeId,
    currentFolder,
    loadCompletedNodeData,
  ]);

  const fallbackWorkerType =
    Object.keys(workerLogs).find(
      (workerType) => (workerLogs[workerType] || []).length > 0,
    ) || null;
  const selectedExecutionActionNode = React.useMemo(
    () => (currentPlan?.nodes || []).find(
      (node) => String(node.id || '').trim() === String(selectedNodeId || '').trim()
        && !node.deleted
        && String(node.type || '').trim().toLowerCase() === 'execution_action',
    ) as any,
    [currentPlan?.nodes, selectedNodeId],
  );
  const consoleWorkerType = selectedWorker || fallbackWorkerType;
  const consoleWorkerRef = React.useMemo(
    () => selectedExecutionActionNode
      ? taskWorkerRef(selectedExecutionActionNode)
      : toWorkerScopeRef(consoleWorkerType),
    [selectedExecutionActionNode, taskWorkerRef, consoleWorkerType, toWorkerScopeRef],
  );
  const consoleWorkerScopeKey =
    consoleWorkerRef?.scopeKey || consoleWorkerType || "";
  // When a node is selected, use per-node (task_id-keyed) storage for full isolation.
  // nodeTaskLogs/nodeTaskCells are populated by live socket events and notebook file reload.
  // Fall back to per-worker storage when no node is selected (legacy / worker-level view).
  const selectedNodeLogs = selectedNodeId ? nodeTaskLogs[selectedNodeId] || [] : [];
  const selectedNodeCells = selectedNodeId ? nodeTaskCells[selectedNodeId] || [] : [];
  const workerScopeLogs = consoleWorkerScopeKey ? workerLogs[consoleWorkerScopeKey] || [] : [];
  const workerScopeCells = consoleWorkerScopeKey ? workerCells[consoleWorkerScopeKey] || [] : [];
  const consoleLogs = selectedNodeId
    ? (selectedNodeLogs.length > 0 ? selectedNodeLogs : workerScopeLogs)
    : workerScopeLogs;
  const consoleCells = selectedNodeId
    ? (selectedNodeCells.length > 0 ? selectedNodeCells : workerScopeCells)
    : workerScopeCells;
  const consoleTitle = consoleWorkerRef?.workerName || (consoleWorkerScopeKey
    ? getWorkerDisplayNameByScopeKey(consoleWorkerScopeKey, consoleWorkerRef?.workerType)
    : "");
  const projectedNodeAction = React.useMemo(
    () => normalizeExecutionSessionAction(selectedExecutionActionNode),
    [selectedExecutionActionNode],
  );
  const projectedNodeExecutionSession = projectedNodeAction
    && String(selectedExecutionActionNode?.execution_session_id || '').trim()
    ? {
        session_id: String(selectedExecutionActionNode.execution_session_id).trim(),
        worker_id: Number(selectedExecutionActionNode.selected_worker_id || 0),
        worker_type: String(selectedExecutionActionNode.worker_type || '').trim(),
        language: projectedNodeAction.execution_mode === 'tool_loop' ? 'tool' : '',
        status: String(selectedExecutionActionNode.status || '').trim(),
        current_action: projectedNodeAction,
        steps_total: 0,
        checkpoints_total: 0,
        planned_steps_total: 0,
        planned_steps: [],
      }
    : null;
  const storedConsoleExecutionSession = consoleWorkerScopeKey
    ? workerExecutionSessions[consoleWorkerScopeKey] || null
    : null;
  const selectedActionId = String(projectedNodeAction?.action_id || '').trim();
  const storedSelectedAction = selectedActionId
    ? (storedConsoleExecutionSession?.actions || []).find((action) => action.action_id === selectedActionId)
      || (storedConsoleExecutionSession?.current_action?.action_id === selectedActionId
        ? storedConsoleExecutionSession.current_action
        : null)
    : storedConsoleExecutionSession?.current_action || null;
  const storedExecutionSessionForNode = storedConsoleExecutionSession && storedSelectedAction
    && (!projectedNodeExecutionSession || storedConsoleExecutionSession.session_id === projectedNodeExecutionSession.session_id)
    ? {
        ...storedConsoleExecutionSession,
        selected_action_id: storedSelectedAction.action_id,
        current_action: storedSelectedAction,
      }
    : (selectedActionId ? null : storedConsoleExecutionSession);
  const rawConsoleExecutionSessionDetails = consoleWorkerScopeKey
    ? workerExecutionSessionDetails[consoleWorkerScopeKey] || null
    : null;
  const detailsSelectedAction = selectedActionId
    ? (rawConsoleExecutionSessionDetails?.actions || []).find((action) => action.action_id === selectedActionId)
      || (rawConsoleExecutionSessionDetails?.current_action?.action_id === selectedActionId
        ? rawConsoleExecutionSessionDetails.current_action
        : null)
    : rawConsoleExecutionSessionDetails?.current_action || null;
  const selectedExecutionSessionDetails = rawConsoleExecutionSessionDetails && detailsSelectedAction
    && (!projectedNodeExecutionSession || rawConsoleExecutionSessionDetails.session_id === projectedNodeExecutionSession.session_id)
    ? {
        ...rawConsoleExecutionSessionDetails,
        selected_action_id: detailsSelectedAction.action_id,
        current_action: detailsSelectedAction,
      }
    : (selectedActionId ? null : rawConsoleExecutionSessionDetails);
  // A zero-call timeout must still advance lifecycle. Evidence payload size is
  // reconciled separately, and a prior execution's calls never enter a new run.
  const reconciledConsoleAction = reconcileExecutionActionSnapshots(
    reconcileExecutionActionSnapshots(
      storedExecutionSessionForNode?.current_action,
      projectedNodeAction,
    ),
    selectedExecutionSessionDetails?.current_action,
  );
  const consoleSessionBase = storedExecutionSessionForNode || projectedNodeExecutionSession || selectedExecutionSessionDetails;
  const consoleExecutionSession = consoleSessionBase
    ? { ...consoleSessionBase, current_action: reconciledConsoleAction }
    : null;
  const consoleExecutionSessionDetails = selectedExecutionSessionDetails
    ? { ...selectedExecutionSessionDetails, current_action: reconciledConsoleAction }
    : null;
  // Terminal is "visible" when bottom panel is open and console tab is active
  const terminalVisible = !bottomCollapsed && bottomTab === "console";
  const workerChatWorkerKey = workerChatWorker?.scopeKey || "";
  const rawWorkerChatSession = workerChatWorkerKey
    ? workerChatSessions[workerChatWorkerKey] || null
    : null;
  const workerChatSession: WorkerChatSessionState | null = workerChatWorker
    ? {
        ...(rawWorkerChatSession || makeEmptyWorkerChatSession()),
        assignedTasks:
          rawWorkerChatSession?.assignedTasks &&
          rawWorkerChatSession.assignedTasks.length > 0
            ? rawWorkerChatSession.assignedTasks
            : getAssignedTasksForWorker(workerChatWorker),
        scriptSnippet:
          rawWorkerChatSession?.scriptSnippet ||
          getLatestScriptSnippetForWorker(workerChatWorker),
      }
    : null;
  const workerChatWorkerId = workerChatWorker
    ? Number(resolveWorkerDbId(workerChatWorker) || 0)
    : 0;

  const actionableWorkerRecommendations: WorkerRecommendationEntry[] =
    showRecommendBanner
      ? workerRecommendations.filter((entry) => {
          const currentWorkerId = Number(entry?.current_worker_id || 0);
          const recommendedWorkerId = Number(entry?.recommended_worker_id || 0);
          const canCreate = !!entry?.can_create_from_template;
          return (
            (!Number.isFinite(currentWorkerId) || currentWorkerId <= 0) &&
            ((Number.isFinite(recommendedWorkerId) &&
              recommendedWorkerId > 0) ||
              canCreate)
          );
        })
      : [];

  const renderWorkerRecommendAcceptBanner = () => {
    if (!showRecommendBanner || actionableWorkerRecommendations.length === 0)
      return null;
    return (
      <div
        style={{
          margin: "10px 12px 0",
          border: "1px solid #bfdbfe",
          background: "#eff6ff",
          borderRadius: 10,
          padding: "10px 12px",
          display: "flex",
          flexDirection: "column",
          gap: 8,
          boxShadow: "0 8px 20px rgba(37, 99, 235, 0.08)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            gap: 12,
            alignItems: "center",
          }}
        >
          <div style={{ fontWeight: 700, color: "#1e3a8a", fontSize: 13 }}>
            Project Flow worker recommendations
          </div>
          <Button
            size="small"
            type="text"
            onClick={() => setShowRecommendBanner(false)}
          >
            Hide
          </Button>
        </div>
        {actionableWorkerRecommendations.map((entry) => {
          const rosterEntryId = String(entry?.roster_entry_id || "").trim();
          const workerType = String(entry?.worker_type || "").trim();
          const recommendedWorkerId = Number(entry?.recommended_worker_id || 0);
          const candidate = Array.isArray(entry?.candidates)
            ? entry.candidates.find(
                (item) => Number(item?.id || 0) === recommendedWorkerId,
              )
            : null;
          const canCreate =
            (!Number.isFinite(recommendedWorkerId) ||
              recommendedWorkerId <= 0) &&
            !!entry?.can_create_from_template;
          const templateWorkerName = String(
            entry?.plan_worker?.worker_name || `Worker_${workerType || "new"}`,
          ).trim();
          const workerName = String(
            recommendedWorkerId > 0
              ? entry?.recommended_worker_name ||
                  candidate?.worker_name ||
                  `Worker ${recommendedWorkerId}`
              : templateWorkerName,
          ).trim();
          const reason = String(
            entry?.recommended_reason ||
              (canCreate
                ? "No saved Specialist matches this role yet. Accept will create one from the plan template and bind it to the task."
                : ""),
          ).trim();
          const rowKey =
            rosterEntryId || `${workerType}:${recommendedWorkerId || "create"}`;
          return (
            <div
              key={rowKey}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                background: "#ffffff",
                border: "1px solid #dbeafe",
                borderRadius: 8,
                padding: "8px 10px",
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    flexWrap: "wrap",
                  }}
                >
                  <Tag
                    color={canCreate ? "gold" : "blue"}
                    style={{ marginInlineEnd: 0 }}
                  >
                    {workerType || "Specialist"}
                  </Tag>
                  <span style={{ fontSize: 13, color: "#334155" }}>
                    {canCreate ? (
                      <>
                        Project Flow proposes creating{" "}
                        <strong>{workerName}</strong>
                      </>
                    ) : (
                      <>
                        Project Flow recommends{" "}
                        <strong>#{recommendedWorkerId}</strong> {workerName}
                      </>
                    )}
                  </span>
                </div>
                {reason ? (
                  <div
                    style={{
                      fontSize: 12,
                      color: "#64748b",
                      marginTop: 4,
                      lineHeight: 1.45,
                    }}
                  >
                    {reason}
                  </div>
                ) : null}
              </div>
              <Button
                size="small"
                type="primary"
                loading={workerBindingApplyLoading}
                disabled={
                  workerBindingApplyLoading ||
                  !workerType ||
                  (!recommendedWorkerId && !canCreate)
                }
                onClick={() =>
                  handleAcceptRecommendation(
                    rosterEntryId,
                    recommendedWorkerId,
                    workerType,
                    canCreate
                      ? {
                          createIfMissing: true,
                          workerName: templateWorkerName,
                          personaPrompt: String(
                            entry?.plan_worker?.persona_prompt || "",
                          ).trim(),
                        }
                      : undefined,
                  )
                }
              >
                {canCreate ? "Create & bind" : "Accept"}
              </Button>
              <Button
                size="small"
                disabled={workerBindingApplyLoading}
                onClick={() =>
                  handleSkipRecommendation(rosterEntryId, workerType)
                }
              >
                Skip
              </Button>
              <Button
                size="small"
                disabled={workerBindingApplyLoading}
                onClick={() => {
                  setShowRecommendBanner(false);
                  void handleOpenWorkerCenterPicker();
                }}
              >
                Add from Specialist Hub
              </Button>
            </div>
          );
        })}
      </div>
    );
  };

  useExecutionSessionPolling({
    currentFolder,
    terminalCollapsed: !terminalVisible,
    consoleWorkerRef,
    selectedAction: reconciledConsoleAction,
    workerExecutionSessionsRef,
    workerExecutionSessionDetailsRef,
    fetchWorkerExecutionSessionDetails,
  });

  // ── Helper: run-state badge class ──────────────────────────────────────────
  const runStateBadgeClass = (() => {
    const s = String(currentRunState || "").toUpperCase();
    if (["RUNNING", "QUEUED", "DISPATCHING"].includes(s)) return "running";
    if (["SUCCEEDED", "DONE"].includes(s)) return "success";
    if (["FAILED", "ERROR"].includes(s)) return "error";
    if (["PAUSED"].includes(s)) return "paused";
    return "";
  })();

  return (
    <TaskUpdatesProvider projectPath={currentFolder || ''} apiBaseUrl={API_BASE_URL}>
    <div className="biolab-root">
      {isInitializing && (
        <div className="biolab-init-overlay" role="status" aria-live="polite">
          <div className="biolab-init-card">
            <div className="biolab-init-icon">
              <LoadingOutlined spin />
            </div>
            <div className="biolab-init-title">Opening Research Workspace...</div>
            <div className="biolab-init-subtitle">
              {initStatus || "Preparing chat and project context..."}
            </div>
          </div>
        </div>
      )}
      {/* ── Toolbar ── */}
      <div className="biolab-toolbar" style={isInitializing ? { position: 'relative', zIndex: 1001 } : undefined}>
        {onOverview && <Button data-bio-help="workspace.back" type="text" size="small"
          icon={<LeftOutlined />} onClick={onOverview}>Projects</Button>}
        <strong className="toolbar-current-project" title={projectName}>{projectName}</strong>
        <div className="toolbar-spacer" />
        {currentFolder && !isInitializing && <WorkspaceSearch key={currentFolder} project={currentFolder}
          base={API_BASE_URL} plan={currentPlan} onChat={worker => { void handleOpenWorkerChat(worker); }}
          onPreview={path => { void handleOpenArtifactPreview({id: 0, run_id: 0, node_id: '',
            path: currentFolder.replace(/\/+$/, '') + '/' + path}); }} />}
        {currentFolder && !isInitializing && <WorkspaceGuide key={'guide:' + currentFolder} project={currentFolder}
          plan={currentPlan} showTeam={() => { setBottomTab('workers'); setBottomCollapsed(false); }} />}
        <div className="toolbar-run-group" hidden={isInitializing} style={isInitializing ? { display: 'none' } : undefined}>
          {executionMode === 'auto' && <Tag color="gold">Auto Run</Tag>}
          {currentRunState && (
            <div className={`toolbar-status-badge ${runStateBadgeClass}`}>
              {currentRunState}
            </div>
          )}

          {/* Pause / Resume */}
          {currentRunState &&
            ["RUNNING", "WAITING_APPROVAL", "DISPATCHING"].includes(
              currentRunState.toUpperCase(),
            ) && (
              <Button
                size="small"
                loading={runControlLoading}
                onClick={() => handleRunControlAction("pause")}
              >
                Pause
              </Button>
            )}
          {currentRunState && currentRunState.toUpperCase() === "PAUSED" && (
            <Button
              size="small"
              type="primary"
              loading={runControlLoading}
              onClick={() => handleRunControlAction("resume")}
            >
              Resume
            </Button>
          )}
          {currentRunState &&
            ["RUNNING", "WAITING_APPROVAL", "PAUSED", "READY"].includes(
              currentRunState.toUpperCase(),
            ) && (
              <Button
                size="small"
                danger
                loading={runControlLoading}
                onClick={() => handleRunControlAction("cancel")}
              >
                Cancel
              </Button>
            )}

          <Popover trigger="click" placement="bottomRight" onOpenChange={onSettingsOpen} content={
            <div className="workspace-project-settings">
              <strong>Project settings</strong>
              <label>Execution mode
                <Select size="small" aria-label="Execution mode" value={executionMode}
                  onChange={setExecutionMode} disabled={!currentFolder}
                  options={[{ value: "manual", label: "Manual" }, { value: "auto", label: "Auto Run" }]} />
              </label>
              {resources && <div>Available resources {resources}</div>}
              <Popconfirm
                title="Reset project state?"
                description="This deletes Research Workspace chat memory, vector memory, goals, plan/team state, run history, Runtime records, and the protected compatibility control directory. Project data files are kept."
                onConfirm={handleClearMemory}
                okText="Reset project" okButtonProps={{ danger: true }}
                cancelText="Cancel"
                disabled={!currentFolder}
              >
                <Button type="text" danger size="small" icon={<DeleteOutlined />} disabled={!currentFolder}>
                  Reset project state
                </Button>
              </Popconfirm>
            </div>
          }>
            <Button type="text" icon={<MoreOutlined />} aria-label="Project settings" />
          </Popover>
        </div>
      </div>

      {false ? renderWorkerRecommendAcceptBanner() : null}

      {/* ── Plan Canvas ── */}
      <div className="biolab-canvas">
        <PlanGraph
          plan={currentPlan}
          emptyCanvas={!isInitializing && currentFolder ? <CanvasStarter key={currentFolder}
            team={chatWorkers}
            draft={(worker, text) => { void handleOpenWorkerChat(worker, text); }}
            showTeam={() => { setBottomTab("workers"); setBottomCollapsed(false); }}
            chooseSpecialist={handleOpenWorkerCenterPicker}
          /> : null}
          projectPath={currentFolder}
          apiBaseUrl={API_BASE_URL}
          onOpenInput={path => { void handleOpenArtifactPreview({id: 0, run_id: 0, node_id: '',
            path: currentFolder.replace(/\/+$/, '') + '/' + path}); }}
          nodeStatuses={mergedNodeStatuses}
          onRunNode={handleRunTask}
          onApproveNode={handleApproveNode}
          getNodeWorkerName={getNodeWorkerDisplayName}
          getNodeWorkerOptions={getNodeWorkerOptions}
          getNodeWorkerRecommendation={getNodeWorkerRecommendation}
          onBindNodeWorker={handleBindNodeWorker}
          onAcceptNodeRecommendation={handleAcceptNodeRecommendation}
          onSkipNodeRecommendation={handleSkipNodeRecommendation}
          onAddWorkerFromCenter={handleOpenWorkerCenterPicker}
          nodeBindingLoadingMap={nodeBindingLoadingMap}
          workerRecommendationLoading={workerRecommendationLoading}
          onClearPlan={handleClearPlan}
          onNodeClick={handleNodeClick}
          activeNodeId={selectedNodeId}
          onNodePause={handleNodePause}
          onNodeCancel={handleNodeCancel}
          onNodeDelete={handleDeleteNode}
          onPauseRun={() => handleRunControlAction("pause")}
          onResumeRun={() => handleRunControlAction("resume")}
          onCancelRun={() => handleRunControlAction("cancel")}
          runControlLoading={runControlLoading}
          executionMode={executionMode}
          onExecutionModeChange={setExecutionMode}
          runState={currentRunState}
          collapsed={false}
          onToggleCollapse={() => {}}
          renderPlanDetails={(node) =>
            renderPlanDetails(
              node,
              currentFolder,
              API_BASE_URL,
              handleOpenArtifactPreview,
              handleConfirmExecutionAction,
              handleCancelExecutionAction,
              handleStopExecutionAction,
              () => { void handleNodeClick(node); },
            )
          }
          canvasMode
        />
      </div>

      <ProjectFilesFloatPanel
        mapCore={(currentPlan?.authority || authority) === 'mapcore'}
        apiBaseUrl={API_BASE_URL}
        projectPath={currentFolder}
        onOpenArtifactPreview={handleOpenArtifactPreview}
      />

      {currentFolder && !isInitializing && (chatWorkers.length > 0 || Boolean(currentPlan?.nodes?.length)) && <WorkspaceChatBar
        key={currentFolder}
        project={currentFolder}
        workers={chatWorkers}
        selected={chatSelection?.folder === currentFolder ? chatSelection.key : ''}
        onSelect={key => setChatSelection({ folder: currentFolder, key })}
        onOpen={worker => { void handleOpenWorkerChat(worker); }}
        onAdd={handleOpenWorkerCenterPicker}
        onFocusWorker={worker => { void loadWorkerChatSession(worker); }}
        sessions={workerChatSessions}
        drafts={chatDrafts}
        drawerOpen={workerChatVisible}
        hasAttachments={hasDraftAttachments}
        onSend={(worker, text) => {
          if (sendWorkspaceMessage(worker, text)) chatDrafts.delete(chatDraftKey(currentFolder, worker.scopeKey));
        }}
      />}

      {/* ── Bottom Panel ── */}
      <div
        className={`biolab-bottom-panel${bottomCollapsed ? " collapsed" : ""}`}
        style={bottomCollapsed ? undefined : { height: bottomPanelHeight }}
      >
        {/* Drag handle */}
        {!bottomCollapsed && (
          <div
            data-bio-help="canvas.resize"
            className={`bottom-panel-resize-handle${bottomDragging ? " dragging" : ""}`}
            onMouseDown={(e) => {
              e.preventDefault();
              bottomDragRef.current = {
                startY: e.clientY,
                startH: bottomPanelHeight,
              };
              setBottomDragging(true);
            }}
          />
        )}
        <div className="bottom-panel-header">
          <div className="bottom-tabs">
            {(
              [
                {
                  key: "workers",
                  label: "Team",
                  badge: (() => {
                    const roster = currentPlan?.team_roster;
                    if (!Array.isArray(roster) || roster.length === 0) return 0;
                    const seenIds = new Set<number>();
                    let count = 0;
                    for (const item of roster) {
                      const wid = Number(item?.worker_id || 0);
                      if (wid > 0 && !seenIds.has(wid)) {
                        seenIds.add(wid);
                        count++;
                      }
                    }
                    return count;
                  })(),
                },
                { key: "console", label: "Tool Calls", badge: undefined },
              ] as const
            ).map(({ key, label, badge }) => (
              <button
                key={key}
                data-bio-help={key === 'workers' ? 'canvas.team' : 'canvas.tools'}
                className={`bottom-tab-btn${bottomTab === key && !bottomCollapsed ? " active" : ""}`}
                onClick={() => {
                  if (bottomCollapsed) {
                    setBottomCollapsed(false);
                    setBottomTab(key);
                  } else if (bottomTab === key) {
                    setBottomCollapsed(true);
                  } else {
                    setBottomTab(key);
                  }
                }}
              >
                {label}
                {badge != null && badge > 0 && (
                  <span className="tab-badge">{badge}</span>
                )}
              </button>
            ))}
          </div>
          <button
            data-bio-help="canvas.toggle"
            className="bottom-toggle-btn"
            onClick={() => setBottomCollapsed((p) => !p)}
            aria-label={bottomCollapsed ? "Expand" : "Collapse"}
          >
            {bottomCollapsed ? (
              <UpOutlined style={{ fontSize: 11 }} />
            ) : (
              <DownOutlined style={{ fontSize: 11 }} />
            )}
          </button>
        </div>

        {!bottomCollapsed && (
          <div className="bottom-panel-content">
            {bottomTab === "workers" && (
              <WorkerRoster
                plan={currentPlan}
                nodeStatuses={nodeStatuses}
                getWorkerName={getWorkerDisplayName}
                onSaveWorker={handleSaveWorker}
                onOpenWorkerBinding={handleOpenWorkerBindingModal}
                onOpenConversationBindings={() => setGatewayBindingsOpen(true)}
                onAddFromCenter={handleOpenWorkerCenterPicker}
                savedWorkerTypes={savedWorkerTypes}
                activeWorker={selectedWorker}
                onWorkerSelect={handleSelectWorker}
                onWorkerOpenChat={handleOpenWorkerChat}
                onOpenProjectMap={handleOpenWorkerProjectMap}
                onSyncWorker={handleSyncWorkerFromProfile}
                syncingWorkerKey={workerTeamSyncingKey}
                workerProfileSyncStatusMap={workerProfileSyncStatusMap}
                onRemoveWorker={handleRemoveWorkerFromProject}
                removingWorkerKey={workerTeamRemovingKey}
                workerMemoryMap={workerMemoryMap}
                workerExecutionSessions={workerExecutionSessions}
                workerExecutionSessionDetails={workerExecutionSessionDetails}
                onOpenWorkerMemory={handleOpenWorkerMemory}
                onRefreshWorkerMemory={handleRefreshWorkerMemory}
                onTrainWorker={handleTrainWorker}
                collapsed={false}
                onToggleCollapse={() => {}}
                renderWorkerDetails={renderWorkerDetails}
                renderBindingTag={renderBindingSourceTag}
              />
            )}
            {bottomTab === "console" && (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  flex: 1,
                  minHeight: 0,
                }}
              >
                <ConsoleTerminal
                  apiBaseUrl={API_BASE_URL}
                  projectPath={currentFolder}
                  logs={consoleLogs}
                  cells={consoleCells}
                  title={consoleTitle}
                  executionSession={consoleExecutionSession}
                  executionSessionDetails={consoleExecutionSessionDetails}
                  toolCallsSelectionRequest={toolCallsSelectionRequest}
                  sessionAction={
                    consoleWorkerScopeKey
                      ? workerSessionActionLoading[consoleWorkerScopeKey]
                      : ""
                  }
                  onRefreshSession={
                    consoleWorkerRef
                      ? () => {
                          refreshWorkerExecutionSession(consoleWorkerRef, { actionId: selectedActionId });
                        }
                      : undefined
                  }
                  onPauseAction={
                    consoleWorkerRef && consoleExecutionSessionDetails?.current_action
                      ? () => handlePauseExecutionAction(
                          consoleExecutionSessionDetails.current_action as any,
                          String(consoleExecutionSessionDetails.session_id || consoleExecutionSession?.session_id || ''),
                        )
                      : undefined
                  }
                  onResumeAction={
                    consoleWorkerRef && consoleExecutionSessionDetails?.current_action
                      ? () => handleResumeExecutionAction(
                          consoleExecutionSessionDetails.current_action as any,
                          String(consoleExecutionSessionDetails.session_id || consoleExecutionSession?.session_id || ''),
                        )
                      : undefined
                  }
                  onStopAction={
                    consoleWorkerRef && consoleExecutionSessionDetails?.current_action
                      ? () => handleStopExecutionAction(
                          consoleExecutionSessionDetails.current_action as any,
                          String(consoleExecutionSessionDetails.session_id || consoleExecutionSession?.session_id || ''),
                        )
                      : undefined
                  }
                  collapsed={false}
                  onToggleCollapse={() => {}}
                />
              </div>
            )}
          </div>
        )}
      </div>

      {/* WorkerCenter Picker Drawer */}
      <Drawer
        title={projectMapTarget ? `${projectMapTarget.workerName} · Project Map` : "Project Map"}
        open={Boolean(projectMapTarget)}
        width={720}
        destroyOnClose
        onClose={() => setProjectMapTarget(null)}
      >
        {projectMapTarget && currentFolder ? (
          <ProjectMapPanel
            projectPath={currentFolder}
            specialistInstanceId={projectMapTarget.specialistInstanceId}
            specialistName={projectMapTarget.workerName}
            apiBaseUrl={API_BASE_URL}
          />
        ) : null}
      </Drawer>

      <Drawer
        title="Add Specialist from Specialist Hub"
        placement="right"
        width={480}
        open={workerCenterPickerOpen}
        onClose={() => setWorkerCenterPickerOpen(false)}
      >
        <Input.Search
          placeholder="Search Specialist name or type..."
          allowClear
          value={workerCenterPickerQuery}
          onChange={(e) => setWorkerCenterPickerQuery(e.target.value)}
          style={{ marginBottom: 12 }}
        />
        {workerCenterPickerLoading ? (
          <div
            style={{ display: "flex", justifyContent: "center", padding: 40 }}
          >
            <Spin />
          </div>
        ) : workerCenterPickerItems.length === 0 ? (
          <Empty description="No saved Specialists found" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {workerCenterPickerItems
              .filter((w: any) => {
                const q = workerCenterPickerQuery.trim().toLowerCase();
                if (!q) return true;
                return (
                  String(w.worker_name || "")
                    .toLowerCase()
                    .includes(q) ||
                  String(w.worker_type || "")
                    .toLowerCase()
                    .includes(q)
                );
              })
              .map((w: any) => {
                const workerId = Number(w?.id || 0);
                return (
                  <div
                    key={workerId || String(w.worker_name || w.worker_type)}
                    style={{
                      border: "1px solid #e2e8f0",
                      borderRadius: 8,
                      padding: "8px 12px",
                      display: "flex",
                      alignItems: "center",
                      gap: 10,
                      background: "#fff",
                    }}
                  >
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div
                        style={{
                          fontWeight: 600,
                          fontSize: 13,
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {w.worker_name || `Worker ${workerId || ""}`}
                      </div>
                      <div
                        style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}
                      >
                        #{workerId || "-"} | {w.worker_type || "unknown"}
                        {w.has_snapshot ? (
                          <Tag
                            color="green"
                            style={{ marginLeft: 6, fontSize: 10 }}
                          >
                            Snapshot
                          </Tag>
                        ) : null}
                        {Number(w.packages_count || 0) > 0 ? (
                          <Tag style={{ marginLeft: 4, fontSize: 10 }}>
                            {w.packages_count} pkgs
                          </Tag>
                        ) : null}
                      </div>
                      {w.persona_prompt ? (
                        <div
                          style={{
                            fontSize: 11,
                            color: "#94a3b8",
                            marginTop: 4,
                            lineHeight: 1.4,
                            display: "-webkit-box",
                            WebkitLineClamp: 2,
                            WebkitBoxOrient: "vertical",
                            overflow: "hidden",
                          }}
                        >
                          {w.persona_prompt}
                        </div>
                      ) : null}
                    </div>
                    <Button
                      size="small"
                      type="primary"
                      data-bio-help="canvas.addHere"
                      loading={workerCenterAddingId === workerId}
                      disabled={
                        (workerCenterAddingId !== null &&
                          workerCenterAddingId !== workerId) ||
                        !workerId ||
                        !w.worker_type
                      }
                      onClick={() => handleAddWorkerFromCenter(w)}
                    >
                      Add
                    </Button>
                  </div>
                );
              })}
          </div>
        )}
      </Drawer>

      {/* ── Worker Memory Drawer ── */}
      <WorkerMemoryDrawer
        visible={!!memoryDrawerWorkerKey}
        workerType={
          memoryDrawerWorkerRef ? getWorkerType(memoryDrawerWorkerRef) : null
        }
        workerDisplayName={
          memoryDrawerWorkerRef
            ? getWorkerDisplayNameByScopeKey(
                memoryDrawerWorkerKey,
                getWorkerType(memoryDrawerWorkerRef),
              )
            : ""
        }
        bindingTag={
          memoryDrawerWorkerRef
            ? renderBindingSourceTag(
                getWorkerBindingSource(memoryDrawerWorkerRef),
              )
            : null
        }
        memorySnapshot={
          memoryDrawerWorkerKey
            ? workerMemoryMap[memoryDrawerWorkerKey] || null
            : null
        }
        onClose={handleCloseWorkerMemory}
        onRefresh={() => {
          if (memoryDrawerWorkerRef) {
            handleRefreshWorkerMemory(memoryDrawerWorkerRef);
          }
        }}
        onImportClawHubSkill={(payload) => (
          memoryDrawerWorkerRef
            ? handleImportClawHubSkill(memoryDrawerWorkerRef, payload)
            : Promise.resolve(false)
        )}
        width={getResponsiveOverlayWidth(520, 360)}
      />

      {/* ── Worker Chat Drawer ── */}
      <WorkerChatDrawer
        visible={workerChatVisible}
        workerScopeKey={workerChatWorker?.scopeKey}
        workerType={workerChatWorker ? workerChatWorker.workerType : null}
        workerDisplayName={
          workerChatWorker
            ? workerChatWorker.workerName ||
              getWorkerDisplayNameByScopeKey(
                workerChatWorker.scopeKey,
                workerChatWorker.workerType,
              )
            : ""
        }
        workerId={workerChatWorkerId > 0 ? workerChatWorkerId : null}
        bindingTag={
          workerChatWorker
            ? renderBindingSourceTag(getWorkerBindingSource(workerChatWorker))
            : null
        }
        tokenSummary={renderContextTokenSummary(
          workerChatSession?.contextTokens,
          {
            title: "Specialist Context",
            accent: "#334155",
            historyLabel: "History",
            remainingLabel: "Remaining",
          },
        )}
        session={workerChatSession}
        draftPrefill={workerChatDraft}
        draftScope={workerDraftScope}
        drafts={chatDrafts}
        attachments={workerChatAttachments}
        attachmentUploading={workerChatAttachmentUploading}
        onUploadAttachment={handleUploadWorkerChatAttachment}
        onRemoveAttachment={handleRemoveWorkerChatAttachment}
        onSend={handleSendWorkerChatMessage}
        onStop={handleStopWorkerChatReply}
        onConfirmExecutionAction={handleConfirmExecutionAction}
        onOpenArtifactPreview={handleOpenArtifactPreview}
        onClearChat={handleClearWorkerChat}
        onClose={handleCloseWorkerChat}
        onRefresh={() => {
          if (workerChatWorker) {
            loadWorkerChatSession(workerChatWorker, true);
          }
        }}
        apiBaseUrl={API_BASE_URL}
        currentFolder={currentFolder}
      />

      {/* ── Worker Train Drawer ── */}
      <WorkerTrainDrawer
        visible={workerTrainVisible}
        workerName={workerTrainTarget?.workerName || ""}
        workerId={workerTrainTarget?.workerId || null}
        currentFolder={currentFolder || ""}
        apiBaseUrl={API_BASE_URL}
        trainLogs={nodeTaskLogs["__train__"] || []}
        onClose={() => setWorkerTrainVisible(false)}
        onClearLogs={() =>
          setNodeTaskLogs((prev) => ({ ...prev, __train__: [] }))
        }
        onSnapshotSave={handleTrainSnapshotSave}
      />

      {/* ── Artifact Preview Drawer ── */}
      <ArtifactPreviewDrawer
        visible={artifactPreviewVisible}
        figureActions={{
          project: currentFolder, base: API_BASE_URL,
          onEdit: (project, path) => {
            handleCloseArtifactPreview();
            navigate(TASK_STUDIO.path, { state: { figure: { project, path } } });
          },
          onSource: path => { void handleOpenArtifactPreview({ id: 0, run_id: 0, node_id: "", path }); },
          onAsk: (path, actionId) => {
            const card = currentPlan?.nodes.find(n => n.id === actionId);
            const worker = card ? taskWorkerRef(card) : toWorkerScopeRef(selectedWorker);
            if (!worker) { message.info('Select a project Specialist first.'); return; }
            handleCloseArtifactPreview();
            void handleOpenWorkerChat(worker, "Figure: /workspace/project_data/" + path + "\n");
          },
        }}
        artifact={artifactPreviewItem}
        resolvedPath={artifactPreviewResolvedPath}
        previewData={artifactPreviewData}
        loading={artifactPreviewLoading}
        error={artifactPreviewError}
        onClose={handleCloseArtifactPreview}
        onRefresh={handleRefreshArtifactPreview}
      />

      {/* ── Worker Binding Modal ── */}
      <WorkerBindingModal
        open={workerBindingModalOpen}
        width={getResponsiveOverlayWidth(820, 380)}
        loading={workerRecommendationLoading}
        applyLoading={workerBindingApplyLoading}
        recommendations={workerRecommendations}
        selection={workerBindingSelection}
        dragState={workerBindingDrag}
        getSelectionKey={getWorkerBindingSelectionKey}
        onCancel={() => setWorkerBindingModalOpen(false)}
        onApply={handleApplyWorkerBindings}
        onSelectWorker={updateWorkerBindingSelection}
        onClearSelection={clearWorkerBindingSelection}
        onCreateFromTemplate={markWorkerBindingCreateFromTemplate}
        onDragStart={setWorkerBindingDrag}
        onDragEnd={() => setWorkerBindingDrag(null)}
        onDropToSlot={updateWorkerBindingSelection}
      />

      <GatewayBindingsDrawer
        open={gatewayBindingsOpen}
        projectPath={currentFolder || ""}
        apiBaseUrl={API_BASE_URL}
        width={getResponsiveOverlayWidth(760, 380)}
        onClose={() => setGatewayBindingsOpen(false)}
      />

    </div>
    </TaskUpdatesProvider>
  );
};

export default BioLabPage;
