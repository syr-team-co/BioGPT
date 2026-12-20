import { useEffect } from 'react';
import { io } from 'socket.io-client';
import { message } from 'antd';
import type { ExecutionLog, Message, ReactCell, WorkerScopeRef } from '../BioLabTypes';
import { applyTaskActivityDelta } from '../TaskCardPresentation';

type MutableRef<T> = React.MutableRefObject<T>;

const BIOLAB_READY_CACHE_KEY = 'biolab_ready_cache_v1';
const BIOLAB_READY_CACHE_TTL_MS = 5 * 60 * 1000;
const NOTEBOOK_EVENT_TYPES = new Set(['react_thought', 'react_code', 'react_result', 'react_cell']);
const TOOL_CALL_EVENT_TYPES = new Set(['tool_call_started', 'tool_call_completed', 'tool_call_failed']);
const MAX_WORKER_LOGS = 600;

const getPayloadWorkerLike = (payload: any) => ({
  scopeKey: payload?.worker_scope_key,
  workerType: payload?.worker_type,
  workerId: payload?.worker_id,
  rosterEntryId: payload?.roster_entry_id,
  workerName: payload?.worker_name,
});

const getPayloadExecutionSessionSummary = (payload: any) => (
  payload?.data?.execution_session ||
  payload?.execution_session ||
  payload?.extra?.execution_session ||
  null
);

const getPayloadTaskId = (payload: any): string => (
  String(payload?.task_id || payload?.taskId || payload?.data?.task_id || '').trim()
);

const getPayloadOutputFiles = (payload: any): string[] => {
  const raw = payload?.data?.output_files || payload?.output_files || payload?.extra?.output_files || [];
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => String(item || '').trim()).filter(Boolean);
};

const buildTaskCompletionChatContent = (payload: any): string => {
  const taskId = getPayloadTaskId(payload);
  const taskLabel = String(payload?.task_label || payload?.data?.task_label || taskId || '').trim();
  const msgContent = String(payload?.data?.summary || payload?.summary || payload?.content || 'Task completed.').trim();
  const outputData = String(payload?.data?.output || '').trim();
  const outputFiles = getPayloadOutputFiles(payload);
  const lines = ['**Task Completed**'];
  if (taskLabel) lines.push('', `Task: ${taskLabel}`);
  if (msgContent) lines.push('', msgContent);
  if (outputFiles.length > 0) {
    lines.push('', 'Outputs:');
    outputFiles.slice(0, 8).forEach((file) => lines.push(`- ${file}`));
    if (outputFiles.length > 8) lines.push(`- ...and ${outputFiles.length - 8} more`);
  }
  if (outputData) {
    const clipped = outputData.length > 500 ? `${outputData.slice(0, 500)}\n...` : outputData;
    lines.push('', '```', clipped, '```');
  }
  return lines.join('\n');
};

const hasTaskEventMessage = (messages: Message[], taskId: string, taskEvent: NonNullable<Message['taskEvent']>) => (
  !!taskId && messages.some((msg) => msg.role === 'worker' && msg.taskId === taskId && msg.taskEvent === taskEvent)
);

const getPlanNodeTaskId = (node: any): string => String(node?.id || node?.task_id || '').trim();

const getPlanNodeTerminalEvent = (node: any): NonNullable<Message['taskEvent']> | null => {
  const status = String(node?.status || node?.runtime?.status || '').trim().toLowerCase();
  if (status === 'success' || status === 'completed' || status === 'done') return 'completed';
  if (status === 'error' || status === 'failed' || status === 'cancelled') return 'failed';
  return null;
};

const getPlanNodeOutputFiles = (node: any): string[] => {
  const raw =
    node?.output_files ||
    node?.outputs ||
    node?.runtime?.output_files ||
    node?.runtime?.outputs ||
    [];
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => String(item || '').trim()).filter(Boolean);
};

const buildPlanNodeTerminalChatContent = (node: any, taskEvent: NonNullable<Message['taskEvent']>): string => {
  const taskId = getPlanNodeTaskId(node);
  const label = String(node?.label || node?.title || taskId || '').trim();
  const outputFiles = getPlanNodeOutputFiles(node);
  const summary = String(
    node?.execution_summary ||
    node?.summary ||
    node?.runtime?.execution_summary ||
    node?.runtime?.summary ||
    '',
  ).trim();
  const errorText = String(node?.error_log || node?.error || node?.runtime?.error_log || node?.runtime?.error || '').trim();
  const lines = [taskEvent === 'completed' ? '**Task Completed**' : '**Task Failed**'];
  if (label) lines.push('', `Task: ${label}`);
  if (summary) lines.push('', summary);
  if (taskEvent === 'failed' && errorText) {
    const clipped = errorText.length > 600 ? `${errorText.slice(0, 600)}\n...` : errorText;
    lines.push('', 'Error:', '```', clipped, '```');
  }
  if (outputFiles.length > 0) {
    lines.push('', 'Outputs:');
    outputFiles.slice(0, 8).forEach((file) => lines.push(`- ${file}`));
    if (outputFiles.length > 8) lines.push(`- ...and ${outputFiles.length - 8} more`);
  }
  if (!summary && taskEvent === 'completed') {
    lines.push('', 'Task completed successfully.');
  }
  return lines.join('\n');
};

