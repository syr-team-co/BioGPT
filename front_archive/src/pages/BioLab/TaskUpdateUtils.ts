import type { TaskSourceRun } from './TaskLineageUtils';

export interface CompletedTaskRun extends TaskSourceRun {
  execution_run_id: string; status: string; attempt_no?: number; output_dir?: string; summary?: string;
  delivery_version?: number;
  outputs_discarded?: boolean;
  result_status?: string;
}

export function taskPlanVersion(action: { delivery_version?: number; plan_version?: number; version?: number }): number {
  // Compatibility name: display editions never expose internal plan/lock revisions.
  return Math.max(1, Number(action.delivery_version || 1));
}

export function taskRunLabel(action: { delivery_version?: number; plan_version?: number; version?: number; attempt_no?: number; execution_intent?: string }): string {
  return `v${taskPlanVersion(action)}`;
}
export interface TaskUpdateInfo {
  planning_status?: string;
  planning_run_id?: string;
  planning_error?: string;
  current_execution_run_id?: string;
  completed_run?: CompletedTaskRun | null;
  candidates: Array<{ action_id: string; task_no?: string; execution_run_id: string; title?: string; output_dir: string; reason: string }>;
  candidate_count: number;
}

/** Display only: never replace the execution status used for locks/confirmation. */
export function taskUpdateView(action: {
  status?: string; action_status?: string; execution_run_id?: string; execution_intent?: string; deleted?: boolean;
  pause_state?: string;
  run_history?: CompletedTaskRun[];
}, update?: TaskUpdateInfo) {
  const status = action.action_status || action.status || '';
  const fresh = update?.current_execution_run_id === action.execution_run_id ? update : undefined;
  const available = (run: CompletedTaskRun) => run.status === 'completed'
    && !run.outputs_discarded && run.result_status !== 'discarded';
  const completed = [...(action.run_history || [])].reverse().find(available)
    || (fresh?.completed_run && available(fresh.completed_run) ? fresh.completed_run : undefined);
  const retained = !action.deleted && ['revise', 'resume', 'rerun'].includes(action.execution_intent || '')
    && status !== 'completed' && !!completed && completed.execution_run_id !== action.execution_run_id;
  const label = !retained ? '' : status === 'awaiting_confirmation' ? "Update awaiting approval"
    : ['confirmed', 'queued_resources', 'queued'].includes(status) ? "Update queued"
    : ['running', 'reviewing'].includes(status) ? (action.pause_state === 'paused' ? "Update paused" : action.pause_state === 'pausing' ? "Update pausing" : "Update in progress")
    : status === 'cancelled' ? "Update stopped"
    : status === 'failed' ? "Update failed"
    : status === 'needs_attention' ? "Update needs review"
    : "Update pending";
  return { retained, completed, label: action.execution_intent === 'rerun' ? label.replace("Update", "Rerun") : label,
    // Proposal discovery is task-scoped, not an input suggestion for one run.
    // Keep an existing draft visible even while this card catches up to Session.
    planningStatus: update?.planning_status, planningRunId: update?.planning_run_id,
    planningError: update?.planning_error,
    candidates: fresh?.candidates || [], candidateCount: fresh?.candidate_count || 0 };
}

export function taskProposalReview(planning: any) {
  const status = planning?.run?.proposal_status;
  return {
    status,
    proposal: planning?.draft?.proposal || null,
    canApply: status === 'ready' && planning?.run?.can_apply === true
      && planning?.draft?.status === 'ready' && planning?.run?.status === 'completed',
    error: planning?.run?.proposal_error || planning?.run?.error || '',
  };
}

export function taskProposalLabel(status?: string) {
  return ({ ready: "Awaiting approval", queued: "Generating", running: "Generating", stale: "Outdated",
    failed: "Generation failed", blocked: "Cannot apply yet" }[status || ''] || "Needs review");
}

export type TaskProposalReceipt = { projectPath: string; actionId: string; planningRunId: string; applied?: boolean };

export function taskProposalReceipt(projectPath: string, value: any): TaskProposalReceipt | null {
  if (!projectPath || !['proposal_ready', 'plan_saved'].includes(value?.status) || !value?.action_id || !value?.planning_run_id) return null;
  return { projectPath, actionId: String(value.action_id), planningRunId: String(value.planning_run_id),
    ...(value.status === 'plan_saved' ? {applied: true} : {}) };
}

/** Invalidate the exact task. A directly saved Plan must not look like an unapplied draft. */
export function taskUpdatesWithProposal(data: Record<string, TaskUpdateInfo>, receipt: TaskProposalReceipt) {
  return { ...data, [receipt.actionId]: { candidates: [], candidate_count: 0, ...data[receipt.actionId],
    planning_run_id: receipt.planningRunId, planning_status: receipt.applied ? 'applied' : 'ready', planning_error: '' } };
}

/** Coalesce refreshes, but never drop an invalidation behind an in-flight read. */
export function createTaskUpdateRefresher<T>({ load, publish, isHidden }: {
  load: () => Promise<T>; publish: (value: T) => void; isHidden: () => boolean;
}) {
  let active = false, queued = false, disposed = false, generation = 0;
  const refresh = async () => {
    if (disposed) return;
    if (active || isHidden()) { queued = true; return; }
    active = true; queued = false;
    const requestedGeneration = generation;
    try {
      const value = await load();
      if (!disposed && requestedGeneration === generation) publish(value);
    } catch { /* Keep the last good hints; they never authorize execution. */ }
    finally {
      active = false;
      if (queued && !disposed && !isHidden()) void refresh();
    }
  };
  return { refresh, invalidate: () => { generation += 1; queued = true; void refresh(); },
    dispose: () => { disposed = true; } };
}
