import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import { message } from 'antd';
import { chatDraftKey } from '../WorkspaceRoster';
import { verifyMapCoreStart } from '../MapCoreActions';
import { ChatHistoryRequests, executionSessionWorkerIdentity, specialistChatRunProgressText, specialistChatFailureText } from '../WorkerChatStateUtils';
import { readChatClearResponse } from '../workerChatClearResponse';
import { deleteTaskRun, taskBundleRequest, taskBundleChanged } from '../components/TaskRunToolbar';
import { taskProposalReceipt } from '../TaskUpdateUtils';
import { TASK_PLANNING_CHAT_EVENT, taskPlanningForScope, taskPlanningPrefill, taskPlanningRequest, type TaskPlanningChatContext } from '../TaskPlanningChatUtils';
import type { ChatAttachment, ExecutionSessionAction, WorkerChatMessage, WorkerChatSessionState, WorkerScopeRef, WorkerTaskBrief } from '../BioLabTypes';
import {
  compressScriptSnippet,
  makeEmptyWorkerChatSession,
  mergeWorkerChatMessages,
  normalizeContextTokenStats,
  summarizeWorkerRuntimeChatEvent,
} from '../BioLabRuntimeUtils';

interface UseWorkerChatOptions {
  apiBaseUrl: string;
  currentFolder: string;
  toWorkerScopeRef: (workerLike: any) => WorkerScopeRef | null;
  getAssignedTasksForWorker: (workerLike: any) => WorkerTaskBrief[];
  getLatestScriptSnippetForWorker: (workerLike: any) => string;
  resolveWorkerDbId: (workerLike: any) => number | null | undefined;
  getWorkerDisplayNameByScopeKey: (scopeKey?: string | null, fallbackType?: string) => string;
  buildWorkerScopeKey: (args: { workerType?: string; workerId?: number | null; rosterEntryId?: string | null; workerName?: string | null }) => string;
  setResolvedWorkerDbId: (workerLike: any, workerId: number) => void;
  applyWorkerExecutionSessionDetails: (workerLike: any, rawDetails: any) => void;
  onSelectWorkerScope: (scopeKey: string) => void;
}

interface UseWorkerChatResult {
  workerChatPlanContext: TaskPlanningChatContext | null;
  workerChatDraft: { token: number; text: string } | undefined;
  clearWorkerChatPlanContext: () => void;
  workerChatVisible: boolean;
  workerChatWorker: WorkerScopeRef | null;
  workerChatAttachments: ChatAttachment[];
  workerChatAttachmentUploading: boolean;
  workerDraftScope?: string;
  hasDraftAttachments: (key: string) => boolean;
  sendWorkspaceMessage: (worker: WorkerScopeRef, text: string) => boolean;
  workerChatSessions: Record<string, WorkerChatSessionState>;
  setWorkerChatVisible: Dispatch<SetStateAction<boolean>>;
  setWorkerChatWorker: Dispatch<SetStateAction<WorkerScopeRef | null>>;
  setWorkerChatSessions: Dispatch<SetStateAction<Record<string, WorkerChatSessionState>>>;
  resetWorkerChatState: () => void;
  migrateWorkerChatScope: (sourceScopeKey: string, targetRef: WorkerScopeRef) => void;
  loadWorkerChatSession: (workerLike: any, force?: boolean) => Promise<void>;
  handleOpenWorkerChat: (workerLike: any, draftText?: string) => Promise<void>;
  handleCloseWorkerChat: () => void;
  handleSendWorkerChatMessage: (content?: string) => Promise<void>;
  handleUploadWorkerChatAttachment: (file: File) => Promise<void>;
  handleRemoveWorkerChatAttachment: (attachmentId: string) => void;
  handleStopWorkerChatReply: () => Promise<void>;
  handleConfirmExecutionAction: (action: ExecutionSessionAction, executionSessionId: string) => Promise<void>;
  handleCancelExecutionAction: (action: ExecutionSessionAction, executionSessionId: string) => Promise<void>;
  handleStopExecutionAction: (action: ExecutionSessionAction, executionSessionId: string) => Promise<void>;
  handlePauseExecutionAction: (action: ExecutionSessionAction, executionSessionId: string) => Promise<void>;
  handleResumeExecutionAction: (action: ExecutionSessionAction, executionSessionId: string) => Promise<void>;
  handleClearWorkerChat: () => Promise<void>;
  appendWorkerRuntimeChatMessage: (workerRef: WorkerScopeRef | null, payload: any) => void;
}

const getErrorMessage = (err: unknown, fallback: string): string => {
  if (err instanceof Error && err.message) return err.message;
  if (typeof err === 'string' && err.trim()) return err;
  return fallback;
};

const parseChatAttachments = (raw: any): ChatAttachment[] => (
  (Array.isArray(raw) ? raw : [])
    .filter((item: any) => item && typeof item === 'object' && item.path)
    .slice(0, 8)
    .map((item: any) => ({
      attachmentId: String(item.attachment_id || item.attachmentId || item.sha256 || item.path),
      scope: String(item.scope || 'project'),
      name: String(item.name || item.original_name || item.path).split('/').pop() || 'attachment',
      path: String(item.path || ''),
      mountedPath: String(item.mounted_path || item.mountedPath || item.path || ''),
      kind: String(item.kind || 'document'),
      mimeType: String(item.mime_type || item.mimeType || 'application/octet-stream'),
      sizeBytes: Number(item.size_bytes || item.sizeBytes || 0),
      sha256: String(item.sha256 || '') || undefined,
    }))
);

const getIncrementalPhaseLabel = (phase?: string | null) => {
  const normalized = String(phase || '').trim().toLowerCase();
  const labelMap: Record<string, string> = {
    plan: 'Plan',
    install: 'Install',
    execute: 'Execute',
  };
  return labelMap[normalized] || (phase || 'Unknown Phase');
};

const buildIncrementalTurnSignature = (turn: any) => {
  if (!turn || typeof turn !== 'object') return '';
  return [
    Number(turn.turn || 0) || 0,
    String(turn.phase || '').trim().toLowerCase(),
    String(turn.status || '').trim().toLowerCase(),
    Number(turn.step_index || 0) || 0,
    String(turn.step_title || '').trim(),
    String(turn.error || '').trim(),
  ].join('|');
};

const describeIncrementalTurn = (turn: any): { stage: 'coding' | 'running' | 'success' | 'error' | 'info'; content: string } | null => {
  if (!turn || typeof turn !== 'object') return null;
  const turnNumber = Number(turn.turn || 0) || 0;
  const phase = String(turn.phase || '').trim().toLowerCase();
  const status = String(turn.status || '').trim().toLowerCase();
  if (!turnNumber || !phase || !status) return null;

  const phaseLabel = getIncrementalPhaseLabel(phase);
  const stepIndex = Number(turn.step_index || 0) || 0;
  const stepTitle = String(turn.step_title || '').trim();
  const errorText = String(turn.error || '').trim();
  const stepLabel = stepTitle ? `${stepIndex > 0 ? `Step ${stepIndex}: ` : ''}${stepTitle}` : (stepIndex > 0 ? `Step ${stepIndex}` : '');
  const subject = stepLabel ? `${phaseLabel} · ${stepLabel}` : phaseLabel;

  if (status === 'running') {
    if (phase === 'plan') return { stage: 'coding', content: `Turn ${turnNumber} : Running ${subject}` };
    if (phase === 'execute') return { stage: 'running', content: `Turn ${turnNumber} : Running ${subject}` };
    return { stage: 'info', content: `Turn ${turnNumber} : Running ${subject}` };
  }
  if (status === 'success' || status === 'completed') {
    if (phase === 'execute') return { stage: 'success', content: `Turn ${turnNumber} : completed${subject}` };
    return { stage: 'info', content: `Turn ${turnNumber} : completed${subject}` };
  }
  if (status === 'error' || status === 'failed') {
    return {
      stage: 'error',
      content: errorText ? `Turn ${turnNumber}  failed: ${subject}, ${errorText}` : `Turn ${turnNumber}  failed: ${subject}`,
    };
  }
  return { stage: 'info', content: `Turn ${turnNumber} : ${subject}(${status})` };
};