const appendMissingPlanTerminalMessages = (
  messages: Message[],
  planData: any,
  createMessage: (msg: Partial<Message>) => Message,
  buildWorkerScopeKey: (args: { workerType?: string; workerId?: number; rosterEntryId?: string }) => string,
): Message[] => {
  const nodes = Array.isArray(planData?.nodes) ? planData.nodes : [];
  if (!nodes.length) return messages;
  const nextMessages = [...messages];
  let changed = false;

  nodes.forEach((node: any) => {
    const taskId = getPlanNodeTaskId(node);
    const taskEvent = getPlanNodeTerminalEvent(node);
    if (!taskId || !taskEvent) return;
    if (hasTaskEventMessage(nextMessages, taskId, taskEvent)) return;

    const hasDispatchContext = nextMessages.some((msg) => msg.role === 'worker' && msg.taskId === taskId && msg.taskEvent === 'dispatched');
    const isPersistedCompletion = nextMessages.some((msg) => {
      if (msg.role !== 'worker') return false;
      const content = String(msg.content || '');
      return content.includes('Task completed successfully.') && content.includes(`Task: ${String(node?.label || '').trim()}`);
    });
    if (!hasDispatchContext && isPersistedCompletion) return;
    if (!hasDispatchContext && messages.length > 0) return;

    const workerType = String(node?.worker_type || node?.workerType || '').trim();
    const rosterEntryId = String(node?.selected_roster_entry_id || node?.roster_entry_id || '').trim();
    const workerId = Number(node?.selected_worker_id || node?.worker_id || 0);
    const workerScopeKey = buildWorkerScopeKey({
      workerType,
      workerId: Number.isFinite(workerId) ? workerId : 0,
      rosterEntryId,
    });
    nextMessages.push(createMessage({
      id: `task_${taskEvent}_${taskId}_${Date.now().toString()}`,
      role: 'worker',
      workerType,
      workerName: String(node?.selected_worker_name || node?.worker_name || '').trim() || undefined,
      workerScopeKey,
      content: buildPlanNodeTerminalChatContent(node, taskEvent),
      timestamp: Date.now(),
      logs: [],
      taskId,
      taskEvent,
    }));
    changed = true;
  });

  return changed ? nextMessages : messages;
};

