import React, { useEffect, useRef, useState } from 'react';
import { Button, Dropdown, Modal, Select, Space, message } from 'antd';
import { MoreOutlined, PauseOutlined, PlayCircleOutlined } from '@ant-design/icons';
import type { ExecutionSessionAction } from '../BioLabTypes';
import { normalizeExecutionSessionAction } from '../BioLabRuntimeUtils';
import { taskUpdateView, taskProposalReview, taskProposalLabel, type TaskProposalReceipt } from '../TaskUpdateUtils';
import { useTaskUpdate } from './TaskUpdatesProvider';
import { TASK_FILES_API } from '../../../apis/taskFiles';
import { taskPauseLabel } from '../TaskLifecycleUtils';
import { TASK_PLANNING_CHAT_EVENT } from '../TaskPlanningChatUtils';
import { TaskPlanPreview } from './TaskPhaseContent';
import { startPreparedTask } from '../TaskContinuationUtils';
import { canRejectTaskPlan, taskCardState, taskVersionRecords } from '../TaskCardPresentation';
import TaskPlanEditor from './TaskPlanEditor';

export const taskBundleChanged = (detail?: TaskProposalReceipt) => window.dispatchEvent(new CustomEvent('task-bundle-updated', { detail }));

export function TaskProposalReviewButton({ status, runId, error, onReview, card = false }: {
  status?: string; runId?: string; error?: string; onReview: (runId?: string) => void; card?: boolean;
}) {
  if ((!runId && !status) || ['applied', 'discarded', 'cancelled', 'aborted'].includes(status || '')) return null;
  const label = taskProposalLabel(status);
  return <div style={{ minWidth: 0, maxWidth: '100%', width: card ? '100%' : undefined, boxSizing: 'border-box' }}>
    <Button className="nodrag nopan" size="small" type={card ? 'default' : 'link'} block={card}
      style={{ maxWidth: '100%', minWidth: 0, height: 'auto', minHeight: 24, whiteSpace: 'normal', overflowWrap: 'anywhere' }}
      title={`Review changes: ${label}`}
      data-planning-run-id={runId} onClick={event => { event.stopPropagation(); onReview(runId); }}>
      Review changes
    </Button>
    <div style={{ color: '#64748b', fontSize: 11, lineHeight: 1.4, marginTop: 3, overflowWrap: 'anywhere' }}>{label}</div>
    {error ? <div role="status" style={{ color: '#b45309', fontSize: 12, overflowWrap: 'anywhere' }}>{error}</div> : null}
  </div>;
}

