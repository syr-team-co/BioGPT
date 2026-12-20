import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Space, Tag, Tooltip } from 'antd';
import {
  CaretRightOutlined,
  CompressOutlined,
  ExpandOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import type {
  ExecutionActionToolCall,
  ExecutionSessionAction,
  ExecutionLog,
  ExecutionSessionDetails,
  ExecutionSessionSummary,
  ReactCell,
} from '../BioLabTypes';
import { toolLoopStatusTag } from '../TaskLifecycleUtils';
import { reconcileExecutionActionSnapshots } from '../BioLabRuntimeUtils';
import { continuationToolCalls, loadContinuationRuns } from '../TaskContinuationUtils';
import { taskBundleRequest } from './TaskRunToolbar';

export interface ConsoleTerminalProps {
  apiBaseUrl?: string;
  projectPath?: string;
  logs: ExecutionLog[];
  cells?: ReactCell[];
  title: string;
  executionSession?: ExecutionSessionSummary | null;
  executionSessionDetails?: ExecutionSessionDetails | null;
  /** Explicit card inspection, including repeated clicks on the same Run. */
  toolCallsSelectionRequest?: number;
  sessionAction?: string;
  onRefreshSession?: () => void;
  onPauseAction?: () => void;
  onResumeAction?: () => void;
  onStopAction?: () => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
}

const isNoisyExecutionSessionLog = (log: ExecutionLog) => {
  const logType = String(log?.type || '').trim().toLowerCase();
  const eventType = String((log as any)?.event_type || (log as any)?.data?.event_type || '').trim().toLowerCase();
  if (logType === 'task_deleted' || eventType === 'task_deleted') return true;
  const content = String(log?.content || '').trim();
  if (!content.startsWith('[Execution Session]')) return false;
  return (
    /\|\s*status=/.test(content) ||
    content.includes('Planned steps:') ||
    content.includes('Plan state updated:') ||
    content.includes('Active planned step') ||
    content.includes('Next incremental step') ||
    content.includes('Resuming from planned step') ||
    content.includes('Restoring checkpoint before resuming step') ||
    content.includes('Checkpoint restored.')
  );
};

const getKernelStatusTag = (summary?: ExecutionSessionSummary | null, action?: ExecutionSessionAction | null) => {
  if (!summary) return null;
  const status = String(summary.status || '').trim().toLowerCase();
  const alive = summary.server?.alive;
  const pid = summary.server?.pid;
  const backend = String(summary.kernel_backend || summary.server?.backend || '').trim().toLowerCase();
  const runtimeMode = String(summary.runtime_mode || '').trim().toLowerCase();
  const kernelName = String(summary.kernel_name || '').trim();
  const isSnapshot = backend === 'rscript_snapshot' || runtimeMode === 'rscript_snapshot';

  if (String(summary.language || '').trim().toLowerCase() === 'tool' || action?.execution_mode === 'tool_loop') {
    return toolLoopStatusTag(action || summary.current_action, status);
  }

  if (isSnapshot) return { color: 'orange', label: 'Kernel: Rscript snapshot' };
  if (status === 'running') return { color: 'processing', label: 'Kernel: running' };
  if (alive === true || pid) return { color: 'success', label: `Kernel: idle${kernelName ? ` (${kernelName})` : ''}` };
  if (alive === false) return { color: 'error', label: 'Kernel: stopped' };
  return { color: 'default', label: 'Kernel: auto-start' };
};

export const ConsoleTerminal = ({
  apiBaseUrl = '',
  projectPath = '',
  logs,
  cells,
  title,
  executionSession,
  executionSessionDetails,
  toolCallsSelectionRequest = 0,
  sessionAction,
  onRefreshSession,
  onPauseAction,
  onResumeAction,
  onStopAction,
}: ConsoleTerminalProps) => {
  const [fullscreen, setFullscreen] = useState(false);
  const [collapsedCells, setCollapsedCells] = useState<Set<string>>(new Set());
  const touchedCellKeysRef = useRef<Set<string>>(new Set());
  const isSessionBusy = !!sessionAction;
  const selectedAction = useMemo(() => reconcileExecutionActionSnapshots(
    executionSession?.current_action,
    executionSessionDetails?.current_action?.action_id === executionSession?.current_action?.action_id
      || !executionSession?.current_action ? executionSessionDetails?.current_action : null,
  ), [executionSession?.current_action, executionSessionDetails?.current_action]);
  const kernelStatusTag = getKernelStatusTag(executionSession || executionSessionDetails, selectedAction);
  const isToolLoopSession = String(executionSession?.language || '').trim().toLowerCase() === 'tool'
    || selectedAction?.execution_mode === 'tool_loop';
  useEffect(() => {
    if (toolCallsSelectionRequest > 0) {
      setFullscreen(false);
    }
  }, [toolCallsSelectionRequest]);
  useEffect(() => {
    if (!fullscreen) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setFullscreen(false);
    };
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [fullscreen]);
  const hasSessionControls = !!onRefreshSession;
  const [historyRun, setHistoryRun] = useState<ExecutionSessionAction | null>(null);
  const [continuation, setContinuation] = useState<{ key: string; runs: ExecutionSessionAction[]; error?: string }>({ key: '', runs: [] });
  const [historyRetry, setHistoryRetry] = useState(0);
  const continuationKey = JSON.stringify([apiBaseUrl, projectPath, selectedAction?.action_id,
    selectedAction?.execution_run_id, selectedAction?.execution_intent, selectedAction?.base_execution_run_id]);
  useEffect(() => {
    let cancelled = false;
    if (!selectedAction || selectedAction.execution_intent !== 'resume' || !projectPath) {
      setContinuation({ key: continuationKey, runs: [] });
      return;
    }
    // Fetch frozen receipts only when the selected run changes, not on live polling.
    void loadContinuationRuns(selectedAction, id => taskBundleRequest(apiBaseUrl, projectPath,
      `/${encodeURIComponent(selectedAction.action_id)}/runs/${encodeURIComponent(id)}`))
      .then(runs => { if (!cancelled) setContinuation({ key: continuationKey, runs }); })
      .catch(error => { if (!cancelled) setContinuation({ key: continuationKey, runs: [], error: String(error) }); });
    return () => { cancelled = true; };
  }, [continuationKey, historyRetry]);
  useEffect(() => {
    setHistoryRun(null);
    const change = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail?.actionId === selectedAction?.action_id && (!projectPath || detail.projectPath === projectPath)) setHistoryRun(detail.run || null);
    };
    window.addEventListener('task-run-selected', change);
    return () => window.removeEventListener('task-run-selected', change);
  }, [projectPath, selectedAction?.action_id, selectedAction?.execution_run_id]);
  const visibleLogs = useMemo(() => {
    const rows = Array.isArray(logs) ? logs : [];
    return rows.filter((row) => {
      if (isNoisyExecutionSessionLog(row)) return false;
      if (!isToolLoopSession) return true;
      return ![
        'tool_call_started',
        'tool_call_completed',
        'tool_call_failed',
        'stdout',
        'stream_chunk',
        'code',
      ].includes(String(row?.type || '').trim().toLowerCase());
    });
  }, [isToolLoopSession, logs]);
  // Keep model connection/failure feedback without a separate Events view.
  // Historical receipts must not show the current Run's live diagnostic.
  const latestLog = historyRun ? null : [...visibleLogs].reverse().find((log) => (
    String(log.content || '').trim() && log.type !== 'stream_chunk'
  ));

  const toolCalls = useMemo<Array<ExecutionActionToolCall & { runLabel?: string }>>(() => {
    if (historyRun) return continuationToolCalls(historyRun);
    const persisted = selectedAction ? continuationToolCalls(selectedAction,
      continuation.key === continuationKey ? continuation.runs : []) : [];
    if (persisted.length > 0 || isToolLoopSession) return persisted;
    return (Array.isArray(cells) ? cells : []).map((cell) => ({
      call_id: `${cell.filename || 'legacy'}:${cell.turnNumber}`,
      sequence: cell.turnNumber,
      tool: 'legacy_notebook_cell',
      args: cell.code ? { command: cell.code } : {},
      decision_summary: cell.thought,
      status: cell.status === 'success' ? 'completed' : cell.status,
      exit_code: cell.status === 'error' ? 1 : 0,
      result: [cell.stdout, cell.stderr, cell.error, cell.traceback].filter(Boolean).join('\n'),
    }));
  }, [cells, selectedAction, isToolLoopSession, historyRun, continuation, continuationKey]);
  const displayedRun = historyRun || selectedAction;
  const recordedCount = Math.max(toolCalls.length, Number(displayedRun?.tool_call_count) || 0);

  const getToolCallKey = (call: ExecutionActionToolCall) => `${call.call_id || 'call'}:${call.sequence}`;
  const getCellKey = (cell: ReactCell) => `${cell.filename || 'call'}:${cell.turnNumber}`;
  const toolCallCells = useMemo<ReactCell[]>(() => toolCalls.map((call) => {
    const command = typeof call.args?.command === 'string'
      ? call.args.command
      : JSON.stringify(call.args || {}, null, 2);
    const failed = String(call.status || '').toLowerCase() === 'failed'
      || (call.exit_code != null && Number(call.exit_code) !== 0);
    return {
      turnNumber: call.sequence,
      title: `${call.runLabel ? call.runLabel + ' · ' : ''}Tool Call ${call.sequence} · ${call.tool}${call.skill_read ? ` · Skill read:${call.skill_read.display_name || call.skill_read.skill_id}` : ''}`,
      thought: call.decision_summary || '',
      code: command,
      filename: call.call_id,
      stdout: failed ? '' : String(call.result || ''),
      stderr: '',
      error: failed ? String(call.result || `Tool exited with code ${call.exit_code}`) : '',
      traceback: '',
      status: String(call.status || '').toLowerCase() === 'running'
        ? 'running'
        : (failed ? 'error' : 'success'),
    };
  }), [toolCalls]);

  useEffect(() => {
    if (toolCalls.length === 0) {
      setCollapsedCells(new Set());
      touchedCellKeysRef.current = new Set();
      return;
    }
    setCollapsedCells((prev) => {
      const validKeys = new Set(toolCalls.map(getToolCallKey));
      const next = new Set([...prev].filter((key) => validKeys.has(key)));
      for (const call of toolCalls) {
        const key = getToolCallKey(call);
        if (!touchedCellKeysRef.current.has(key)) {
          next.add(key);
        }
      }
      touchedCellKeysRef.current = new Set(
        [...touchedCellKeysRef.current].filter((key) => validKeys.has(key)),
      );
      return next;
    });
  }, [toolCalls]);

  const renderToolCallsView = (isFullscreen = false) => {
    const safeCells = toolCallCells;
    const loadingHistory = !historyRun && selectedAction?.execution_intent === 'resume'
      && projectPath && continuation.key !== continuationKey;
    const historyError = !historyRun && continuation.key === continuationKey ? continuation.error : '';
    const historyNotice = loadingHistory ? <div role="status">Loading previous Tool Calls…</div>
      : historyError ? <div role="alert" style={{ color: '#b45309' }}>Previous records could not be loaded:{historyError}
        <Button type="link" size="small" onClick={() => setHistoryRetry(n => n + 1)}>Retry</Button></div> : null;
    if (safeCells.length === 0) {
      const state = displayedRun?.status;
      let notice = 'After approval, Specialist Tool Calls, actual results, and decision summaries will appear here.';
      if (recordedCount > 0) {
        notice = 'Tool Calls were recorded but their details have not loaded yet.';
        if (!historyRun && onRefreshSession) notice += ' If this persists, select Refresh.';
      } else if (state === 'paused' || displayedRun?.pause_state === 'paused') {
        notice = 'Paused before the first Tool Call.';
      } else if (state === 'running') {
        notice = 'Waiting for the first Tool Call. Input checks and the first model response can take a while.';
      } else if (state === 'confirmed' || state === 'queued' || state === 'queued_resources') {
        notice = 'Waiting for execution to start.';
      } else if (displayedRun && state !== 'awaiting_confirmation') {
        notice = 'No Tool Calls recorded for this run.';
      }
      return (
        <div style={{ color: '#64748b', textAlign: 'center', padding: 24, fontSize: 13 }}>
          {historyNotice || <span role="status">{notice}</span>}
        </div>
      );
    }
    const notebookContainerStyle: React.CSSProperties = isFullscreen
      ? {
        // The outer fullscreen wrapper is overflow:hidden; this is the scroller.
        flex: 1,
        minHeight: 0,
        overflowY: 'auto',
        overflowX: 'hidden',
        overscrollBehaviorY: 'contain',
        paddingRight: 8,
      }
      : {
        height: '100%',
        minHeight: 0,
        flex: 1,
        overflowY: 'auto',
        overflowX: 'hidden',
        paddingRight: 4,
      };

    const codeBlockStyle: React.CSSProperties = {
      margin: 0,
      padding: '10px 12px',
      background: '#0f172a',
      color: '#e2e8f0',
      fontFamily: 'Consolas, Monaco, monospace',
      fontSize: 12,
      lineHeight: 1.55,
      whiteSpace: 'pre-wrap',
      wordBreak: 'break-word',
      overflowX: 'auto',
      overflowY: 'visible',
      maxHeight: 'none',
    };

    const outputBlockStyle: React.CSSProperties = {
      margin: 0,
      fontSize: 12,
      lineHeight: 1.55,
      whiteSpace: 'pre-wrap',
      wordBreak: 'break-word',
      overflowX: 'auto',
      overflowY: 'visible',
      maxHeight: 'none',
    };

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, ...notebookContainerStyle }}>
        {historyNotice}
        {safeCells.map((cell) => {
          const cellKey = getCellKey(cell);
          const isCellCollapsed = collapsedCells.has(cellKey);
          const toggleCell = () => setCollapsedCells(prev => {
            touchedCellKeysRef.current.add(cellKey);
            const next = new Set(prev);
            next.has(cellKey) ? next.delete(cellKey) : next.add(cellKey);
            return next;
          });
          return (
            <div key={cellKey} style={{ border: '1px solid #e2e8f0', borderRadius: 9, overflow: 'visible', background: '#ffffff' }}>
              {/* Cell header */}
              <div
                style={{ background: '#f8fafc', padding: '4px 8px', display: 'flex',
                  alignItems: 'center', gap: 6, borderBottom: isCellCollapsed ? 'none' : '1px solid #e2e8f0',
                  cursor: 'pointer', userSelect: 'none' }}
                data-bio-help="canvas.turn"
                onClick={toggleCell}
              >
                <CaretRightOutlined style={{ fontSize: 10, color: '#94a3b8', transform: isCellCollapsed ? 'rotate(0deg)' : 'rotate(90deg)', transition: 'transform 0.15s' }} />
                <Tag color={cell.status === 'error' ? 'error' : cell.status === 'running' ? 'processing' : 'cyan'} style={{ marginInlineEnd: 0 }}>
                  [{cell.turnNumber}]
                </Tag>
                <span style={{ fontWeight: 600, fontSize: 12 }}>{cell.title || `Turn ${cell.turnNumber}`}</span>
                <span style={{ marginLeft: 'auto', fontSize: 11, color: '#94a3b8' }}>{cell.filename}</span>
              </div>
              {!isCellCollapsed && (
                <>
                  {/* Thought */}
                  {cell.thought && (
                    <div style={{ padding: '5px 10px', background: '#fafaf9',
                      borderBottom: '1px solid #f1f5f9', fontSize: 11, color: '#64748b',
                      fontStyle: 'italic', whiteSpace: 'pre-wrap' }}>
                      💭 {cell.thought}
                    </div>
                  )}
                  {/* Code input */}
                  {cell.code && (
                    <pre style={codeBlockStyle}>
                      {cell.code}
                    </pre>
                  )}
                  {/* Output */}
                  {(cell.stdout || cell.stderr || cell.error) && (
                    <div style={{ padding: '6px 10px', background: '#fff', borderTop: '1px solid #f1f5f9' }}>
                      {cell.stdout && (
                        <pre style={{ ...outputBlockStyle, color: '#334155' }}>{cell.stdout}</pre>
                      )}
                      {cell.stderr && (
                        <pre style={{ ...outputBlockStyle, margin: '6px 0 0', color: '#9a3412' }}>{cell.stderr}</pre>
                      )}
                      {cell.error && (
                        <pre style={{ ...outputBlockStyle, margin: '6px 0 0', color: '#be123c', fontWeight: 600 }}>{cell.error}</pre>
                      )}
                    </div>
                  )}
                  {/* Running indicator */}
                  {cell.status === 'running' && !cell.stdout && !cell.error && !cell.code && (
                    <div style={{ padding: '6px 10px', color: '#7c3aed', fontSize: 12 }}>
                      <SyncOutlined spin /> Generating code...
                    </div>
                  )}
                  {cell.status === 'running' && !cell.stdout && !cell.error && cell.code && (
                    <div style={{ padding: '6px 10px', color: '#2563eb', fontSize: 12 }}>
                      <SyncOutlined spin /> Executing...
                    </div>
                  )}
                </>
              )}
            </div>
          );
        })}
      </div>
    );
  };

  const toolbar = (
    <div className="tool-calls-toolbar">
      {title ? <Tag color="default" style={{ marginInlineEnd: 0 }}>{title}</Tag> : null}
      {kernelStatusTag ? (
        <Tag color={kernelStatusTag.color} style={{ marginInlineEnd: 0 }}>{kernelStatusTag.label}</Tag>
      ) : null}
      {hasSessionControls ? (
        <Space size={4} wrap>
          <Tooltip title={!onRefreshSession ? 'No Action Session is available.' : isSessionBusy ? 'Action Session refresh is in progress.' : 'Refresh Action and Tool Call state.'}>
            <span>
              <Button size="small" icon={<SyncOutlined spin={sessionAction === 'refresh'} />} onClick={onRefreshSession} disabled={isSessionBusy || !onRefreshSession}>
                Refresh
              </Button>
            </span>
          </Tooltip>
        </Space>
      ) : null}
      <span style={{ color: '#64748b', fontSize: 12 }}>
        {recordedCount} {recordedCount === 1 ? 'call' : 'calls'}
      </span>
      <Button size="small" icon={<ExpandOutlined />} aria-label="Expand Tool Calls"
        data-bio-help="canvas.expandLogs" onClick={() => setFullscreen(true)} />
    </div>
  );

  const diagnostic = latestLog ? (
    <details className="tool-calls-diagnostic" data-testid="tool-calls-diagnostic"
      role={['error', 'stderr'].includes(latestLog.type) ? 'alert' : 'status'}>
      <summary title={String(latestLog.content || '')}>
        {['error', 'stderr'].includes(latestLog.type) ? 'Error: ' : ''}{latestLog.content}
      </summary>
      <pre>{latestLog.content}</pre>
    </details>
  ) : null;

  return (
    <div className="console-container" data-testid="tool-calls-panel" style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div className="console-body" style={{ flex: 1, minHeight: 0, background: '#f8fafc', color: '#334155', padding: '12px', fontFamily: 'Consolas, "Courier New", monospace', fontSize: 12, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
          {toolbar}
          {diagnostic}
          {renderToolCallsView()}
          {/* Fullscreen overlay */}
          {fullscreen && (
            <div style={{
              position: 'fixed', inset: 0, zIndex: 9000,
              background: '#f8fafc', display: 'flex', flexDirection: 'column',
            }}>
              <div style={{
                flexShrink: 0, height: 40, display: 'flex', alignItems: 'center',
                padding: '0 16px', background: '#fff', borderBottom: '1px solid #e2e8f0',
                gap: 8,
              }}>
                <span style={{ fontWeight: 600, fontSize: 13 }}>
                  Tool Calls
                </span>
                <span style={{ flex: 1 }} />
                <Button
                  size="small"
                  icon={<CompressOutlined />}
                  onClick={() => setFullscreen(false)}
                >
                  Exit Fullscreen
                </Button>
              </div>
              <div style={{ flex: 1, minHeight: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column', padding: 12 }}>
                {diagnostic}
                {renderToolCallsView(true)}
              </div>
            </div>
          )}
        </div>
    </div>
  );
};

export default ConsoleTerminal;