const getRecentReadyCacheTs = (folder: string): number => {
  if (typeof window === 'undefined' || !folder) return 0;
  try {
    const raw = window.sessionStorage.getItem(BIOLAB_READY_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    const ts = Number(parsed?.[folder] || 0);
    return Number.isFinite(ts) ? ts : 0;
  } catch {
    return 0;
  }
};

const markReadyCache = (folder: string) => {
  if (typeof window === 'undefined' || !folder) return;
  try {
    const raw = window.sessionStorage.getItem(BIOLAB_READY_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    parsed[folder] = Date.now();
    window.sessionStorage.setItem(BIOLAB_READY_CACHE_KEY, JSON.stringify(parsed));
  } catch {
    // Ignore storage failures; this cache only improves navigation UX.
  }
};

interface UseProjectBootstrapArgs {
  apiBaseUrl: string;
  socketBaseUrl: string;
  enableSseFallback: boolean;
  currentFolder: string;
  initSourceRef: MutableRef<EventSource | null>;
  initWatchdogRef: MutableRef<number | null>;
  lastInitRequestRef: MutableRef<{ folder: string; ts: number } | null>;
  planSourceRef: MutableRef<EventSource | null>;
  workerLogSourceRef: MutableRef<EventSource | null>;
  workflowEventSourceRef: MutableRef<EventSource | null>;
  workflowEventReconnectTimerRef: MutableRef<number | null>;
  workflowEventStreamAliveRef: MutableRef<boolean>;
  runtimeSyncTimerRef: MutableRef<number | null>;
  planRefreshTimerRef: MutableRef<number | null>;
  currentRunIdRef: MutableRef<number | null>;
  currentRunStateRef: MutableRef<string | null>;
  socketRef: MutableRef<any>;
  setMessages: React.Dispatch<React.SetStateAction<Message[]>>;
  setWorkspaceContextTokens: React.Dispatch<React.SetStateAction<any>>;
  resetWorkerExecutionUiState: () => void;
  setNodeStatuses: React.Dispatch<React.SetStateAction<Record<string, any>>>;
  setCurrentPlan: React.Dispatch<React.SetStateAction<any>>;
  setCurrentRunId: React.Dispatch<React.SetStateAction<number | null>>;
  setCurrentRunState: React.Dispatch<React.SetStateAction<string | null>>;
  setRunArtifacts: React.Dispatch<React.SetStateAction<any[]>>;
  resetArtifactPreviewState: () => void;
  setWorkerMemoryMap: React.Dispatch<React.SetStateAction<Record<string, any>>>;
  handleCloseWorkerMemory: () => void;
  resetWorkerBindingState: () => void;
  resetWorkerIdentityCaches: () => void;
  setIsInitializing: React.Dispatch<React.SetStateAction<boolean>>;
  setInitStatus: React.Dispatch<React.SetStateAction<string>>;
  setWorkerLogs: React.Dispatch<React.SetStateAction<Record<string, ExecutionLog[]>>>;
  setWorkerCells: React.Dispatch<React.SetStateAction<Record<string, ReactCell[]>>>;
  setNodeTaskLogs: React.Dispatch<React.SetStateAction<Record<string, ExecutionLog[]>>>;
  setNodeTaskCells: React.Dispatch<React.SetStateAction<Record<string, ReactCell[]>>>;
  setWorkflowEventStreamAlive: (alive: boolean) => void;
  fetchLatestHybridGraph: (folder: string) => Promise<boolean>;
  syncStatusesFromPlan: (plan: any) => boolean | void;
  shouldUseRuntimeOnlySource: () => boolean;
  scheduleRuntimeSync: (runId: number, opts?: { fetchArtifacts?: boolean; delayMs?: number }) => void;
  schedulePlanRuntimeRefresh: (folder: string, delayMs?: number) => void;
  refreshPlanAndHybrid: (folder: string) => void;
  normalizeExecutionLogType: (value: any) => any;
  normalizeExecutionLog: (value: any) => ExecutionLog;
  buildWorkerScopeKey: (value: any) => string;
  toWorkerScopeRef: (workerLike?: any) => WorkerScopeRef | null;
  ensureSelectedWorker: (workerLike?: any) => void;
  applyWorkerExecutionSession: (workerLike: any, summary: any) => void;
  appendWorkerRuntimeChatMessage: (workerRef: WorkerScopeRef | null, payload: any) => void;
  onSpecialistToolCallCompleted?: (payload: any) => void;
  createMessage: (value: any) => Message;
  getPathBaseName: (rawPath?: string | null) => string;
}

export const useProjectBootstrap = ({
  apiBaseUrl,
  socketBaseUrl,
  enableSseFallback,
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
  onSpecialistToolCallCompleted,
  createMessage,
  getPathBaseName,
}: UseProjectBootstrapArgs) => {
  // Intentionally keyed by folder switch: this effect owns project bootstrap and stream lifecycle.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!currentFolder) return;
    const now = Date.now();
    if (
      lastInitRequestRef.current &&
      lastInitRequestRef.current.folder === currentFolder &&
      now - lastInitRequestRef.current.ts < 3000
    ) {
      return;
    }
    lastInitRequestRef.current = { folder: currentFolder, ts: now };
    const requestTs = now;
    const bootstrap = new AbortController();
    const historyRequest = new AbortController();
    let historyTimer: number | undefined;
    const recentlyReady = now - getRecentReadyCacheTs(currentFolder) < BIOLAB_READY_CACHE_TTL_MS;
    const isActiveRequest = () =>
      !bootstrap.signal.aborted && !!lastInitRequestRef.current &&
      lastInitRequestRef.current.folder === currentFolder &&
      lastInitRequestRef.current.ts === requestTs;

    setMessages([]);
    setWorkspaceContextTokens(null);
    resetWorkerExecutionUiState();
    setNodeStatuses({});
    setCurrentPlan(null);
    setCurrentRunId(null);
    setCurrentRunState(null);
    setRunArtifacts([]);
    resetArtifactPreviewState();
    setWorkerMemoryMap({});
    handleCloseWorkerMemory();
    resetWorkerBindingState();
    resetWorkerIdentityCaches();
    setWorkerCells({});
    setWorkerLogs({});
    setNodeTaskLogs({});
    setNodeTaskCells({});

    setIsInitializing(!recentlyReady);
    setInitStatus(recentlyReady ? 'Refreshing Research Workspace in the background...' : 'Opening Research Workspace...');

    if (initSourceRef.current) {
      initSourceRef.current.close();
    }
    if (initWatchdogRef.current) {
      window.clearTimeout(initWatchdogRef.current);
      initWatchdogRef.current = null;
    }
    if (planSourceRef.current) {
      planSourceRef.current.close();
      planSourceRef.current = null;
    }
    if (workerLogSourceRef.current) {
      workerLogSourceRef.current.close();
      workerLogSourceRef.current = null;
    }

    const eventSource = recentlyReady
      ? null
      : new EventSource(`${apiBaseUrl}/api/biolab/init_context_stream?folder=${encodeURIComponent(currentFolder)}`);
    initSourceRef.current = eventSource;
    let initFinished = false;
    let initContextReady = recentlyReady;
    let projectDataReady = false;
    let chatSocketReady = false;

    const maybeFinishInit = (statusText?: string) => {
      if (!isActiveRequest()) return;
      if (initFinished) return;
      if (!initContextReady || !projectDataReady || !chatSocketReady) {
        if (statusText) setInitStatus(statusText);
        return;
      }
      initFinished = true;
      if (statusText) setInitStatus(statusText);
      if (initWatchdogRef.current) {
        window.clearTimeout(initWatchdogRef.current);
        initWatchdogRef.current = null;
      }
      if (eventSource && initSourceRef.current === eventSource) {
        eventSource.close();
        initSourceRef.current = null;
      }
      markReadyCache(currentFolder);
      setIsInitializing(false);
    };

    const markInitContextReady = (statusText?: string) => {
      initContextReady = true;
      maybeFinishInit(statusText || 'Loading project data...');
    };

    initWatchdogRef.current = window.setTimeout(() => {
      initContextReady = true;
      projectDataReady = true;
      chatSocketReady = true;
      maybeFinishInit('Initialization timed out. You can continue while it finishes in the background.');
    }, recentlyReady ? 8000 : 20000);

    if (eventSource) {
      eventSource.onmessage = (event) => {
        if (!isActiveRequest()) return;
        try {
          const payload = JSON.parse(event.data);
          if (payload.type === 'progress') {
            setInitStatus(payload.data);
          } else if (payload.type === 'done') {
            markInitContextReady('Loading project data...');
          } else if (payload.type === 'error') {
            markInitContextReady(`Context warning: ${payload.data}. Loading project data...`);
          }
        } catch (e) {
          console.error('SSE Parse Error', e);
        }
      };

      eventSource.onerror = (err) => {
        if (!isActiveRequest()) return;
        console.error('Init SSE Error', err);
        markInitContextReady('Context stream dropped. Loading project data...');
      };
    }

    const loadProjectData = async () => {
      try {
        if (!isActiveRequest()) return;
        historyTimer = window.setTimeout(() => historyRequest.abort(), 20000);
        const history = fetch(`${apiBaseUrl}/api/biolab/history?folder=${encodeURIComponent(currentFolder)}`, { signal: historyRequest.signal })
          .then(response => response.json())
          .catch(() => ({ code: 503, data: [] }))
          .finally(() => window.clearTimeout(historyTimer));
        const planRes = await fetch(`${apiBaseUrl}/api/biolab/project-flow/plan?folder=${encodeURIComponent(currentFolder)}&view=canvas`, { signal: bootstrap.signal });
        const planData = await planRes.json();
        if (!isActiveRequest()) return;

        if (planData.code === 200 && planData.data && Array.isArray(planData.data.nodes)) {
          if (syncStatusesFromPlan(planData.data) !== false) setCurrentPlan(planData.data);
          // Native MapCore runs do not emit legacy Socket.IO plan events.
          // Subscribe even with no chat history and with legacy SSE disabled.
          if (planData.data.authority === 'mapcore') {
            planSourceRef.current?.close();
            // Render independently of chat history, socket and context readiness.
            setIsInitializing(false);
            const params = new URLSearchParams({ folder: currentFolder, view: 'canvas',
              project_id: planData.data.project_id, since: String(planData.data.map_revision) });
            const stream = new EventSource(`${apiBaseUrl}/api/biolab/project-flow/plan/stream?${params}`);
            planSourceRef.current = stream;
            stream.onmessage = event => {
              if (!isActiveRequest()) return;
              try {
                const payload = JSON.parse(event.data);
                if (payload.type === 'plan_update' && Array.isArray(payload.plan?.nodes)) {
                  if (syncStatusesFromPlan(payload.plan) !== false) setCurrentPlan(payload.plan);
                } else if (payload.type === 'activity_update') {
                  setCurrentPlan((previous: any) => applyTaskActivityDelta(previous, payload.activity));
                }
              } catch (error) { console.warn('Unable to read task activity update', error); }
            };
            // EventSource reconnects automatically after temporary network loss.
          }
          if (planData.data.authority !== 'mapcore') await fetchLatestHybridGraph(currentFolder);
        } else {
          await fetchLatestHybridGraph(currentFolder);
        }

        const historyData = await history;
        if (!isActiveRequest()) return;
        if (historyData.code === 200 && historyData.data && historyData.data.length > 0) {
          if (enableSseFallback && planData.data?.authority !== 'mapcore') {
            if (planSourceRef.current) {
              planSourceRef.current.close();
            }

            const planUrl = `${apiBaseUrl}/api/biolab/project-flow/plan/stream?folder=${encodeURIComponent(currentFolder)}`;
            const planSource = new EventSource(planUrl);
            planSourceRef.current = planSource;

            planSource.onmessage = (event) => {
              try {
                const payload = JSON.parse(event.data);
                if (payload.type === 'plan_update' && payload.plan && Array.isArray(payload.plan.nodes)) {
                  setCurrentPlan(payload.plan);
                  // Always sync terminal statuses from plan.json immediately.
                  // plan.json is saved before report_bioflow_node_state_by_project is called,
                  // so it already has the correct status while the bioflow event may not have
                  // been written yet. This ensures completed nodes show as done right away.
                  syncStatusesFromPlan(payload.plan);
                  setMessages((prev) => appendMissingPlanTerminalMessages(prev, payload.plan, createMessage, buildWorkerScopeKey));
                  if (currentRunIdRef.current && Number(currentRunIdRef.current) > 0) {
                    scheduleRuntimeSync(Number(currentRunIdRef.current), { fetchArtifacts: false, delayMs: 80 });
                  }
                }
              } catch (e) {
                console.error('[SSE] Parse error', e);
              }
            };

            planSource.onerror = (err) => {
              console.error('[SSE] Plan stream error, closing fallback stream', err);
              planSource.close();
              planSourceRef.current = null;
            };

            if (workerLogSourceRef.current) {
              workerLogSourceRef.current.close();
            }

            const logUrl = `${apiBaseUrl}/api/worker/log/stream?folder=${encodeURIComponent(currentFolder)}`;
            const logSource = new EventSource(logUrl);
            workerLogSourceRef.current = logSource;

            logSource.onmessage = (event) => {
              try {
                const payload = JSON.parse(event.data);
                if (payload.type === 'connected') return;

                const newLog: ExecutionLog = {
                  type: normalizeExecutionLogType(payload.type),
                  content: payload.content,
                  timestamp: new Date(payload.timestamp).toLocaleTimeString(),
                };
                const workerRef = toWorkerScopeRef({
                  scopeKey: payload.worker_scope_key,
                  workerType: payload.worker_type,
                  workerId: payload.worker_id,
                  rosterEntryId: payload.roster_entry_id,
                  workerName: payload.worker_name,
                });
                const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload.worker_type });
                if (!workerScopeKey) return;
                ensureSelectedWorker(workerRef);
                const executionSessionSummary = getPayloadExecutionSessionSummary(payload);
                if (executionSessionSummary) {
                  applyWorkerExecutionSession(workerRef, executionSessionSummary);
                }
                if (TOOL_CALL_EVENT_TYPES.has(String(payload.type || ''))) {
                  return;
                }

                setWorkerLogs((prev) => ({
                  ...prev,
                  [workerScopeKey]: [...(prev[workerScopeKey] || []), newLog],
                }));

                if (payload.type === 'done' && payload.task_id) {
                  setWorkerCells((prev) => {
                    const cells = prev[workerScopeKey];
                    if (!cells || !cells.some((c) => c.status === 'running')) return prev;
                    return {
                      ...prev,
                      [workerScopeKey]: cells.map((c) =>
                        c.status === 'running' ? { ...c, status: 'success' as const } : c,
                      ),
                    };
                  });
                  if (planRefreshTimerRef.current) { window.clearTimeout(planRefreshTimerRef.current); planRefreshTimerRef.current = null; }
                  if (runtimeSyncTimerRef.current) { window.clearTimeout(runtimeSyncTimerRef.current); runtimeSyncTimerRef.current = null; }
                  schedulePlanRuntimeRefresh(currentFolder, 0);
                  const taskId = getPayloadTaskId(payload);
                  setMessages((prev) => {
                    if (hasTaskEventMessage(prev, taskId, 'completed')) return prev;
                    const workerDoneMessage: Message = createMessage({
                      id: `task_completed_${taskId || Date.now().toString()}`,
                      role: 'worker',
                      workerType: payload.worker_type,
                      workerName: payload.worker_name,
                      workerScopeKey,
                      content: buildTaskCompletionChatContent(payload),
                      timestamp: Date.now(),
                      logs: [],
                      taskId,
                      taskEvent: 'completed',
                    });
                    return [...prev, workerDoneMessage];
                  });
                } else if (payload.type === 'error' && payload.task_id) {
                  setWorkerCells((prev) => {
                    const cells = prev[workerScopeKey];
                    if (!cells || !cells.some((c) => c.status === 'running')) return prev;
                    return {
                      ...prev,
                      [workerScopeKey]: cells.map((c) =>
                        c.status === 'running' ? { ...c, status: 'error' as const } : c,
                      ),
                    };
                  });
                  if (planRefreshTimerRef.current) { window.clearTimeout(planRefreshTimerRef.current); planRefreshTimerRef.current = null; }
                  if (runtimeSyncTimerRef.current) { window.clearTimeout(runtimeSyncTimerRef.current); runtimeSyncTimerRef.current = null; }
                  schedulePlanRuntimeRefresh(currentFolder, 0);
                  const workerErrorMessage: Message = createMessage({
                    id: `task_failed_${payload.task_id || Date.now().toString()}`,
                    role: 'worker',
                    workerType: payload.worker_type,
                    workerName: payload.worker_name,
                    workerScopeKey,
                    content: `**TaskFailed**\n\n${payload.content || "UnknownError."}`,
                    timestamp: Date.now(),
                    taskId: getPayloadTaskId(payload),
                    taskEvent: 'failed',
                  });
                  setMessages((prev) => (
                    hasTaskEventMessage(prev, workerErrorMessage.taskId || '', 'failed') ? prev : [...prev, workerErrorMessage]
                  ));
                }
              } catch (e) {
                console.error('[Worker Log SSE] Parse error', e);
              }
            };

            logSource.onerror = (err) => {
              console.error('[Worker Log SSE] Error, closing fallback stream', err);
              logSource.close();
              workerLogSourceRef.current = null;
            };
          }

          setMessages((pending) => appendMissingPlanTerminalMessages(
            [...historyData.data, ...pending.filter(msg => !historyData.data.some((saved: any) => saved.id === msg.id))],
            planData?.data,
            createMessage,
            buildWorkerScopeKey,
          ));

          const restoredLogs: Record<string, ExecutionLog[]> = {};
          historyData.data.forEach((msg: any) => {
            const scopeKey = String(msg.workerScopeKey || '').trim() || buildWorkerScopeKey({
              workerType: msg.workerType,
            });
            if (msg.role === 'worker' && scopeKey && msg.logs && msg.logs.length > 0) {
              if (!restoredLogs[scopeKey]) {
                restoredLogs[scopeKey] = [];
              }
              // Filter out Notebook-cell events (react_thought / react_code / react_result).
              // These are only meaningful for the Notebook tab and get normalized to 'log'
              // type (showing raw Python script text) because they're not in EXECUTION_LOG_TYPES.
              restoredLogs[scopeKey] = [
                ...restoredLogs[scopeKey],
                ...msg.logs
                  .filter((log: any) => !NOTEBOOK_EVENT_TYPES.has(String(log?.type || '')))
                  .map((log: any) => normalizeExecutionLog(log)),
              ];
            }
          });
          setWorkerLogs((prev) => {
            const merged = { ...prev };
            Object.entries(restoredLogs).forEach(([scopeKey, logs]) => {
              const current = merged[scopeKey] || [];
              if (current.length === 0) {
                merged[scopeKey] = logs;
                return;
              }
              const seen = new Set(
                current.map((item) => `${item.type}\n${item.timestamp}\n${item.content}`),
              );
              const historyOnly = logs.filter(
                (item) => !seen.has(`${item.type}\n${item.timestamp}\n${item.content}`),
              );
              merged[scopeKey] = [...historyOnly, ...current].slice(-MAX_WORKER_LOGS);
            });
            return merged;
          });
        } else if (historyData.code !== 200) {
          message.warning('Chat history could not be loaded. Reopen the project to retry. Your saved history has not changed.');
        } else {
          setMessages((pending) => pending.length ? pending : appendMissingPlanTerminalMessages([
            {
              id: Date.now().toString(),
              role: 'boss',
              content: `Switched to environment:
\n${getPathBaseName(currentFolder) || currentFolder}\n\nA new project was detected. The workspace is ready.`,
              timestamp: Date.now(),
            },
          ], planData?.data, createMessage, buildWorkerScopeKey));
        }

        projectDataReady = true;
        setInitStatus('Connecting to project chat...');

        if (socketRef.current) {
          socketRef.current.disconnect();
        }
        const socket = io(socketBaseUrl, {
          transports: ['websocket'],
          reconnectionAttempts: 5,
        });
        socketRef.current = socket;

        socket.on('connect', () => {
          socket.emit('join', { room: currentFolder });
          if (planData.data?.authority !== 'mapcore') refreshPlanAndHybrid(currentFolder);
          chatSocketReady = true;
          maybeFinishInit('Research Workspace is ready.');
        });

        socket.on('connect_error', () => {
          setInitStatus('Still connecting to project chat...');
        });

        socket.on('worker_log', (payload: any) => {
          if (TOOL_CALL_EVENT_TYPES.has(String(payload.type || ''))) {
            const workerRef = toWorkerScopeRef(getPayloadWorkerLike(payload));
            const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload.worker_type });
            if (!workerScopeKey) return;
            ensureSelectedWorker(workerRef);
            const executionSessionSummary = getPayloadExecutionSessionSummary(payload);
            if (executionSessionSummary) {
              applyWorkerExecutionSession(workerRef, executionSessionSummary);
            }
            if (String(payload.type || '') === 'tool_call_completed') {
              onSpecialistToolCallCompleted?.(payload);
            }
            return;
          }
          // --- Notebook cell events ---
          if (payload.type === 'react_thought' || payload.type === 'react_code' || payload.type === 'react_result') {
            const workerRef = toWorkerScopeRef(getPayloadWorkerLike(payload));
            const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload.worker_type });
            if (!workerScopeKey) return;
            // turn_number and other metadata are inside payload.data (set by backend _push_worker_log)
            const cellData = payload.data || {};
            const turnNum = Number(cellData.turn_number ?? payload.turn_number ?? 0);
            const updateCells = (cells: ReactCell[]): ReactCell[] => {
              cells = [...cells];
              const existing = cells.find((c) => c.turnNumber === turnNum);
              if (payload.type === 'react_thought') {
                if (existing) {
                  existing.thought = String(payload.content || '');
                } else {
                  cells.push({ turnNumber: turnNum, title: '', thought: String(payload.content || ''),
                    code: '', filename: '', stdout: '', stderr: '', error: '', traceback: '', status: 'running' });
                }
              } else if (payload.type === 'react_code') {
                if (existing) {
                  existing.code = String(payload.content || '');
                  existing.title = String(cellData.title ?? payload.title ?? '');
                  existing.filename = String(cellData.filename ?? payload.filename ?? '');
                } else {
                  cells.push({ turnNumber: turnNum,
                    title: String(cellData.title ?? payload.title ?? ''),
                    thought: '', code: String(payload.content || ''),
                    filename: String(cellData.filename ?? payload.filename ?? ''),
                    stdout: '', stderr: '', error: '', traceback: '', status: 'running' });
                }
              } else if (payload.type === 'react_result') {
                if (existing) {
                  existing.stdout = String(payload.content || '');
                  existing.stderr = String(cellData.stderr ?? payload.stderr ?? '');
                  existing.error = String(cellData.error ?? payload.error ?? '');
                  existing.traceback = String(cellData.traceback ?? payload.traceback ?? '');
                  existing.status = (String(cellData.status ?? payload.status ?? 'success') as 'success' | 'error');
                  existing.title = String(cellData.title ?? payload.title ?? existing.title);
                }
              }
              return cells;
            };
            setWorkerCells((prev) => ({ ...prev, [workerScopeKey]: updateCells(prev[workerScopeKey] || []) }));
            // Also write to per-node (task_id) storage for console isolation
            if (payload.task_id) {
              setNodeTaskCells((prev) => ({ ...prev, [payload.task_id]: updateCells(prev[payload.task_id] || []) }));
            }
            return;
          }

          if (payload.type === 'stream_chunk') {
            const workerRef = toWorkerScopeRef(getPayloadWorkerLike(payload));
            const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload.worker_type });
            if (!workerScopeKey) return;
            ensureSelectedWorker(workerRef);
            const executionSessionSummary = getPayloadExecutionSessionSummary(payload);
            if (executionSessionSummary) {
              applyWorkerExecutionSession(workerRef, executionSessionSummary);
            }
            appendWorkerRuntimeChatMessage(workerRef, payload);
            const chunkText = String(payload.content ?? '');
            const appendChunk = (logs: ExecutionLog[]): ExecutionLog[] => {
              if (logs.length > 0 && logs[logs.length - 1].type === 'stream_chunk') {
                const updatedLogs = [...logs];
                updatedLogs[updatedLogs.length - 1] = { ...updatedLogs[updatedLogs.length - 1], content: updatedLogs[updatedLogs.length - 1].content + chunkText };
                return updatedLogs;
              }
              return [...logs, { type: 'stream_chunk' as any, content: chunkText, timestamp: new Date(payload.timestamp).toLocaleTimeString() }];
            };
            setWorkerLogs((prev) => ({ ...prev, [workerScopeKey]: appendChunk(prev[workerScopeKey] || []) }));
            if (payload.task_id) {
              setNodeTaskLogs((prev) => ({ ...prev, [payload.task_id]: appendChunk(prev[payload.task_id] || []) }));
            }
            return;
          }

          const newLog: ExecutionLog = {
            type: normalizeExecutionLogType(payload.type),
            content: payload.content,
            timestamp: new Date(payload.timestamp).toLocaleTimeString(),
          };
          const workerRef = toWorkerScopeRef(getPayloadWorkerLike(payload));
          const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload.worker_type });
          if (!workerScopeKey) return;
          ensureSelectedWorker(workerRef);
          const executionSessionSummary = getPayloadExecutionSessionSummary(payload);
          if (executionSessionSummary) {
            applyWorkerExecutionSession(workerRef, executionSessionSummary);
          }
          appendWorkerRuntimeChatMessage(workerRef, payload);
          setWorkerLogs((prev) => {
            const arr = [...(prev[workerScopeKey] || []), newLog];
            return { ...prev, [workerScopeKey]: arr.length > MAX_WORKER_LOGS ? arr.slice(-MAX_WORKER_LOGS) : arr };
          });
          // Also write to per-node (task_id) log storage for console isolation
          if (payload.task_id) {
            setNodeTaskLogs((prev) => {
              const arr = [...(prev[payload.task_id] || []), newLog];
              return { ...prev, [payload.task_id]: arr.length > MAX_WORKER_LOGS ? arr.slice(-MAX_WORKER_LOGS) : arr };
            });
          }

          if (payload.type === 'done' && payload.task_id) {
            // Fix: finalize any cell still stuck in 'running' status
            setWorkerCells((prev) => {
              const cells = prev[workerScopeKey];
              if (!cells || !cells.some((c) => c.status === 'running')) return prev;
              return {
                ...prev,
                [workerScopeKey]: cells.map((c) =>
                  c.status === 'running' ? { ...c, status: 'success' as const } : c,
                ),
              };
            });
            // Also finalize per-node cells
            setNodeTaskCells((prev) => {
              const cells = prev[payload.task_id];
              if (!cells || !cells.some((c: any) => c.status === 'running')) return prev;
              return { ...prev, [payload.task_id]: cells.map((c: any) => c.status === 'running' ? { ...c, status: 'success' } : c) };
            });
            // Fix: clear any pending debounce timer and force an immediate sync
            if (planRefreshTimerRef.current) {
              window.clearTimeout(planRefreshTimerRef.current);
              planRefreshTimerRef.current = null;
            }
            if (runtimeSyncTimerRef.current) {
              window.clearTimeout(runtimeSyncTimerRef.current);
              runtimeSyncTimerRef.current = null;
            }
            schedulePlanRuntimeRefresh(currentFolder, 0);
            const taskId = getPayloadTaskId(payload);
            setMessages((prev) => {
              if (hasTaskEventMessage(prev, taskId, 'completed')) return prev;
              const workerDoneMessage: Message = createMessage({
                id: `task_completed_${taskId || Date.now().toString()}`,
                role: 'worker',
                workerType: payload.worker_type,
                workerName: payload.worker_name,
                workerScopeKey,
                content: buildTaskCompletionChatContent(payload),
                timestamp: Date.now(),
                logs: [],
                taskId,
                taskEvent: 'completed',
              });
              return [...prev, workerDoneMessage];
            });
          }

          if (payload.type === 'error' && payload.task_id) {
            // Fix: finalize any running cells on error too
            setWorkerCells((prev) => {
              const cells = prev[workerScopeKey];
              if (!cells || !cells.some((c) => c.status === 'running')) return prev;
              return {
                ...prev,
                [workerScopeKey]: cells.map((c) =>
                  c.status === 'running' ? { ...c, status: 'error' as const } : c,
                ),
              };
            });
            if (planRefreshTimerRef.current) {
              window.clearTimeout(planRefreshTimerRef.current);
              planRefreshTimerRef.current = null;
            }
            if (runtimeSyncTimerRef.current) {
              window.clearTimeout(runtimeSyncTimerRef.current);
              runtimeSyncTimerRef.current = null;
            }
            schedulePlanRuntimeRefresh(currentFolder, 0);
            const workerErrorMessage: Message = createMessage({
              id: `task_failed_${payload.task_id || Date.now().toString()}`,
              role: 'worker',
              workerType: payload.worker_type,
              workerName: payload.worker_name,
              workerScopeKey,
              content: `**TaskFailed**\n\n${payload.content || "UnknownError."}`,
              timestamp: Date.now(),
              taskId: getPayloadTaskId(payload),
              taskEvent: 'failed',
            });
            setMessages((prev) => (
              hasTaskEventMessage(prev, workerErrorMessage.taskId || '', 'failed') ? prev : [...prev, workerErrorMessage]
            ));
          }
        });

        socket.on('plan_update', (payload: any) => {
          if (!isActiveRequest() || planData.data?.authority === 'mapcore') return;
          if (!payload?.plan || !Array.isArray(payload.plan.nodes) || payload.plan.nodes.length === 0) return;
          setCurrentPlan(payload.plan);
          // Always sync terminal statuses from plan.json immediately (plan.json is authoritative
          // and is saved before the bioflow NODE_SUCCEEDED event is written).
          syncStatusesFromPlan(payload.plan);
          setMessages((prev) => appendMissingPlanTerminalMessages(prev, payload.plan, createMessage, buildWorkerScopeKey));
          if (currentRunIdRef.current && Number(currentRunIdRef.current) > 0) {
            scheduleRuntimeSync(Number(currentRunIdRef.current), { fetchArtifacts: false, delayMs: 100 });
          }
        });

        maybeFinishInit('Waiting for project chat...');
      } catch (e) {
        if (!isActiveRequest()) return;
        console.error('Failed to load project data', e);
        message.error({ content: 'Failed to load project context.', key: 'loading_ctx', duration: 3 });
        initContextReady = true;
        projectDataReady = true;
        chatSocketReady = true;
        maybeFinishInit('⚠️ Context loading failed. Retry or continue manually.');
      }
    };

    loadProjectData();

    return () => {
      if (isActiveRequest()) lastInitRequestRef.current = null;
      bootstrap.abort();
      historyRequest.abort();
      window.clearTimeout(historyTimer);
      if (initSourceRef.current) initSourceRef.current.close();
      if (initWatchdogRef.current) {
        window.clearTimeout(initWatchdogRef.current);
        initWatchdogRef.current = null;
      }
      if (planSourceRef.current) { planSourceRef.current.close(); planSourceRef.current = null; }
      if (workerLogSourceRef.current) { workerLogSourceRef.current.close(); workerLogSourceRef.current = null; }
      if (workflowEventSourceRef.current) { workflowEventSourceRef.current.close(); workflowEventSourceRef.current = null; }
      if (workflowEventReconnectTimerRef.current) { window.clearTimeout(workflowEventReconnectTimerRef.current); workflowEventReconnectTimerRef.current = null; }
      if (runtimeSyncTimerRef.current) { window.clearTimeout(runtimeSyncTimerRef.current); runtimeSyncTimerRef.current = null; }
      if (planRefreshTimerRef.current) { window.clearTimeout(planRefreshTimerRef.current); planRefreshTimerRef.current = null; }
      workflowEventStreamAliveRef.current = false;
      setWorkflowEventStreamAlive(false);
      if (socketRef.current) {
        socketRef.current.emit('leave', { room: currentFolder });
        socketRef.current.disconnect();
        socketRef.current = null;
      }
    };
  }, [currentFolder]); // eslint-disable-line react-hooks/exhaustive-deps
};