const parseWorkerChatMessages = (rawMessages: any[]): WorkerChatMessage[] => (
  (Array.isArray(rawMessages) ? rawMessages : [])
    .filter((item: any) => item && (item.role === 'boss' || item.role === 'worker'))
    .filter((item: any) => !(
      item.role === 'boss'
      && String(item.content || '').trim().startsWith('[Task Node]')
    ))
    .map((item: any) => ({
      id: String(item.id || `${item.role}_${item.timestamp || Date.now()}`),
      role: item.role === 'worker' ? 'worker' : 'boss',
      content: String(item.content || ''),
      timestamp: Number(item.timestamp || Date.now()),
      messageType: item.message_type === 'runtime' || item.messageType === 'runtime' ? 'runtime' : 'chat',
      runtimeStage: ['coding', 'running', 'success', 'error', 'info'].includes(String(item.runtime_stage || item.runtimeStage || ''))
        ? (String(item.runtime_stage || item.runtimeStage) as WorkerChatMessage['runtimeStage'])
        : undefined,
      chatRunId: String(item.chat_run_id || item.chatRunId || '').trim() || undefined,
      chatRunStatus: String(item.chat_run_status || item.chatRunStatus || '').trim() || undefined,
      attachments: parseChatAttachments(item.attachments),
      analysisSummary: typeof item.analysis_summary === 'string' ? item.analysis_summary : '',
      code: typeof item.code === 'string' ? item.code : '',
      codeFilename: typeof item.code_filename === 'string' ? item.code_filename : '',
      codeLanguage: typeof item.code_language === 'string' ? item.code_language : 'python',
      quickExec: item.quick_exec && typeof item.quick_exec === 'object'
        ? {
            status: String(item.quick_exec.status || ''),
            language: String(item.quick_exec.language || ''),
            cwd: String(item.quick_exec.cwd || ''),
            exitCode: item.quick_exec.exit_code !== null
              && item.quick_exec.exit_code !== undefined
              && Number.isFinite(Number(item.quick_exec.exit_code))
              ? Number(item.quick_exec.exit_code)
              : null,
            stdout: String(item.quick_exec.stdout || ''),
            outputTruncated: Boolean(item.quick_exec.output_truncated),
            evidenceSource: String(item.quick_exec.evidence_source || ''),
            observerEventId: String(item.quick_exec.observer_event_id || '') || null,
            reason: String(item.quick_exec.reason || ''),
          }
        : undefined,
    }))
);

const parseWorkerTaskBriefs = (rawTasks: any[], fallbackTasks: WorkerTaskBrief[]): WorkerTaskBrief[] => {
  if (!Array.isArray(rawTasks) || rawTasks.length === 0) return fallbackTasks;
  return rawTasks.map((task: any) => ({
    node_id: String(task?.node_id || ''),
    label: String(task?.label || 'UntitledTask'),
    status: String(task?.status || 'IDLE').toUpperCase(),
    instruction: String(task?.instruction || '').trim().slice(0, 240),
  }));
};

const parseWorkerResponseIdentity = (raw: any, fallbackScopeKey: string) => ({
  scopeKey: String(raw?.worker_scope_key || fallbackScopeKey).trim() || fallbackScopeKey,
  workerId: Number(raw?.worker_id || 0),
  rosterEntryId: String(raw?.roster_entry_id || '').trim(),
  workerName: String(raw?.worker_name || '').trim(),
});

const parseSpecialistChatRun = (raw: any, pendingMessageId = '') => ({
  runId: String(raw?.run_id || raw?.runId || '').trim(),
  status: String(raw?.status || 'queued').trim().toLowerCase(),
  partialContent: String(raw?.partial_content || raw?.partialContent || ''),
  activityMessage: String(raw?.activity?.message || ''),
  activityStep: Number(raw?.activity?.step || 0),
  startedAt: String(raw?.started_at || raw?.startedAt || ''),
  pendingMessageId: String(
    pendingMessageId
    || raw?.pending_message_id
    || `worker_pending_${raw?.run_id || raw?.runId || Date.now()}`,
  ),
  error: String(raw?.error || ''),
  abortReason: String(raw?.abort_reason || raw?.abortReason || ''),
  createdAt: String(raw?.created_at || raw?.createdAt || ''),
  updatedAt: String(raw?.updated_at || raw?.updatedAt || ''),
});

const waitForWorkerChatPoll = (delayMs: number) => new Promise<void>((resolve) => {
  window.setTimeout(resolve, delayMs);
});

