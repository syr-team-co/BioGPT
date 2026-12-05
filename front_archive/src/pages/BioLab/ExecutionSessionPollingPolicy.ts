import type { ExecutionSessionAction, ExecutionSessionSummary } from './BioLabTypes';
import { reconcileExecutionActionSnapshots } from './BioLabRuntimeUtils';

export function sessionAction(session: ExecutionSessionSummary | null | undefined, actionId: string) {
  if (!actionId) return session?.current_action || null;
  return session?.actions?.find(action => action.action_id === actionId)
    || (session?.current_action?.action_id === actionId ? session.current_action : null);
}

const liveStatuses = new Set(['confirmed', 'queued', 'queued_resources', 'running', 'reviewing', 'stopping']);
const isLive = (action?: ExecutionSessionAction | null) => !!action && liveStatuses.has(action.status);

/** Task/Run identity and evidence freshness take precedence over Session status. */
export function shouldRefreshExecutionDetails(
  selected: ExecutionSessionAction | null | undefined,
  summary: ExecutionSessionSummary | null | undefined,
  details: ExecutionSessionSummary | null | undefined,
): boolean {
  if (!details || (summary && summary.session_id !== details.session_id)) return true;
  const actionId = selected?.action_id || '';
  const stored = sessionAction(details, actionId);
  const latest = reconcileExecutionActionSnapshots(sessionAction(summary, actionId), selected);
  if (latest && (!stored
    || latest.execution_run_id !== stored.execution_run_id
    || Number(latest.version || 0) > Number(stored.version || 0)
    || Number(latest.tool_call_count || 0) > (stored.tool_calls || []).length
    || (Date.parse(latest.updated_at || '') > Date.parse(stored.updated_at || '')))) return true;
  if (actionId) return isLive(reconcileExecutionActionSnapshots(stored, latest));
  // Worker-level view: another task may run while current_action is completed.
  return [...(summary?.actions || []), ...(details.actions || []), latest, stored].some(isLive)
    || liveStatuses.has(String(summary?.status || ''));
}
