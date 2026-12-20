import type { ExecutionSessionAction } from './BioLabTypes';
import { taskPauseLabel } from './TaskLifecycleUtils';

/** Rejecting a pending Plan does not require an earlier Run or result. */
export function canRejectTaskPlan(action: Pick<ExecutionSessionAction, 'authority' | 'status' | 'execution_run_id' | 'runtime_active'>) {
  return action.authority === 'mapcore' && action.status === 'awaiting_confirmation'
    && !action.execution_run_id && !action.runtime_active;
}

/** Ignore late progress from an older Run, preserving graph structure/layout. */
export function applyTaskActivityDelta(plan: any, activity: Record<string, ExecutionSessionAction['activity']>) {
  if (!Array.isArray(plan?.nodes)) return plan;
  let changed = false;
  const nodes = plan.nodes.map((node: any) => {
    const next = activity?.[node.execution_run_id];
    if (!next || next.run_id !== node.execution_run_id || JSON.stringify(next) === JSON.stringify(node.activity)) return node;
    // A delayed poll can arrive after a newer stream event from the same Run.
    const current = node.activity?.run_id === next.run_id ? node.activity.latest_call : undefined;
    const incoming = next.latest_call;
    if (current && (!incoming || current.sequence > incoming.sequence ||
      (current.sequence === incoming.sequence && current.status !== 'running' && incoming.status === 'running'))) return node;
    changed = true;
    return { ...node, activity: next };
  });
  return changed ? { ...plan, nodes } : plan;
}

export function taskCardState(action: Pick<ExecutionSessionAction, 'status' | 'pause_state' | 'pause_requested' | 'unmet_dependencies' | 'dependency_status' | 'result_status' | 'activity' | 'publication_status'>) {
  const status = String(action.status || '').toLowerCase();
  const pause = taskPauseLabel(action);
  const pauseStatus = pause === 'Pausing' && action.activity?.latest_call?.status === 'running'
    ? 'Pausing — waiting for the current tool to finish' : pause;
  const waiting = action.dependency_status === 'waiting_upstream' || !!action.unmet_dependencies?.length;
  if (action.result_status === 'discarded') return { phase: 'after', label: 'Outputs discarded', color: 'default' };
  if (status === 'awaiting_confirmation') return { phase: 'before', label: waiting ? 'Waiting for inputs' : 'Awaiting confirmation', color: 'gold' };
  if (['confirmed', 'queued', 'queued_resources'].includes(status)) return { phase: 'during', label: 'Queued', color: 'processing' };
  if (['running', 'paused', 'stopping', 'reviewing', 'interrupted', 'cancelled'].includes(status)) return {
    phase: 'during', label: pauseStatus || (['interrupted', 'cancelled'].includes(status) ? 'Interrupted' : 'Running'),
    color: pause || ['interrupted', 'cancelled'].includes(status) ? 'orange' : 'processing',
  };
  if (status === 'completed') return { phase: 'after', label: 'Completed', color: 'success' };
  if (status === 'failed') return { phase: 'after', label: 'Failed', color: 'error' };
  if (status === 'needs_attention') return { phase: 'after', label: action.publication_status === 'blocked' ? 'Publication blocked' : 'Failed', color: 'warning' };
  return { phase: 'before', label: 'Not started', color: 'default' };
}

/** UI readiness only. MapCore's start-preview and confirm remain the authority. */
export function taskStartIssue(action: ExecutionSessionAction): string {
  if (action.status !== 'awaiting_confirmation') return '';
  const notebook = action.staged_notebook || action.proposal?.staged_notebook;
  const toolLoop = action.execution_mode === 'tool_loop' || (!notebook && !!action.action_hash);
  if (!toolLoop) return 'This legacy notebook plan needs to be updated to the Tool Call workflow.';
  const plan = action.specialist_plan || action.proposal?.specialist_plan || [];
  const provenance = action.code_provenance || action.proposal?.code_provenance;
  if (!plan.length || (action.authority !== 'mapcore' && (!provenance || !action.expected_outputs.length || !action.completion_criteria.length))) {
    return 'Plan details are incomplete. Refresh the task; if they are still missing, ask the Specialist to complete the plan.';
  }
  // New HiRes plans deliberately clear action_hash. Start obtains approval_hash
  // from a fresh server snapshot; fabricating a legacy hash would be incorrect.
  if (action.authority !== 'mapcore' && (!action.action_hash?.trim() || Number(action.dependency_resolution_version || 0) < 1)) {
    return 'This saved plan needs verification. Refresh it before starting.';
  }
  if (action.dependency_status === 'waiting_upstream' || action.unmet_dependencies?.length) {
    return 'Waiting for upstream outputs' + (action.unmet_dependencies?.length ? ': ' + action.unmet_dependencies.join(', ') : '.');
  }
  return '';
}

