import { normalizeExecutionSessionAction } from './BioLabRuntimeUtils';
import type { ExecutionSessionAction } from './BioLabTypes';

// /prepare returns a Session inside data.execution_session, not data itself.
export async function startPreparedTask(payload: any, actionId: string,
  start: (action: ExecutionSessionAction) => Promise<void>) {
  const session = payload?.execution_session;
  const raw = (session?.actions || []).find((item: any) => item.action_id === actionId)
    || (session?.current_action?.action_id === actionId ? session.current_action : null);
  const action = normalizeExecutionSessionAction(raw);
  if (!action || action.status !== 'awaiting_confirmation') throw new Error("No startable continuation was returned. Refresh the task card.");
  await start(action);
}

/** Oldest first, following only resume edges. A rerun/revision is a new timeline. */
export async function loadContinuationRuns(action: ExecutionSessionAction,
  read: (runId: string) => Promise<ExecutionSessionAction>) {
  const runs: ExecutionSessionAction[] = [];
  const seen = new Set([action.execution_run_id]);
  let cursor = action;
  while (cursor.execution_intent === 'resume' && cursor.base_execution_run_id) {
    const id = cursor.base_execution_run_id;
    if (seen.has(id) || seen.size > 64) throw new Error("Invalid continuation history. Check Versions and results.");
    seen.add(id);
    const previous = await read(id);
    if (previous?.action_id !== action.action_id || previous.execution_run_id !== id) {
      throw new Error("Continuation history does not match this task.");
    }
    runs.unshift(previous);
    cursor = previous;
  }
  return runs;
}

export function continuationToolCalls(current: ExecutionSessionAction, previous: ExecutionSessionAction[] = []) {
  const runs = [...previous, current];
  let sequence = 0;
  return runs.flatMap((run, index) => (run.tool_calls || []).map((call, callIndex) => ({
    ...call,
    call_id: `${run.execution_run_id || run.action_id}:${call.call_id}`,
    sequence: ++sequence,
    runLabel: runs.length > 1 && callIndex === 0
      ? (index === 0 ? "Previous execution" : `Resume ${index}`) : '',
  })));
}
