// Operate on current execution status, never the retained original's display status.
export const canRecycleExecutionAction = (action: { action_status?: string; status?: string; deleted?: boolean }) =>
  !action.deleted && ['awaiting_confirmation', 'completed', 'failed', 'needs_attention', 'cancelled', 'interrupted']
    .includes(String(action.action_status || action.status || '').toLowerCase());

// A workflow's old run has no authority over a newer Session Action version.
export const authoritativeActionNodeStatus = (node: { action_status?: string }): string | undefined => ({
  awaiting_confirmation: 'proposed', confirmed: 'queued', queued_resources: 'queued', queued: 'queued',
  running: 'running', reviewing: 'running', completed: 'success', failed: 'error',
  needs_attention: 'blocked', interrupted: 'blocked', paused: 'paused', stopping: 'running', cancelled: 'cancelled',
} as Record<string, string>)[String(node.action_status || '').trim().toLowerCase()];

export const isTaskCanvasVisible = (node: {
  action_status?: string; status?: string; deleted?: boolean; merged_into_action_id?: string;
  merged_sources?: unknown[]; graph_state?: string;
  stop_requested_at?: string;
}, observedStatus?: string, retainedOriginal = false): boolean => {
  if (node.deleted || node.merged_into_action_id || node.graph_state === 'superseded') return false;
  const status = authoritativeActionNodeStatus(node) ?? String(observedStatus || node.status || '').trim().toLowerCase();
  return !!node.stop_requested_at || !!node.merged_sources?.length || retainedOriginal || !['cancelled', 'canceled'].includes(status);
};

export function taskPauseLabel(action: { status?: string; action_status?: string; pause_state?: string; pause_requested?: boolean; cancel_requested?: boolean }): string {
  if (action.cancel_requested) return 'Cancelling';
  if ((action.action_status || action.status) === 'paused') return 'Paused';
  if ((action.action_status || action.status) === 'stopping') return 'Stopping';
  if (!['running', 'reviewing'].includes(action.action_status || action.status || '')) return '';
  if (action.pause_state === 'paused') return "Paused";
  if (action.pause_state === 'releasing') return "Ending previous execution";
  return action.pause_requested || action.pause_state === 'pausing' ? 'Pausing' : '';
}

export function toolLoopStatusTag(
  action?: { status?: string; pause_state?: string; pause_requested?: boolean } | null,
  sessionStatus?: string,
): { color: string; label: string } {
  const status = String(action?.status || sessionStatus || 'idle').trim().toLowerCase();
  const paused = taskPauseLabel(action || {});
  const color = paused || status === 'needs_attention' ? 'warning'
    : status === 'failed' ? 'error'
    : status === 'completed' ? 'success'
    : ['running', 'reviewing', 'queued', 'queued_resources', 'confirmed'].includes(status) ? 'processing'
    : 'default';
  return { color, label: `Tool loop: ${paused || status}` };
}

export const taskMergeUnavailableReason = (task: {
  deleted?: boolean; merged_into_action_id?: string; merge_operation_id?: string; merged_sources?: unknown[];
  file_error?: string; action_status?: string; latest_status?: string;
}): string => {
  if (task.deleted) return "Already in trash";
  if (task.merged_into_action_id) return "Already merged into another task";
  if (task.merge_operation_id) return "Merge is still in progress";
  if (task.merged_sources?.length) return "This task already contains merged history and cannot be merged again yet";
  if (task.file_error) return "Task files need review";
  const status = task.action_status || task.latest_status || '';
  if (status === 'awaiting_confirmation') return "A plan is awaiting approval; merging is unavailable";
  if (['confirmed', 'queued', 'queued_resources', 'running', 'reviewing'].includes(status)) return "This task is queued or running. Stop it first.";
  return ['completed', 'failed', 'needs_attention', 'cancelled'].includes(status) ? '' : "Task is not ready";
};