export function taskCurrentActivity(action: ExecutionSessionAction): string {
  if (action.status === 'reviewing') return 'Checking actual results against the confirmed plan.';
  if (['confirmed', 'queued', 'queued_resources'].includes(action.status)) return action.queue_reason || 'Waiting for an available runtime slot.';
  if (action.status === 'stopping') return 'Waiting for the running process to stop safely.';
  if (taskPauseLabel(action) === 'Paused') return 'Progress is saved. Continue when you are ready.';
  const last = taskActivityCalls(action).latest;
  if (!last) return 'Waiting for the next tool call.';
  if (last.status === 'running') return last.description || `Running ${last.tool}.`;
  if (last.status === 'failed' || (last.exit_code != null && last.exit_code !== 0)) return `Reviewing the unsuccessful ${last.tool} call before the next step.`;
  return 'Waiting for the Specialist’s next step.';
}

export function taskActivityCalls(action: ExecutionSessionAction) {
  const calls = (action.tool_calls || []).map(call => ({ ...call, description: call.decision_summary }));
  const preview = action.activity?.run_id === action.execution_run_id ? action.activity : null;
  const latest = [...calls, ...(preview?.latest_call ? [preview.latest_call] : [])]
    .sort((a, b) => b.sequence - a.sequence || Number(a.status === 'running') - Number(b.status === 'running'))[0];
  const completed = [...calls, ...(preview?.last_completed_call ? [preview.last_completed_call] : [])]
    .filter(call => call.status === 'completed' && (call.exit_code == null || call.exit_code === 0))
    .sort((a, b) => b.sequence - a.sequence)[0];
  return { latest, completed };
}

export function taskPlanSteps(action: ExecutionSessionAction): string[] {
  const plan = action.specialist_plan || action.proposal?.specialist_plan || [];
  const steps = plan.map(item => typeof item === 'string' ? item : [item?.title, item?.description || item?.goal].filter(Boolean).join(' — '))
    .map(step => step.trim()).filter(Boolean);
  return steps.length ? steps : [action.instruction || action.title].filter(Boolean);
}

/** One latest retained result per Plan version, not a list of retry attempts. */
export function taskVersionRecords(action: ExecutionSessionAction) {
  const currentVersion = Number(action.delivery_version || action.plan_version || 1);
  const records = [...(action.run_history || [])]
    .filter(run => Number(run.delivery_version || run.plan_version || 1) !== currentVersion
      && !run.outputs_discarded && run.result_status !== 'discarded')
    .sort((a, b) => String(b.started_at || b.created_at || '').localeCompare(String(a.started_at || a.created_at || '')));
  const seen = new Set<number>();
  return records.filter(run => {
    const version = Number(run.delivery_version || run.plan_version || 1);
    if (seen.has(version)) return false;
    seen.add(version); return true;
  }).sort((a, b) => Number(b.delivery_version || b.plan_version || 1) - Number(a.delivery_version || a.plan_version || 1));
}

/** Do not turn a transport log or file count into a scientific conclusion. */
export function taskResultSummary(action: ExecutionSessionAction): string {
  const candidates = [action.review?.direct_answer, action.result_digest?.direct_answer,
    action.review?.key_findings?.join('\n'), action.result_digest?.key_observations?.join('\n'), action.summary];
  return candidates.map(text => text?.trim()).find(text => text
    && !/^Tool Call loop (succeeded|failed)\./i.test(text) && !/^Reached the step limit/i.test(text))
    || 'No result explanation was recorded. Open the outputs or ask the Specialist to review them.';
}

/** Hints only: never dispatch or retry based on error text. */
export function recoveryHint(action: ExecutionSessionAction): string {
  if (!['failed', 'needs_attention'].includes(action.status)) return '';
  if (action.publication_status === 'blocked')
    return 'Check File history and the publication message first. Outputs may already exist; avoid rerunning the analysis blindly.';
  const reason = taskFailureReason(action);
  if (/oauth|authentication|unauthorized|sign.in|\b401\b/i.test(reason))
    return 'Verify the active connection in Settings → AI Models and sign in again if required.';
  if (/timed? out|timeout|proxy|connection failed/i.test(reason))
    return 'Check the model connection and proxy in Settings, then inspect Tool Calls for work already saved.';
  if (/ModuleNotFoundError|no package called|missing dependency/i.test(reason))
    return 'Check which Specialist environment ran the command. Ask the Specialist to verify that dependency in the same environment.';
  if (/no such file|file not found|unavailable.*input|missing input/i.test(reason))
    return 'Use Find or the Files panel to check the path. Copy the existing path into Chat before revising the plan.';
  return 'Check the last Tool Call and any saved files before choosing whether to update this task.';
}

export function taskFailureReason(action: ExecutionSessionAction): string {
  if (action.publication_status === 'blocked') return action.summary?.trim()
    || `Computation finished, but publishing the results is blocked. ${action.publication_error || 'Inspect File history before retrying publication.'}`;
  return action.error?.trim() || action.summary?.trim()
    || (action.status === 'cancelled' ? 'Execution was stopped.' : 'No failure detail was recorded. Check Tool Calls before continuing.');
}