export async function controlTaskExecution(api: string, project: string, sessionId: string | undefined,
  action: Pick<ExecutionSessionAction, 'action_id' | 'execution_run_id' | 'version' | 'control_version'>,
  operation: 'pause' | 'resume' | 'stop' | 'cancel-run' | 'release-paused' | 'withdraw') {
  if (!sessionId) throw new Error("Task session has not loaded. Please try again shortly.");
  const response = await fetch(`${api}/api/worker/execution-session/actions/${operation}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_path: project, execution_session_id: sessionId,
      action_id: action.action_id, execution_run_id: action.execution_run_id, expected_action_version: action.version,
      expected_control_version: action.control_version }),
  });
  const payload = await response.json();
  if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Unable to control task");
  taskBundleChanged();
}

export async function deleteTaskRun(api: string, project: string, action: ExecutionSessionAction, runId: string) {
  const request = async (confirmationToken = '') => {
    const response = await fetch(`${api}${TASK_FILES_API}/${encodeURIComponent(action.action_id)}/runs/${encodeURIComponent(runId)}/delete`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_path: project, expected_action_version: action.version,
        expected_plan_version: action.draft_plan_version || action.plan_version || action.version,
        confirmation_token: confirmationToken }),
    });
    const payload = await response.json();
    if (response.status === 409 && payload.data?.needs_confirmation) return payload.data;
    if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Unable to delete version");
    return payload.data;
  };
  const result = await request();
  if (!result.needs_confirmation) return result;
  return new Promise<any | null>((resolve) => {
    Modal.confirm({
      title: "Delete this version and its results?",
      content: <div><p>This version will be removed and its output folder moved to trash:</p><div style={{ wordBreak: 'break-all' }}>{result.output_dir}</div>
        {result.referenced_by?.length > 0 && <p>Tasks using these results: {result.referenced_by.join(", ")}. Their inputs may become unavailable after deletion.</p>}</div>,
      okText: "Delete version", cancelText: "Keep", okButtonProps: { danger: true },
      onCancel: () => resolve(null),
      onOk: async () => {
        try {
          const deleted = await request(result.confirmation_token);
          if (deleted.needs_confirmation) throw new Error("Version contents changed. Close this dialog and try deleting again.");
          resolve(deleted);
        } catch (error) { message.error(String(error)); throw error; }
      },
    });
  });
}

export async function taskBundleRequest(api: string, project: string, path: string, method = 'GET', body: any = {}) {
  const controller = method === 'GET' ? new AbortController() : null;
  const timeout = controller ? window.setTimeout(() => controller.abort(), 20000) : null;
  try {
    const response = await fetch(`${api}${TASK_FILES_API}${path}${method === 'GET' ? `${path.includes('?') ? '&' : '?'}${new URLSearchParams({ project_path: project })}` : ''}`, {
      method,
      ...(controller ? { signal: controller.signal } : {}),
      ...(method !== 'GET' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, project_path: project }) } : {}),
    });
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Operation failed");
    return payload.data;
  } finally {
    if (timeout !== null) window.clearTimeout(timeout);
  }
}

export type TaskCardCommand = { type: import('../TaskResults').TaskTab | 'start' | 'modify' | 'edit-plan' | 'regenerate' | 'review-proposal' | 'checkpoint' | 'rerun' | 'delete' | 'discard-run' | 'discard-plan' | 'stop' | 'cancel-run' | 'withdraw';
  actionId?: string; planningRunId?: string; token: number; consumed: () => void };

export default function TaskRunToolbar({ action, apiBaseUrl, projectPath, executionSessionId, onSelect, onRun, command, startDisabled = false, startLoading = false }: {
  action: ExecutionSessionAction; apiBaseUrl: string; projectPath: string; executionSessionId?: string;
  onSelect: (run: ExecutionSessionAction | null) => void;
  onRun?: (action: ExecutionSessionAction) => Promise<void>;
  command?: TaskCardCommand;
  startDisabled?: boolean;
  startLoading?: boolean;
}) {
  const [selected, setSelected] = useState('current');
  const [mutating, setBusy] = useState(false);
  const [selecting, setSelecting] = useState(false);
  const busy = mutating || selecting;
  const [error, setError] = useState('');
  const [planningOpen, setPlanningOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [operation, setOperation] = useState<'modify' | 'regenerate'>('modify');
  const [draftRunId, setDraftRunId] = useState('');
  const [planning, setPlanning] = useState<any>(null);
  const selectionRequest = useRef(0);
  const planningRequest = useRef(0);
  const handledCommand = useRef<number>();
  const preparingRef = useRef(false);
  const updateView = taskUpdateView(action, useTaskUpdate(action.action_id));
  const active = ['confirmed', 'queued_resources', 'queued', 'running', 'reviewing', 'paused', 'stopping'].includes(action.status);
  const paused = action.status === 'paused' || (active && action.pause_state === 'paused');
  const interrupted = ['cancelled', 'interrupted'].includes(action.status);
  const cancelling = !!action.cancel_requested;
  const pending = action.status === 'awaiting_confirmation';
  const historical = selected !== 'current';
  const history = taskVersionRecords(action);
  const phase = taskCardState(action).phase;
  const canRejectPlan = canRejectTaskPlan(action);
  const pauseLabel = taskPauseLabel(action);
  const base = '/' + encodeURIComponent(action.action_id);
  const req = (path = '', method = 'GET', body = {}) => taskBundleRequest(apiBaseUrl, projectPath, base + path, method, body);
  const control = (operation: 'pause' | 'resume' | 'stop' | 'cancel-run' | 'release-paused' | 'withdraw') =>
    controlTaskExecution(apiBaseUrl, projectPath, executionSessionId, action, operation);
  const publishSelection = (run: ExecutionSessionAction | null) => window.dispatchEvent(new CustomEvent('task-run-selected', {
    detail: { projectPath, actionId: action.action_id, currentExecutionRunId: action.execution_run_id, run },
  }));
  useEffect(() => {
    selectionRequest.current += 1;
    setSelecting(false);
    setSelected('current'); onSelect(null); publishSelection(null);
    return () => { selectionRequest.current += 1; publishSelection(null); };
  }, [projectPath, action.action_id, action.execution_run_id]);

  const selectRun = async (value: string) => {
    const request = ++selectionRequest.current;
    setSelecting(true);
    try {
      const archived = value === 'current' ? null : normalizeExecutionSessionAction(await req('/runs/' + encodeURIComponent(value)));
      if (request !== selectionRequest.current) return;
      setSelected(value); onSelect(archived); publishSelection(archived);
    } catch (e) { if (request === selectionRequest.current) message.error(String(e)); }
    finally { if (request === selectionRequest.current) setSelecting(false); }
  };

  const refreshDraft = async (id: string, request = ++planningRequest.current) => {
    setDraftRunId(id); setPlanning(null);
    try {
      const value = await req('/planning/' + encodeURIComponent(id));
      if (request !== planningRequest.current) return;
      setPlanning(value); setOperation(value.draft.operation);
    } catch (e) { if (request === planningRequest.current) throw e; }
  };
  useEffect(() => {
    planningRequest.current += 1;
    setPlanningOpen(false); setDraftRunId(''); setPlanning(null);
    setEditing(false);
    return () => { planningRequest.current += 1; };
  }, [projectPath, action.action_id]);
  useEffect(() => {
    if (planningOpen && updateView.planningRunId && updateView.planningRunId !== draftRunId) {
      setError('');
      void refreshDraft(updateView.planningRunId).catch(e => setError(String(e)));
    }
  }, [planningOpen, updateView.planningRunId]);
  useEffect(() => {
    if (!planningOpen || !draftRunId || !['queued', 'running'].includes(planning?.run?.status || 'queued')) return;
    let disposed = false, pending = false;
    const poll = async () => {
      if (pending) return;
      pending = true;
      try {
        const value = await req('/planning/' + encodeURIComponent(draftRunId));
        if (!disposed) setPlanning(value);
      } catch (e) { if (!disposed) setError(String(e)); }
      finally { pending = false; }
    };
    const timer = window.setInterval(poll, 1800);
    return () => { disposed = true; window.clearInterval(timer); };
  }, [planningOpen, draftRunId, planning?.run?.status, action.action_id, projectPath]);

  const openPlanning = (mode: 'modify' | 'regenerate') => {
    setPlanningOpen(false);
    window.dispatchEvent(new CustomEvent(TASK_PLANNING_CHAT_EVENT, {
      detail: { projectPath, actionId: action.action_id, operation: mode },
    }));
  };
  const reviewPlanning = async (requestedRunId?: string) => {
    const request = ++planningRequest.current;
    setError(''); setPlanning(null); setDraftRunId(''); setPlanningOpen(true);
    try {
      const runId = requestedRunId || updateView.planningRunId || (await req()).planning_run_id;
      if (request !== planningRequest.current) return;
      if (!runId) throw new Error("No revision draft is available. Discuss the change in Specialist Chat first.");
      await refreshDraft(runId, request);
    } catch (e) { if (request === planningRequest.current) setError(String(e)); }
  };
  const discardDraft = async () => {
    setBusy(true);
    try {
      if (draftRunId) await req('/planning/' + encodeURIComponent(draftRunId), 'DELETE');
      setDraftRunId(''); setPlanning(null); setPlanningOpen(false); taskBundleChanged();
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  };
  const applyDraft = async () => {
    setBusy(true); setError('');
    try {
      const details = await req('/planning/' + encodeURIComponent(draftRunId) + '/apply', 'POST');
      const next = normalizeExecutionSessionAction((details.actions || []).find((a: any) => a.action_id === action.action_id) || details.current_action);
      if (!next) throw new Error("No new plan was returned. Refresh the task card; execution has not started.");
      taskBundleChanged(); setPlanningOpen(false); setSelected('current'); onSelect(null);
      message.success("Revision adopted. Select Run when ready.");
    } catch (e) { setError(String(e)); message.error(String(e)); }
    finally { setBusy(false); }
  };

  const togglePause = async () => {
    setBusy(true);
    try {
      await control(paused ? 'resume' : 'pause');
      message.success(paused ? "Execution resumed" : "Pause requested. Model waiting will be cancelled; active code pauses after it finishes.");
    } catch (e) { message.error(String(e)); }
    finally { setBusy(false); }
  };
  const stopRun = async () => {
    setBusy(true);
    try {
      await control('stop');
      message.success("Stopping this run. The task, files, and Tool Call history are kept.");
    } catch (e) { message.error(String(e)); }
    finally { setBusy(false); }
  };
  const cancelRun = async () => {
    setBusy(true);
    try {
      await control('cancel-run');
      message.success('Cancelling this run. Its outputs move to recoverable trash after execution ends; the same Plan remains ready to Run.');
    } catch (e) { message.error(String(e)); }
    finally { setBusy(false); }
  };
  const discardVersionOrPlan = async (mode: 'results' | 'plan') => {
    setBusy(true);
    try {
      const preview = await req('/discard-' + mode + '-preview');
      Modal.confirm({ title: mode === 'results' ? 'Reject this version’s results?' : 'Reject this plan?',
        content: <div><p>{mode === 'results'
          ? `This version’s generated results will be withdrawn. ${preview.file_count} file(s) will move to recoverable trash; ${preview.restore_count} prior file(s) will be restored. The same v${preview.plan_version} Plan stays ready to Run.`
          : preview.task_withdrawn
            ? 'This plan has no retained results to return to. The task card will be withdrawn from the canvas. No files will be deleted.'
            : 'The current Task Plan will be withdrawn. Previous results stay unchanged.'}</p>
          <p>{mode === 'plan' && preview.fallback_version ? `The card will show the latest retained result: v${preview.fallback_version}.` : ''} Audit and execution evidence are retained.</p></div>,
        okText: mode === 'results' ? 'Reject results' : 'Reject plan', cancelText: 'Keep', okButtonProps: { danger: true },
        onOk: async () => {
          await req('/discard-' + mode, 'POST', { approval_hash: preview.approval_hash });
          await selectRun('current'); taskBundleChanged();
          message.success(mode === 'results' ? 'Results rejected. Same Plan ready to Run.'
            : preview.task_withdrawn ? 'Plan rejected. Task card withdrawn.' : 'Plan rejected. Previous record selected.');
        },
      });
    } catch (e) { message.error(String(e)); }
    finally { setBusy(false); }
  };
  const prepareAgain = async (resume: boolean) => {
    if (preparingRef.current) return;
    preparingRef.current = true;
    setBusy(true);
    try {
      if (!onRun) throw new Error("Task launch is not ready. Please try again shortly.");
      if (paused) await control('release-paused');
      const state = await req();
      const details = await req('/prepare', 'POST', {
        expected_plan_version: state.plan_version, expected_action_version: action.version,
        execution_run_id: action.execution_run_id, execution_intent: resume ? 'resume' : 'rerun',
        ...(resume ? { resume_from_execution_run_id: action.execution_run_id } : {}),
      });
      taskBundleChanged(); setSelected('current'); onSelect(null);
      publishSelection(null);
      await startPreparedTask(details, action.action_id, onRun);
    } catch (e) { message.error(String(e)); }
    finally { preparingRef.current = false; setBusy(false); }
  };
  const remove = () => Modal.confirm({
    title: "Delete the entire task and all results?",
    content: "The task folder and all result versions will move to trash and can be restored. Other tasks remain; tasks referencing these results will report unavailable inputs.",
    okText: "Delete all", cancelText: "Keep", okButtonProps: { danger: true },
    onOk: async () => {
      if (paused) await control('release-paused');
      const result = await req('/trash', 'POST', { expected_action_version: action.version });
      taskBundleChanged(); onSelect(null); message.success(result.file_operation ? 'Deletion queued. The card is removed after file verification.' : "Task and results moved to trash. They can be restored.");
    },
  });
  const menu = [
    ...(pending ? [
      { key: 'regenerate', 'data-bio-help': 'canvas.regenerate', label: 'Regenerate', onClick: () => void openPlanning('regenerate') },
      ...(action.authority === 'mapcore' ? [{ key: 'discard-plan', 'data-bio-help': 'canvas.rejectPlan', label: 'Reject plan', disabled: !canRejectPlan,
        onClick: () => void discardVersionOrPlan('plan') }] : []),
    ] : []),
    ...(phase === 'after' ? [
      ...(action.authority === 'mapcore' ? [{ key: 'discard-run', 'data-bio-help': 'canvas.rejectResults', label: 'Reject results', danger: true,
        onClick: () => void discardVersionOrPlan('results') }] : []),
      { key: 'delete', 'data-bio-help': 'canvas.delete', label: 'Delete entire task', danger: true, onClick: remove },
    ] : []),
  ];
  useEffect(() => {
    if (!command || handledCommand.current === command.token) return;
    handledCommand.current = command.token;
    command.consumed();
    if (command.actionId && command.actionId !== action.action_id) return;
    // A canvas command always targets the live task. Ignore late archive reads.
    selectionRequest.current += 1;
    setSelecting(false);
    setSelected('current'); onSelect(null); publishSelection(null);
    if (command.type === 'results' || command.type === 'plan' || command.type === 'activity') return;
    if (command.type === 'review-proposal' && action.authority !== 'mapcore') void reviewPlanning(command.planningRunId);
    else if (command.type === 'start' && pending && onRun && !startDisabled) void onRun(action).catch(e => message.error(String(e)));
    else if (command.type === 'withdraw') void control('withdraw').catch(e => message.error(String(e)));
    else if (command.type === 'stop' && active && action.status !== 'stopping') void stopRun();
    else if (command.type === 'cancel-run' && (active || interrupted) && !cancelling) void cancelRun();
    else if (!active) {
      if (command.type === 'edit-plan' && pending && action.authority === 'mapcore') setEditing(true);
      else if (command.type === 'modify' && phase === 'after') void openPlanning('modify');
      else if (command.type === 'regenerate' && pending) void openPlanning('regenerate');
      else if (command.type === 'checkpoint' && interrupted && action.result_status !== 'discarded') void prepareAgain(true);
      else if (command.type === 'delete' && phase === 'after') remove();
      else if (command.type === 'discard-run' && phase === 'after') void discardVersionOrPlan('results');
      else if (command.type === 'discard-plan' && pending && canRejectPlan) void discardVersionOrPlan('plan');
    }
  }, [command?.token]);
  const generating = ['queued', 'running'].includes(planning?.run?.status);
  const review = taskProposalReview(planning);
  const proposal = review.proposal;
  const proposalAction = proposal && normalizeExecutionSessionAction({ ...action, ...proposal.plan,
    status: 'awaiting_confirmation', instruction: proposal.plan.specialist_plan.map((s: any) => typeof s === 'string' ? s : s.title).join('\n'),
    planned_skills: proposal.plan.planned_skills || [], code_provenance: proposal.plan.code_provenance || null,
    proposal: undefined, operations: proposal.plan.operations || proposal.operations, change_summary: proposal.change_summary,
  });
  const draftSuperseded = !!updateView.planningRunId && updateView.planningRunId !== draftRunId;
  const latestReviewBlocked = updateView.planningRunId === draftRunId
    && ['stale', 'failed', 'blocked'].includes(updateView.planningStatus || '');
  const canApply = review.canApply && !draftSuperseded && !latestReviewBlocked;
  const reviewError = draftSuperseded ? "A newer revision draft is available. Close and reopen this dialog."
    : review.error || (latestReviewBlocked ? updateView.planningError : '');
  if (!action.task_root_dir) return pending ? <Button data-bio-help="canvas.run" size="small" type="primary" loading={startLoading}
    disabled={!onRun || startDisabled} onClick={() => void onRun?.(action).catch(e => message.error(String(e)))}>Run</Button> : null;
  return <>
    <Space size={6} wrap style={{ justifyContent: 'space-between', width: '100%' }}>
      {phase === 'after' && history.length > 0 && <div>
        <Select data-bio-help="canvas.version" size="small" aria-label="Switch version" value={selected} loading={selecting} disabled={mutating}
          style={{ width: 270, maxWidth: '100%', marginTop: 6 }}
          onChange={(value) => void selectRun(value)} options={[
            { value: 'current', label: `v${action.delivery_version || action.plan_version || 1} · Current` },
            ...history.map(r => ({
              value: r.execution_run_id, label: `v${r.delivery_version || r.plan_version || 1} · ${taskCardState(r).label}`,
            })),
          ]} />
      </div>}
      <Space size={6} wrap>
      {!historical && pending && <Button data-bio-help="canvas.run" size="small" type="primary" loading={startLoading} disabled={!onRun || startDisabled || busy}
        onClick={() => void onRun?.(action).catch(e => message.error(String(e)))}>Run</Button>}
      {!historical && active && ['running', 'paused'].includes(action.status) && action.execution_mode === 'tool_loop' ?
        <Button size="small" loading={busy} disabled={cancelling || (!!pauseLabel && !paused)}
          data-bio-help={paused ? 'canvas.continue' : 'canvas.pause'}
          icon={paused ? <PlayCircleOutlined /> : <PauseOutlined />} onClick={() => void togglePause()}>
          {paused ? "Continue" : pauseLabel || "Pause"}
        </Button> : null}
      {!historical && action.authority !== 'mapcore' && ['confirmed', 'queued_resources'].includes(action.status) && !action.dispatch_id ?
        <Button data-bio-help="canvas.withdraw" size="small" disabled={busy} onClick={() => void control('withdraw').catch(e => message.error(String(e)))}>Withdraw start</Button> : null}
      {!historical && interrupted && action.result_status !== 'discarded' ? <Button data-bio-help="canvas.resume" size="small" type="primary" loading={busy} disabled={cancelling} onClick={() => void prepareAgain(true)}>Resume</Button> : null}
      {!historical && action.authority === 'mapcore' && (active || interrupted) && action.execution_run_id &&
        <Button size="small" danger loading={busy || cancelling} disabled={cancelling || action.status === 'stopping'}
          data-bio-help={cancelling ? 'canvas.cancelling' : 'canvas.cancel'}
          onClick={() => void cancelRun()}>{cancelling ? 'Cancelling' : 'Cancel run'}</Button>}
      {!historical && pending ? <Button data-bio-help="canvas.edit" size="small" disabled={busy} onClick={() => setEditing(true)}>Edit</Button> : null}
      {!historical && phase === 'after' ? <Button data-bio-help="canvas.update" size="small" type="primary" disabled={busy} onClick={() => void openPlanning('modify')}>Update</Button> : null}
      {!historical && (pending || phase === 'after') && <Dropdown trigger={['click']} menu={{ items: menu }}>
        <Button data-bio-help="canvas.actions" size="small" disabled={busy} icon={<MoreOutlined />} aria-label="Task actions" />
      </Dropdown>}
      </Space>
    </Space>
    {!historical && action.authority !== 'mapcore' && <TaskProposalReviewButton status={updateView.planningStatus} runId={updateView.planningRunId}
      error={updateView.planningError} onReview={id => void reviewPlanning(id)} />}
    {action.task_file_error ? <div style={{ color: '#b45309' }}>{action.task_file_error}</div> : null}
    <Modal title="Review changes" open={planningOpen && action.authority !== 'mapcore'} width={720}
      onCancel={() => setPlanningOpen(false)} maskClosable={!busy} footer={[
        <Button key="close" disabled={busy} onClick={() => setPlanningOpen(false)}>Close</Button>,
        <Button key="discard" disabled={busy || !draftRunId} onClick={() => void discardDraft()}>Discard draft</Button>,
        <Button key="discuss" disabled={busy} onClick={() => openPlanning(operation)}>Continue in Chat</Button>,
        ...(action.authority === 'mapcore' ? [<Button key="edit" disabled={busy} onClick={() => { setPlanningOpen(false); setEditing(true); }}>Edit plan</Button>] : []),
        ...(canApply ? [<Button key="apply" type="primary" loading={busy} onClick={() => void applyDraft()}>

          Apply revised plan
        </Button>] : []),
      ]}>
      <p>Applying changes updates the plan only. Select Run when you are ready.</p>
      {reviewError ? <p role="alert" style={{ color: '#b45309' }}>

        Revision draft · {taskProposalLabel(draftSuperseded ? 'stale' : review.status)}: {reviewError} Discuss and resubmit it in Chat.
      </p> : null}
      {generating ? <p>{planning?.run?.partial_content || "The Specialist is reviewing your requested changes…"}</p> : null}
      {proposalAction ? <div style={{ marginTop: 12 }}>
        <TaskPlanPreview action={proposalAction} />
      </div> : null}
      {error || planning?.run?.error ? <p style={{ color: '#b91c1c' }}>{error || planning?.run?.error}</p> : null}
    </Modal>
    <TaskPlanEditor open={editing} close={() => setEditing(false)} load={async () => {
      const context = await req('/planning-context');
      if (context.pending_proposal && !context.pending_proposal.plan && context.proposal_id) {
        const draft = await req('/planning/' + encodeURIComponent(context.proposal_id));
        context.pending_proposal = draft.draft.proposal;
      }
      return context;
    }}
      save={async value => {
        const receipt = await req('/plan', 'POST', value);
        taskBundleChanged(); setEditing(false); setSelected('current'); onSelect(null); publishSelection(null);
        if (receipt.status === 'plan_saved') message.success('Task Plan updated. Select Run when ready.');
        else await reviewPlanning(receipt.planning_run_id);
      }} />
  </>;
}