export function useWorkerChat({
  apiBaseUrl,
  currentFolder,
  toWorkerScopeRef,
  getAssignedTasksForWorker,
  getLatestScriptSnippetForWorker,
  resolveWorkerDbId,
  getWorkerDisplayNameByScopeKey,
  buildWorkerScopeKey,
  setResolvedWorkerDbId,
  applyWorkerExecutionSessionDetails,
  onSelectWorkerScope,
}: UseWorkerChatOptions): UseWorkerChatResult {
  const [workerChatVisible, setWorkerChatVisible] = useState(false);
  const [fileDraft, setFileDraft] = useState<{ scope: string; folder: string; token: number; text: string }>();
  const [planningChat, setPlanningChat] = useState<{ scopeKey: string; context: TaskPlanningChatContext; draft: { token: number; text: string } } | null>(null);
  const planningOpenRequest = useRef(0);
  const notifiedProposals = useRef(new Set<string>());
  useEffect(() => { setPlanningChat(null); planningOpenRequest.current += 1; }, [currentFolder]);
  const [workerChatWorker, setWorkerChatWorker] = useState<WorkerScopeRef | null>(null);
  const currentPlanningChat = taskPlanningForScope(planningChat, workerChatWorker?.scopeKey);
  const revision = currentPlanningChat?.context;
  const workerDraftScope = revision ? JSON.stringify([revision.action_id, revision.expected_action_version, revision.operation]) : undefined;
  const draftKey = chatDraftKey(currentFolder, workerChatWorker?.scopeKey, workerDraftScope);
  const [files, setFiles] = useState<Record<string, ChatAttachment[]>>({});
  const [uploads, setUploads] = useState<Record<string, number>>({});
  const workerChatAttachments = files[draftKey] || [];
  const workerChatAttachmentUploading = Boolean(uploads[draftKey]);
  const hasDraftAttachments = (key: string) => !!(files[key]?.length || uploads[key]);
  const [workerChatSessions, setWorkerChatSessions] = useState<Record<string, WorkerChatSessionState>>({});
  const workerChatWorkerRef = useRef<WorkerScopeRef | null>(null);
  const workerChatPendingTimersRef = useRef<Record<string, number[]>>({});
  const workerChatRunPollersRef = useRef<Record<string, boolean>>({});
  const workerIncrementalTurnRef = useRef<Record<string, string>>({});
  const historyRequests = useRef(new ChatHistoryRequests());
  const sessionsRef = useRef(workerChatSessions);
  sessionsRef.current = workerChatSessions;
  const sendsInFlight = useRef(new Set<string>());

  useEffect(() => () => historyRequests.current.reset(), [currentFolder]);

  useEffect(() => {
    workerChatWorkerRef.current = workerChatWorker;
  }, [workerChatWorker]);

  const clearWorkerChatPendingTimers = useCallback((scopeKey: string) => {
    const timers = workerChatPendingTimersRef.current[scopeKey] || [];
    timers.forEach((timerId) => window.clearTimeout(timerId));
    delete workerChatPendingTimersRef.current[scopeKey];
  }, []);

  const scheduleWorkerChatPendingUpdates = useCallback((scopeKey: string, pendingId: string) => {
    clearWorkerChatPendingTimers(scopeKey);
    const updates = [
      { delay: 700, content: 'Reading Specialist context and recent chat…' },
      { delay: 2200, content: 'Calling the Specialist model…' },
      { delay: 5200, content: 'Still working — composing the reply…' },
      { delay: 10000, content: 'This is taking longer than usual. The request is still running…' },
    ];
    workerChatPendingTimersRef.current[scopeKey] = updates.map(({ delay, content }) => window.setTimeout(() => {
      setWorkerChatSessions((prev) => {
        const existing = prev[scopeKey];
        if (!existing?.sending) return prev;
        return {
          ...prev,
          [scopeKey]: {
            ...existing,
            messages: (existing.messages || []).map((item) => (
              item.id === pendingId ? { ...item, content, timestamp: Date.now() } : item
            )),
          },
        };
      });
    }, delay));
  }, [clearWorkerChatPendingTimers]);

  const appendWorkerIncrementalTurnMessage = useCallback((workerRef: WorkerScopeRef | null, executionSessionLike: any) => {
    const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({
      workerType: executionSessionLike?.worker_type,
      workerId: executionSessionLike?.worker_id,
    });
    if (!workerScopeKey) return;

    const turn = executionSessionLike?.last_incremental_turn;
    const signature = buildIncrementalTurnSignature(turn);
    if (!signature) return;
    if (workerIncrementalTurnRef.current[workerScopeKey] === signature) return;

    const event = describeIncrementalTurn(turn);
    if (!event) return;

    workerIncrementalTurnRef.current[workerScopeKey] = signature;
    setWorkerChatSessions((prev) => {
      const existing = prev[workerScopeKey];
      const activeScopeKey = workerChatWorkerRef.current?.scopeKey || '';
      if (!existing && activeScopeKey !== workerScopeKey) return prev;

      const session = existing || makeEmptyWorkerChatSession();
      return {
        ...prev,
        [workerScopeKey]: {
          ...session,
          messages: [
            ...(Array.isArray(session.messages) ? session.messages : []),
            {
              id: `turn_${workerScopeKey}_${signature}_${Date.now()}`,
              role: 'worker',
              content: event.content,
              timestamp: Date.now(),
              messageType: 'runtime',
              runtimeStage: event.stage,
            },
          ],
        },
      };
    });
  }, [buildWorkerScopeKey]);

  const resetWorkerChatState = useCallback(() => {
    historyRequests.current.reset();
    sendsInFlight.current.clear();
    Object.keys(workerChatPendingTimersRef.current).forEach(clearWorkerChatPendingTimers);
    Object.keys(workerChatRunPollersRef.current).forEach((runId) => {
      workerChatRunPollersRef.current[runId] = false;
    });
    workerChatRunPollersRef.current = {};
    setWorkerChatVisible(false);
    setWorkerChatWorker(null);
    setFiles({});
    setUploads({});
    setWorkerChatSessions({});
    workerIncrementalTurnRef.current = {};
  }, [clearWorkerChatPendingTimers]);

  const handleUploadWorkerChatAttachment = useCallback(async (file: File) => {
    if (!currentFolder) throw new Error('Open a Project before uploading an attachment.');
    setUploads(prev => ({ ...prev, [draftKey]: (prev[draftKey] || 0) + 1 }));
    try {
      const form = new FormData();
      form.append('project_path', currentFolder);
      form.append('file', file);
      const response = await fetch(`${apiBaseUrl}/api/files/project-attachments`, {
        method: 'POST',
        body: form,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Attachment upload failed (${response.status})`);
      }
      const attachment = parseChatAttachments([payload?.data?.attachment])[0];
      if (!attachment) throw new Error('Attachment upload returned no file descriptor.');
      setFiles(prev => ({ ...prev, [draftKey]: [
        ...(prev[draftKey] || []).filter(item => item.path !== attachment.path),
        attachment,
      ].slice(-8) }));
    } finally {
      setUploads(prev => ({ ...prev, [draftKey]: Math.max(0, (prev[draftKey] || 0) - 1) }));
    }
  }, [apiBaseUrl, currentFolder, draftKey]);

  const handleRemoveWorkerChatAttachment = useCallback((attachmentId: string) => {
    setFiles(prev => ({ ...prev, [draftKey]: (prev[draftKey] || []).filter(item => item.attachmentId !== attachmentId) }));
  }, [draftKey]);

  const migrateWorkerChatScope = useCallback((sourceScopeKey: string, targetRef: WorkerScopeRef) => {
    const sourceKey = String(sourceScopeKey || '').trim();
    const targetKey = String(targetRef?.scopeKey || '').trim();
    if (!sourceKey || !targetKey || sourceKey === targetKey) return;

    setWorkerChatSessions((prev) => {
      const sourceState = prev[sourceKey];
      const targetState = prev[targetKey];
      if (!sourceState && !targetState) return prev;
      const source = sourceState || makeEmptyWorkerChatSession();
      const target = targetState || makeEmptyWorkerChatSession();
      const next = { ...prev };
      delete next[sourceKey];
      next[targetKey] = {
        ...source,
        ...target,
        messages: mergeWorkerChatMessages(target.messages, source.messages),
        assignedTasks: target.assignedTasks.length > 0 ? target.assignedTasks : source.assignedTasks,
        scriptSnippet: target.scriptSnippet || source.scriptSnippet,
        contextTokens: target.contextTokens || source.contextTokens,
        loading: target.loading || source.loading,
        sending: target.sending || source.sending,
        activeRun: target.activeRun || source.activeRun,
        loaded: target.loaded || source.loaded,
        error: target.error || source.error,
      };
      return next;
    });

    if (workerChatPendingTimersRef.current[sourceKey]) {
      workerChatPendingTimersRef.current[targetKey] = [
        ...(workerChatPendingTimersRef.current[targetKey] || []),
        ...workerChatPendingTimersRef.current[sourceKey],
      ];
      delete workerChatPendingTimersRef.current[sourceKey];
    }
    if (workerIncrementalTurnRef.current[sourceKey]) {
      workerIncrementalTurnRef.current[targetKey] = workerIncrementalTurnRef.current[sourceKey];
      delete workerIncrementalTurnRef.current[sourceKey];
    }
    setWorkerChatWorker((prev) => (
      prev?.scopeKey === sourceKey ? { ...prev, ...targetRef } : prev
    ));
    onSelectWorkerScope(targetKey);
  }, [onSelectWorkerScope]);

  const updateWorkerChatRefFromResponse = useCallback((nextFields: {
    scopeKey?: string;
    workerId?: number | null;
    rosterEntryId?: string | null;
    workerName?: string | null;
    sourceScopeKey?: string | null;
  }) => {
    setWorkerChatWorker((prev) => {
      if (!prev) return prev;
      const sourceScopeKey = String(nextFields.sourceScopeKey || '').trim();
      const previousScopeKey = prev.scopeKey;
      if (sourceScopeKey && previousScopeKey && previousScopeKey !== sourceScopeKey) {
        const incomingScopeKey = String(nextFields.scopeKey || '').trim();
        if (!incomingScopeKey || previousScopeKey !== incomingScopeKey) {
          return prev;
        }
      }
      const nextScopeKey = String(nextFields.scopeKey || prev.scopeKey || '').trim() || prev.scopeKey;
      const nextWorkerId = Number(nextFields.workerId || 0);
      const nextRosterEntryId = String(nextFields.rosterEntryId || '').trim();
      const nextWorkerName = String(nextFields.workerName || '').trim();
      if (nextScopeKey && previousScopeKey && nextScopeKey !== previousScopeKey) {
        onSelectWorkerScope(nextScopeKey);
      }
      return {
        ...prev,
        scopeKey: nextScopeKey,
        workerId: nextWorkerId > 0 ? nextWorkerId : prev.workerId,
        rosterEntryId: nextRosterEntryId || prev.rosterEntryId,
        workerName: nextWorkerName || prev.workerName,
      };
    });
  }, [onSelectWorkerScope]);

  const applySpecialistChatRunSnapshot = useCallback((
    workerRef: WorkerScopeRef,
    sourceScopeKey: string,
    pendingMessageId: string,
    rawRun: any,
  ): boolean => {
    const run = parseSpecialistChatRun(rawRun, pendingMessageId);
    const status = run.status;
    const terminal = ['completed', 'aborted', 'failed'].includes(status);
    if (!terminal) {
      if (run.partialContent || run.activityMessage) clearWorkerChatPendingTimers(sourceScopeKey);
      setWorkerChatSessions((prev) => {
        const existing = prev[sourceScopeKey] || makeEmptyWorkerChatSession();
        const progressContent = specialistChatRunProgressText(run);
        return {
          ...prev,
          [sourceScopeKey]: {
            ...existing,
            sending: true,
            activeRun: run,
            error: '',
            messages: (existing.messages || []).map((item) => {
              if (item.id === pendingMessageId) {
                return {
                  ...item,
                  content: progressContent,
                  chatRunId: run.runId,
                  chatRunStatus: status,
                };
              }
              return item.chatRunId === run.runId
                ? { ...item, chatRunStatus: status }
                : item;
            }),
          },
        };
      });
      return false;
    }

    clearWorkerChatPendingTimers(sourceScopeKey);
    if (status === 'completed') {
      const workerReplyRaw = rawRun?.result && typeof rawRun.result === 'object'
        ? rawRun.result
        : {};
      const receipt = taskProposalReceipt(currentFolder, workerReplyRaw.task_plan_proposal);
      const receiptKey = receipt && JSON.stringify([receipt.projectPath, receipt.actionId, receipt.planningRunId]);
      if (receipt && !notifiedProposals.current.has(receiptKey)) {
        notifiedProposals.current.add(receiptKey);
        taskBundleChanged(receipt);
      }
      const workerReply: WorkerChatMessage = {
        ...parseWorkerChatMessages([{
          ...workerReplyRaw,
          role: 'worker',
          chat_run_id: run.runId,
          chat_run_status: 'completed',
        }])[0],
        content: String(workerReplyRaw?.content || run.partialContent || '').trim() || 'No reply received.',
        chatRunId: run.runId,
        chatRunStatus: 'completed',
      };
      const {
        scopeKey: replyScopeKey,
        workerId: replyWorkerId,
        rosterEntryId: replyRosterEntryId,
        workerName: replyWorkerName,
      } = parseWorkerResponseIdentity(workerReplyRaw, sourceScopeKey);
      const replyContextTokens = normalizeContextTokenStats(workerReplyRaw?.context_tokens);
      if (replyWorkerId > 0) {
        setResolvedWorkerDbId({
          scopeKey: replyScopeKey,
          workerType: workerRef.workerType,
          workerId: replyWorkerId,
          rosterEntryId: replyRosterEntryId || workerRef.rosterEntryId,
        }, replyWorkerId);
      }
      setWorkerChatSessions((prev) => {
        const sourceState = prev[sourceScopeKey] || makeEmptyWorkerChatSession();
        const targetState = prev[replyScopeKey] || makeEmptyWorkerChatSession();
        const baseMessages = (sourceState.messages && sourceState.messages.length > 0)
          ? sourceState.messages
          : targetState.messages;
        const mergedMessages = [
          ...(baseMessages || [])
            .filter((item) => item.id !== pendingMessageId)
            .map((item) => (
              item.chatRunId === run.runId
                ? { ...item, chatRunStatus: 'completed' }
                : item
            )),
          workerReply,
        ];
        const next = {
          ...prev,
          [replyScopeKey]: {
            ...targetState,
            sending: false,
            activeRun: null,
            loaded: true,
            error: '',
            assignedTasks: (targetState.assignedTasks && targetState.assignedTasks.length > 0)
              ? targetState.assignedTasks
              : sourceState.assignedTasks,
            scriptSnippet: targetState.scriptSnippet || sourceState.scriptSnippet,
            messages: mergedMessages,
            contextTokens: replyContextTokens || targetState.contextTokens || sourceState.contextTokens || null,
          },
        };
        if (replyScopeKey !== sourceScopeKey) delete next[sourceScopeKey];
        return next;
      });
      updateWorkerChatRefFromResponse({
        scopeKey: replyScopeKey,
        workerId: replyWorkerId > 0 ? replyWorkerId : undefined,
        rosterEntryId: replyRosterEntryId || undefined,
        workerName: replyWorkerName || undefined,
        sourceScopeKey,
      });
      const replyExecutionSession = workerReplyRaw?.execution_session || null;
      if (replyExecutionSession) {
        const resolvedRef = {
          ...workerRef,
          scopeKey: replyScopeKey,
          workerId: replyWorkerId > 0 ? replyWorkerId : workerRef.workerId,
          rosterEntryId: replyRosterEntryId || workerRef.rosterEntryId,
          workerName: replyWorkerName || workerRef.workerName,
        };
        applyWorkerExecutionSessionDetails(resolvedRef, replyExecutionSession);
        appendWorkerIncrementalTurnMessage(resolvedRef, replyExecutionSession);
      }
      return true;
    }

    const stoppedContent = run.partialContent.trim()
      ? `${run.partialContent.trim()}

[Reply stopped]`
      : "Current reply stopped.";
    const terminalMessage: WorkerChatMessage = {
      id: `worker_${run.runId}`,
      role: 'worker',
      content: status === 'aborted' ? stoppedContent : specialistChatFailureText(rawRun, run.error),
      timestamp: Date.now(),
      messageType: 'chat',
      runtimeStage: status === 'failed' ? 'error' : 'info',
      chatRunId: run.runId,
      chatRunStatus: status,
    };
    setWorkerChatSessions((prev) => {
      const existing = prev[sourceScopeKey] || makeEmptyWorkerChatSession();
      return {
        ...prev,
        [sourceScopeKey]: {
          ...existing,
          sending: false,
          activeRun: null,
          error: status === 'failed' ? (run.error || 'Specialist reply failed.') : '',
          messages: [
            ...(existing.messages || [])
              .filter((item) => (
                item.id !== pendingMessageId && item.id !== terminalMessage.id
              ))
              .map((item) => (
                item.chatRunId === run.runId
                  ? { ...item, chatRunStatus: status }
                  : item
              )),
            terminalMessage,
          ],
        },
      };
    });
    return true;
  }, [
    appendWorkerIncrementalTurnMessage,
    applyWorkerExecutionSessionDetails,
    clearWorkerChatPendingTimers,
    currentFolder,
    setResolvedWorkerDbId,
    updateWorkerChatRefFromResponse,
  ]);

  const pollSpecialistChatRun = useCallback(async (
    workerRef: WorkerScopeRef,
    sourceScopeKey: string,
    pendingMessageId: string,
    runId: string,
  ) => {
    if (!runId || workerChatRunPollersRef.current[runId]) return;
    workerChatRunPollersRef.current[runId] = true;
    let consecutiveErrors = 0;
    try {
      while (workerChatRunPollersRef.current[runId]) {
        try {
          const params = new URLSearchParams({ folder: currentFolder });
          const res = await fetch(`${apiBaseUrl}/api/worker/chat/runs/${encodeURIComponent(runId)}?${params.toString()}`);
          if (!res.ok) throw new Error(`Chat Run status failed (${res.status})`);
          const payload = await res.json();
          const rawRun = payload?.data?.run || {};
          consecutiveErrors = 0;
          if (applySpecialistChatRunSnapshot(
            workerRef,
            sourceScopeKey,
            pendingMessageId,
            rawRun,
          )) break;
        } catch (error) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= 5) {
            setWorkerChatSessions((prev) => ({
              ...prev,
              [sourceScopeKey]: {
                ...(prev[sourceScopeKey] || makeEmptyWorkerChatSession()),
                error: getErrorMessage(error, 'Unable to read Specialist Chat Run status.'),
              },
            }));
          }
        }
        await waitForWorkerChatPoll(600);
      }
    } finally {
      delete workerChatRunPollersRef.current[runId];
    }
  }, [apiBaseUrl, applySpecialistChatRunSnapshot, currentFolder]);

  const loadWorkerChatSession = useCallback(async (workerLike: any, force = false) => {
    const workerRef = toWorkerScopeRef(workerLike);
    if (!workerRef?.scopeKey || !currentFolder) return;
    if (sessionsRef.current[workerRef.scopeKey]?.sending || sendsInFlight.current.has(workerRef.scopeKey)) return;
    const requestKey = `${currentFolder}:${workerRef.scopeKey}`;
    const controller = historyRequests.current.begin(requestKey, force);
    if (!controller) return;
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    let succeeded = false;
    const fallbackTasks = getAssignedTasksForWorker(workerRef);
    const fallbackScript = getLatestScriptSnippetForWorker(workerRef);

    setWorkerChatSessions((prev) => {
      const existing = prev[workerRef.scopeKey] || makeEmptyWorkerChatSession();
      return {
        ...prev,
        [workerRef.scopeKey]: {
          ...existing,
          loading: true,
          error: '',
          assignedTasks: existing.assignedTasks.length > 0 ? existing.assignedTasks : fallbackTasks,
          scriptSnippet: existing.scriptSnippet || fallbackScript,
        },
      };
    });

    try {
      const params = new URLSearchParams({
        folder: currentFolder,
        worker_type: workerRef.workerType,
      });
      if (workerRef.workerName) params.set('worker_name', workerRef.workerName);
      if (workerRef.rosterEntryId) params.set('roster_entry_id', workerRef.rosterEntryId);
      if (workerRef.workerId && workerRef.workerId > 0) params.set('worker_id', String(workerRef.workerId));
      const url = `${apiBaseUrl}/api/worker/chat/history?${params.toString()}`;
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) {
        throw new Error(`Failed to load Specialist chat (${res.status})`);
      }
      const data = await res.json();
      if (!historyRequests.current.isCurrent(requestKey, controller)) return;
      const responseData = data?.data || {};
      const messagesParsed = parseWorkerChatMessages(responseData.messages);
      const assignedTasks = parseWorkerTaskBriefs(responseData.assigned_tasks, fallbackTasks);
      const scriptSnippet = compressScriptSnippet(String(responseData.script_snippet || fallbackScript || ''));
      const contextTokens = normalizeContextTokenStats(responseData.context_tokens);
      const rawActiveRun = responseData.active_chat_run && typeof responseData.active_chat_run === 'object'
        ? responseData.active_chat_run
        : null;
      const activeRun = rawActiveRun
        ? parseSpecialistChatRun(rawActiveRun)
        : null;
      const {
        scopeKey: responseScopeKey,
        workerId: responseWorkerId,
        rosterEntryId: responseRosterEntryId,
        workerName: responseWorkerName,
      } = parseWorkerResponseIdentity(responseData, workerRef.scopeKey);
      const responseExecutionSession = responseData.execution_session || null;

      if (responseWorkerId > 0) {
        setResolvedWorkerDbId({
          scopeKey: responseScopeKey,
          workerType: workerRef.workerType,
          workerId: responseWorkerId,
          rosterEntryId: responseRosterEntryId || workerRef.rosterEntryId,
        }, responseWorkerId);
      }

      setWorkerChatSessions((prev) => {
        const sourceKey = workerRef.scopeKey;
        const sourceState = prev[sourceKey] || makeEmptyWorkerChatSession();
        const targetState = prev[responseScopeKey] || makeEmptyWorkerChatSession();
        const liveMessages = responseScopeKey === sourceKey
          ? sourceState.messages
          : mergeWorkerChatMessages(targetState.messages, sourceState.messages);
        const nextState: WorkerChatSessionState = {
          ...targetState,
          assignedTasks,
          scriptSnippet,
          messages: (() => {
            const merged = mergeWorkerChatMessages(messagesParsed, liveMessages);
            if (!activeRun) return merged;
            if (merged.some((item) => item.id === activeRun.pendingMessageId)) return merged;
            return [
              ...merged,
              {
                id: activeRun.pendingMessageId,
                role: 'worker' as const,
                content: specialistChatRunProgressText(activeRun),
                timestamp: Date.now(),
                messageType: 'runtime' as const,
                runtimeStage: 'running' as const,
                chatRunId: activeRun.runId,
                chatRunStatus: activeRun.status,
              },
            ];
          })(),
          contextTokens,
          loading: false,
          loaded: true,
          sending: !!activeRun,
          activeRun,
          error: '',
        };
        const next = { ...prev, [responseScopeKey]: nextState };
        if (responseScopeKey !== sourceKey) {
          delete next[sourceKey];
        } else if (sourceState.loading || sourceState.sending) {
          next[sourceKey] = nextState;
        }
        return next;
      });
      clearWorkerChatPendingTimers(workerRef.scopeKey);
      updateWorkerChatRefFromResponse({
        scopeKey: responseScopeKey,
        workerId: responseWorkerId > 0 ? responseWorkerId : undefined,
        rosterEntryId: responseRosterEntryId || undefined,
        workerName: responseWorkerName || undefined,
        sourceScopeKey: workerRef.scopeKey,
      });
      if (responseExecutionSession) {
        applyWorkerExecutionSessionDetails({
          sourceScopeKey: workerRef.scopeKey,
          scopeKey: responseScopeKey,
          workerType: workerRef.workerType,
          workerId: responseWorkerId > 0 ? responseWorkerId : undefined,
          rosterEntryId: responseRosterEntryId || undefined,
          workerName: responseWorkerName || undefined,
        }, responseExecutionSession);
        appendWorkerIncrementalTurnMessage({
          ...workerRef,
          scopeKey: responseScopeKey,
          workerId: responseWorkerId > 0 ? responseWorkerId : workerRef.workerId,
          rosterEntryId: responseRosterEntryId || workerRef.rosterEntryId,
          workerName: responseWorkerName || workerRef.workerName,
        }, responseExecutionSession);
      }
      if (activeRun?.runId) {
        void pollSpecialistChatRun(
          {
            ...workerRef,
            scopeKey: responseScopeKey,
            workerId: responseWorkerId > 0 ? responseWorkerId : workerRef.workerId,
            rosterEntryId: responseRosterEntryId || workerRef.rosterEntryId,
            workerName: responseWorkerName || workerRef.workerName,
          },
          responseScopeKey,
          activeRun.pendingMessageId,
          activeRun.runId,
        );
      }
      succeeded = true;
    } catch (err: unknown) {
      if (!historyRequests.current.isCurrent(requestKey, controller)) return;
      setWorkerChatSessions((prev) => ({
        ...prev,
        [workerRef.scopeKey]: {
          ...(prev[workerRef.scopeKey] || makeEmptyWorkerChatSession()),
          assignedTasks: fallbackTasks,
          scriptSnippet: fallbackScript,
          contextTokens: null,
          loading: false,
          loaded: false,
          error: controller.signal.aborted
            ? "Chat history timed out. Keep typing or click Refresh to retry."
            : getErrorMessage(err, 'Failed to load Specialist chat.'),
        },
      }));
    } finally {
      window.clearTimeout(timeout);
      historyRequests.current.finish(requestKey, controller, succeeded);
    }
  }, [apiBaseUrl, appendWorkerIncrementalTurnMessage, applyWorkerExecutionSessionDetails, currentFolder, getAssignedTasksForWorker, getLatestScriptSnippetForWorker, pollSpecialistChatRun, setResolvedWorkerDbId, toWorkerScopeRef, updateWorkerChatRefFromResponse]);

  const handleOpenWorkerChat = useCallback(async (workerLike: any, draftText?: string) => {
    const workerRef = toWorkerScopeRef(workerLike);
    if (!workerRef?.scopeKey) return;
    if (typeof draftText === 'string' && draftText) {
      planningOpenRequest.current += 1;
      setPlanningChat(null);
      setFileDraft({ scope: workerRef.scopeKey, folder: currentFolder, token: Date.now(), text: draftText });
    } else setFileDraft(undefined);
    onSelectWorkerScope(workerRef.scopeKey);
    setWorkerChatWorker(workerRef);
    setWorkerChatVisible(true);
    await loadWorkerChatSession(workerRef, false);
  }, [loadWorkerChatSession, onSelectWorkerScope, toWorkerScopeRef, currentFolder]);

  useEffect(() => {
    const open = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (!detail || detail.projectPath !== currentFolder) return;
      const request = ++planningOpenRequest.current;
      void (async () => {
        try {
          const value = await taskBundleRequest(apiBaseUrl, currentFolder,
            '/' + encodeURIComponent(detail.actionId) + '/planning-context?operation=' + encodeURIComponent(detail.operation));
          if (request !== planningOpenRequest.current) return;
          const workerRef = toWorkerScopeRef(value.worker);
          if (!workerRef) throw new Error("The Specialist assigned to this task could not be found");
          setPlanningChat({ scopeKey: workerRef.scopeKey, context: value,
            draft: { token: Date.now(), text: taskPlanningPrefill(value) } });
          void handleOpenWorkerChat(workerRef);
        } catch (error) { message.error(getErrorMessage(error, "Unable to open the task revision chat")); }
      })();
    };
    window.addEventListener(TASK_PLANNING_CHAT_EVENT, open);
    return () => { window.removeEventListener(TASK_PLANNING_CHAT_EVENT, open); planningOpenRequest.current += 1; };
  }, [apiBaseUrl, currentFolder, toWorkerScopeRef, handleOpenWorkerChat]);

  useEffect(() => {
    if (!planningChat) return;
    const check = () => {
      const original = planningChat;
      void taskBundleRequest(apiBaseUrl, currentFolder, '/' + encodeURIComponent(original.context.action_id) + '/planning-context')
        .then(value => {
          if (value.expected_action_version !== original.context.expected_action_version) {
            setPlanningChat(current => current === original ? null : current);
          }
        }).catch(() => setPlanningChat(current => current === original ? null : current));
    };
    window.addEventListener('task-bundle-updated', check);
    return () => window.removeEventListener('task-bundle-updated', check);
  }, [apiBaseUrl, currentFolder, planningChat]);

  const handleCloseWorkerChat = useCallback(() => {
    if (workerChatWorkerRef.current?.scopeKey) {
      clearWorkerChatPendingTimers(workerChatWorkerRef.current.scopeKey);
    }
    planningOpenRequest.current += 1;
    setPlanningChat(null);
    setFileDraft(undefined);
    setWorkerChatVisible(false);
    setWorkerChatWorker(null);
  }, [clearWorkerChatPendingTimers]);

  const handleClearWorkerChat = useCallback(async () => {
    if (!workerChatWorker || !currentFolder) return;
    const workerRef = workerChatWorker;
    const workerKey = workerRef.scopeKey;
    const resolvedWorkerId = Number(resolveWorkerDbId(workerRef) || 0);
    const displayName = workerRef.workerName || getWorkerDisplayNameByScopeKey(workerRef.scopeKey, workerRef.workerType);
    setWorkerChatSessions((prev) => ({
      ...prev,
      [workerKey]: {
        ...(prev[workerKey] || makeEmptyWorkerChatSession()),
        error: '',
      },
    }));
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/chat/clear`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          folder: currentFolder,
          worker_type: workerRef.workerType,
          roster_entry_id: workerRef.rosterEntryId,
          worker_name: displayName,
          worker_id: resolvedWorkerId > 0 ? resolvedWorkerId : undefined,
        }),
      });
      const data = await readChatClearResponse(res);
      clearWorkerChatPendingTimers(workerKey);
      const responseData = data?.data || {};
      const {
        scopeKey: responseScopeKey,
        workerId: responseWorkerId,
        rosterEntryId: responseRosterEntryId,
        workerName: responseWorkerName,
      } = parseWorkerResponseIdentity(responseData, workerKey);
      setWorkerChatSessions((prev) => {
        const sourceState = prev[workerKey] || makeEmptyWorkerChatSession();
        const targetState = prev[responseScopeKey] || sourceState;
        const next = {
          ...prev,
          [responseScopeKey]: {
            ...targetState,
            messages: [],
            sending: false,
            loaded: true,
            error: '',
          },
        };
        if (responseScopeKey !== workerKey) {
          delete next[workerKey];
        }
        return next;
      });
      updateWorkerChatRefFromResponse({
        scopeKey: responseScopeKey,
        workerId: responseWorkerId > 0 ? responseWorkerId : undefined,
        rosterEntryId: responseRosterEntryId || undefined,
        workerName: responseWorkerName || undefined,
        sourceScopeKey: workerKey,
      });
      message.success('Specialist chat cleared.');
    } catch (err: unknown) {
      setWorkerChatSessions((prev) => ({
        ...prev,
        [workerKey]: {
          ...(prev[workerKey] || makeEmptyWorkerChatSession()),
          error: getErrorMessage(err, 'Failed to clear Specialist chat.'),
        },
      }));
      message.error(getErrorMessage(err, 'Failed to clear Specialist chat.'));
    }
  }, [
    apiBaseUrl,
    clearWorkerChatPendingTimers,
    currentFolder,
    getWorkerDisplayNameByScopeKey,
    resolveWorkerDbId,
    updateWorkerChatRefFromResponse,
    workerChatWorker,
  ]);

  const sendChatTurn = useCallback(async (workerRef: WorkerScopeRef, draft: string,
    attachments: ChatAttachment[], attachmentKey: string, planningChat: typeof currentPlanningChat) => {
    if (!workerRef || !currentFolder) return;
    if (sessionsRef.current[workerRef.scopeKey]?.sending || sendsInFlight.current.has(workerRef.scopeKey)) return;
    const content = (draft || '').trim() || (attachments.length > 0 ? "Please review and analyze the attached files." : '');
    if (!content) return;
    const workerType = workerRef.workerType;
    const workerKey = workerRef.scopeKey;
    sendsInFlight.current.add(workerKey);
    historyRequests.current.cancel(`${currentFolder}:${workerKey}`);
    const now = Date.now();
    const pendingId = `worker_pending_${now}`;
    const bossMsg: WorkerChatMessage = {
      id: `boss_${now}`,
      role: 'boss',
      content,
      timestamp: now,
      messageType: 'chat',
      attachments,
    };
    const pendingMsg: WorkerChatMessage = {
      id: pendingId,
      role: 'worker',
      content: 'Preparing Specialist context…',
      timestamp: now + 1,
      messageType: 'runtime',
      runtimeStage: 'info',
    };
    const fallbackTasks = getAssignedTasksForWorker(workerRef);
    const fallbackScript = getLatestScriptSnippetForWorker(workerRef);
    const resolvedWorkerId = Number(resolveWorkerDbId(workerRef) || 0);
    const displayName = workerRef.workerName || getWorkerDisplayNameByScopeKey(workerRef.scopeKey, workerType);

    setWorkerChatSessions((prev) => {
      const existing = prev[workerKey] || makeEmptyWorkerChatSession();
      return {
        ...prev,
        [workerKey]: {
          ...existing,
          sending: true,
          loading: false,
          error: '',
          assignedTasks: existing.assignedTasks.length > 0 ? existing.assignedTasks : fallbackTasks,
          scriptSnippet: existing.scriptSnippet || fallbackScript,
          messages: [...(existing.messages || []), bossMsg, pendingMsg],
        },
      };
    });
    scheduleWorkerChatPendingUpdates(workerKey, pendingId);

    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/chat/runs`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          folder: currentFolder,
          worker_type: workerType,
          roster_entry_id: workerRef.rosterEntryId,
          worker_name: displayName,
          worker_id: resolvedWorkerId > 0 ? resolvedWorkerId : undefined,
          message: content,
          task_plan_context: planningChat?.scopeKey === workerKey ? taskPlanningRequest(planningChat.context) : undefined,
          assigned_tasks: fallbackTasks,
          script_snippet: fallbackScript,
          attachments: attachments.map((item) => ({
            attachment_id: item.attachmentId,
            path: item.path,
          })),
        }),
      });
      if (!res.ok) {
        throw new Error(`Specialist Chat Run request failed (${res.status})`);
      }
      const data = await res.json();
      if (Number(data?.code || 0) !== 202) {
        throw new Error(data?.msg || 'Specialist chat failed.');
      }
      const rawRun = data?.data?.run || {};
      const activeRun = parseSpecialistChatRun(rawRun, pendingId);
      if (!activeRun.runId) throw new Error('Gateway did not return a Chat Run ID.');
      if (attachments.length) setFiles(prev => ({
        ...prev, [attachmentKey]: (prev[attachmentKey] || []).filter(item => !attachments.includes(item)),
      }));
      setWorkerChatSessions((prev) => {
        const existing = prev[workerKey] || makeEmptyWorkerChatSession();
        return {
          ...prev,
          [workerKey]: {
            ...existing,
            sending: true,
            activeRun,
            messages: (existing.messages || []).map((item) => (
              item.id === pendingId || item.id === bossMsg.id
                ? { ...item, chatRunId: activeRun.runId, chatRunStatus: activeRun.status }
                : item
            )),
          },
        };
      });
      void pollSpecialistChatRun(
        workerRef,
        workerKey,
        pendingId,
        activeRun.runId,
      );
    } catch (err: unknown) {
      clearWorkerChatPendingTimers(workerKey);
      setWorkerChatSessions((prev) => {
        const existing = prev[workerKey] || makeEmptyWorkerChatSession();
        return {
          ...prev,
          [workerKey]: {
            ...existing,
            sending: false,
            activeRun: null,
            loaded: existing.loaded,
            contextTokens: existing.contextTokens || null,
            messages: (existing.messages || []).filter((item) => item.id !== pendingId),
            error: getErrorMessage(err, 'Failed to send the Specialist message.'),
          },
        };
      });
      message.error('Specialist chat failed.');
    } finally {
      sendsInFlight.current.delete(workerKey);
    }
  }, [
    apiBaseUrl,
    clearWorkerChatPendingTimers,
    currentFolder,
    getAssignedTasksForWorker,
    getLatestScriptSnippetForWorker,
    getWorkerDisplayNameByScopeKey,
    pollSpecialistChatRun,
    resolveWorkerDbId,
    scheduleWorkerChatPendingUpdates,
  ]);

  const handleSendWorkerChatMessage = (draft = '') =>
    sendChatTurn(workerChatWorker, draft, workerChatAttachments, draftKey, currentPlanningChat);

  // A deliberate click/Enter is the only trigger. Never dispatch from a render,
  // effect, late history response or the current Tool Calls selection.
  const sendWorkspaceMessage = (worker: WorkerScopeRef, text: string) => {
    const key = chatDraftKey(currentFolder, worker.scopeKey);
    if (!text.trim() || !currentFolder || workerChatVisible || sendsInFlight.current.has(worker.scopeKey)) return false;
    planningOpenRequest.current += 1;
    setPlanningChat(null);
    setFileDraft(undefined);
    onSelectWorkerScope(worker.scopeKey);
    setWorkerChatWorker(worker);
    setWorkerChatVisible(true);
    if (hasDraftAttachments(key) || sessionsRef.current[worker.scopeKey]?.sending) return false;
    void sendChatTurn(worker, text, [], key, null);
    return true;
  };

  const handleStopWorkerChatReply = useCallback(async () => {
    if (!workerChatWorker || !currentFolder) return;
    const workerRef = workerChatWorker;
    const workerKey = workerRef.scopeKey;
    const session = workerChatSessions[workerKey];
    const activeRun = session?.activeRun;
    if (!activeRun?.runId) return;
    setWorkerChatSessions((prev) => ({
      ...prev,
      [workerKey]: {
        ...(prev[workerKey] || makeEmptyWorkerChatSession()),
        activeRun: { ...activeRun, status: 'aborting' },
      },
    }));
    try {
      const res = await fetch(
        `${apiBaseUrl}/api/worker/chat/runs/${encodeURIComponent(activeRun.runId)}/abort`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            folder: currentFolder,
            worker_type: workerRef.workerType,
            worker_name: workerRef.workerName,
            worker_id: workerRef.workerId,
            roster_entry_id: workerRef.rosterEntryId,
            reason: 'User stopped the current Specialist reply.',
          }),
        },
      );
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Unable to stop reply (${res.status})`);
      }
      applySpecialistChatRunSnapshot(
        workerRef,
        workerKey,
        activeRun.pendingMessageId,
        payload?.data?.run || {},
      );
    } catch (error) {
      setWorkerChatSessions((prev) => ({
        ...prev,
        [workerKey]: {
          ...(prev[workerKey] || makeEmptyWorkerChatSession()),
          error: getErrorMessage(error, 'Unable to stop the current Specialist reply.'),
        },
      }));
      message.error('Unable to stop the Specialist reply.');
    }
  }, [
    apiBaseUrl,
    applySpecialistChatRunSnapshot,
    currentFolder,
    workerChatSessions,
    workerChatWorker,
  ]);

  const handleConfirmExecutionAction = useCallback(async (
    action: ExecutionSessionAction,
    executionSessionId: string,
  ) => {
    if (!currentFolder || !action?.action_id || !executionSessionId) return;
    let workerRef: WorkerScopeRef | null = null;
    try {
      const verified = await verifyMapCoreStart(apiBaseUrl, currentFolder, action);
      const res = await fetch(`${apiBaseUrl}/api/worker/execution-session/actions/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          execution_session_id: executionSessionId,
          action_id: action.action_id,
          expected_action_version: action.version,
          expected_action_hash: action.action_hash || undefined,
          approval_hash: verified?.approvalHash,
          // The selections are part of the approval hash; confirm must repeat them exactly.
          ...(verified?.selection || {}),
          expected_notebook_hash: action.staged_notebook?.hash || action.proposal?.staged_notebook?.hash || undefined,
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || ![200, 202].includes(Number(payload?.code || 0))) {
        throw new Error(payload?.msg || `Unable to start action (${res.status})`);
      }
      const executionSession = payload?.data?.execution_session;
      workerRef = executionSessionWorkerIdentity(null, executionSession);
      if (executionSession && workerRef) {
        applyWorkerExecutionSessionDetails(workerRef, executionSession);
      }
      window.dispatchEvent(new CustomEvent('task-bundle-updated'));
      if (Number(payload?.code || 0) === 202) {
        message.success("Task approved. Waiting for an available runtime slot.");
      } else {
        message.success("Task approved. The Specialist is starting the Tool Call loop.");
      }
      if (verified?.notice) message.warning(verified.notice, 12);
    } catch (err: unknown) {
      const errorText = getErrorMessage(err, 'Unable to start this Specialist action.');
      if (workerRef) {
        setWorkerChatSessions((prev) => ({
          ...prev,
          [workerRef.scopeKey]: {
            ...(prev[workerRef.scopeKey] || makeEmptyWorkerChatSession()),
            error: errorText,
          },
        }));
      }
      message.error(errorText);
      throw err;
    }
  }, [apiBaseUrl, applyWorkerExecutionSessionDetails, currentFolder, workerChatWorker]);

  const handleCancelExecutionAction = useCallback(async (
    action: ExecutionSessionAction,
    executionSessionId: string,
  ) => {
    if (!currentFolder || !action?.action_id || !executionSessionId) return;
    const workerRef = workerChatWorker;
    const updateOnly = !!action.task_root_dir && !!action.execution_run_id && (action.attempt_no || 1) > 1;
    try {
      if (updateOnly) {
        const result = await deleteTaskRun(apiBaseUrl, currentFolder, action, action.execution_run_id!);
        if (!result) return;
        if (result.execution_session && workerRef) applyWorkerExecutionSessionDetails(workerRef, result.execution_session);
        window.dispatchEvent(new CustomEvent('task-bundle-updated'));
        message.success("Update version deleted");
        return;
      }
      const res = await fetch(`${apiBaseUrl}/api/worker/execution-session/actions/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          execution_session_id: executionSessionId,
          action_id: action.action_id,
          expected_action_version: action.version,
          cancel_scope: 'task',
          reason: "The user cancelled this unexecuted action from the task card.",
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Unable to cancel action (${res.status})`);
      }
      const executionSession = payload?.data?.execution_session;
      if (executionSession && workerRef) {
        applyWorkerExecutionSessionDetails(workerRef, executionSession);
      }
        window.dispatchEvent(new CustomEvent('task-bundle-updated'));
        message.success("Task cancelled. Audit records retained.");
    } catch (err: unknown) {
      const errorText = getErrorMessage(err, 'Unable to cancel this Specialist action.');
      if (workerRef) {
        setWorkerChatSessions((prev) => ({
          ...prev,
          [workerRef.scopeKey]: {
            ...(prev[workerRef.scopeKey] || makeEmptyWorkerChatSession()),
            error: errorText,
          },
        }));
      }
      message.error(errorText);
    }
  }, [apiBaseUrl, applyWorkerExecutionSessionDetails, currentFolder, workerChatWorker]);

  const handleStopExecutionAction = useCallback(async (
    action: ExecutionSessionAction,
    executionSessionId: string,
  ) => {
    if (!currentFolder || !action?.action_id || !executionSessionId) return;
    const workerRef = workerChatWorker;
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/execution-session/actions/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          execution_session_id: executionSessionId,
          action_id: action.action_id,
          expected_action_version: action.version,
          reason: "The user stopped this execution action from the task card.",
          execution_run_id: action.execution_run_id,
          expected_control_version: action.control_version,
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Unable to stop action (${res.status})`);
      }
      const executionSession = payload?.data?.execution_session;
      if (executionSession && workerRef) {
        applyWorkerExecutionSessionDetails(workerRef, executionSession);
      }
      message.success(action.authority === 'mapcore' ? 'Stop requested. Waiting for verified process exit.' : "Task stopped. Existing outputs retained and runtime slot released.");
    } catch (err: unknown) {
      const errorText = getErrorMessage(err, 'Unable to stop this Specialist action.');
      if (workerRef) {
        setWorkerChatSessions((prev) => ({
          ...prev,
          [workerRef.scopeKey]: {
            ...(prev[workerRef.scopeKey] || makeEmptyWorkerChatSession()),
            error: errorText,
          },
        }));
      }
      message.error(errorText);
    }
  }, [apiBaseUrl, applyWorkerExecutionSessionDetails, currentFolder, workerChatWorker]);

  const setExecutionActionPause = useCallback(async (
    action: ExecutionSessionAction,
    executionSessionId: string,
    paused: boolean,
  ) => {
    if (!currentFolder || !action?.action_id || !executionSessionId) return;
    const workerRef = workerChatWorker;
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/execution-session/actions/${paused ? 'pause' : 'resume'}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          execution_session_id: executionSessionId,
          action_id: action.action_id,
          expected_action_version: action.version,
          execution_run_id: action.execution_run_id,
          expected_control_version: action.control_version,
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Unable to ${paused ? 'pause' : 'resume'} action (${res.status})`);
      }
      const executionSession = payload?.data?.execution_session;
      if (executionSession && workerRef) applyWorkerExecutionSessionDetails(workerRef, executionSession);
      message.success(paused ? 'Pause requested. Waiting for a safe Tool Call boundary.' : 'Tool Call loop resumed.');
    } catch (err: unknown) {
      message.error(getErrorMessage(err, `Unable to ${paused ? 'pause' : 'resume'} this Tool Call loop.`));
    }
  }, [apiBaseUrl, applyWorkerExecutionSessionDetails, currentFolder, workerChatWorker]);

  const handlePauseExecutionAction = useCallback(
    (action: ExecutionSessionAction, executionSessionId: string) => setExecutionActionPause(action, executionSessionId, true),
    [setExecutionActionPause],
  );

  const handleResumeExecutionAction = useCallback(
    (action: ExecutionSessionAction, executionSessionId: string) => setExecutionActionPause(action, executionSessionId, false),
    [setExecutionActionPause],
  );

  const appendWorkerRuntimeChatMessage = useCallback((workerRef: WorkerScopeRef | null, payload: any) => {
    const event = summarizeWorkerRuntimeChatEvent(payload);
    const workerScopeKey = workerRef?.scopeKey || buildWorkerScopeKey({ workerType: payload?.worker_type });
    if (!workerScopeKey) return;

    const executionSessionSummary =
      payload?.data?.execution_session ||
      payload?.execution_session ||
      payload?.extra?.execution_session ||
      null;

    if (event) {
      setWorkerChatSessions((prev) => {
        const existing = prev[workerScopeKey];
        const activeScopeKey = workerChatWorkerRef.current?.scopeKey || '';
        if (!existing && activeScopeKey !== workerScopeKey) return prev;

        const session = existing || makeEmptyWorkerChatSession();
        const messages = Array.isArray(session.messages) ? [...session.messages] : [];
        const last = messages.length > 0 ? messages[messages.length - 1] : null;
        const nextMessage: WorkerChatMessage = {
          id: `runtime_${workerScopeKey}_${event.stage}_${Date.now()}`,
          role: 'worker',
          content: event.content,
          timestamp: Date.now(),
          messageType: event.messageType || 'runtime',
          runtimeStage: event.stage,
        };

        if (event.dedupe !== false && last && last.messageType === 'runtime' && (event.messageType || 'runtime') === 'runtime' && last.runtimeStage === event.stage) {
          if (String(last.content || '') === event.content) {
            return prev;
          }
          messages[messages.length - 1] = {
            ...last,
            content: event.content,
            timestamp: Date.now(),
          };
        } else {
          messages.push(nextMessage);
        }

        return {
          ...prev,
          [workerScopeKey]: {
            ...session,
            messages,
          },
        };
      });
    }

    if (executionSessionSummary) {
      appendWorkerIncrementalTurnMessage(workerRef || {
        scopeKey: workerScopeKey,
        workerType: String(payload?.worker_type || '').trim(),
        workerId: Number(payload?.worker_id || 0) || undefined,
        rosterEntryId: String(payload?.roster_entry_id || '').trim() || undefined,
        workerName: String(payload?.worker_name || '').trim() || undefined,
      }, executionSessionSummary);
    }
  }, [appendWorkerIncrementalTurnMessage, buildWorkerScopeKey]);

  return {
    workerDraftScope,
    hasDraftAttachments,
    sendWorkspaceMessage,
    workerChatPlanContext: currentPlanningChat?.context || null,
    workerChatDraft: currentPlanningChat?.draft || (fileDraft?.scope === workerChatWorker?.scopeKey && fileDraft?.folder === currentFolder ? fileDraft : undefined),
    clearWorkerChatPlanContext: () => setPlanningChat(null),
    workerChatVisible,
    workerChatWorker,
    workerChatAttachments,
    workerChatAttachmentUploading,
    workerChatSessions,
    setWorkerChatVisible,
    setWorkerChatWorker,
    setWorkerChatSessions,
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
  };
}
