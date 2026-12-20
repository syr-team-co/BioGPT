import type { ExecutionSessionSummary } from './BioLabTypes';

export function receiptCursor(snapshot: ExecutionSessionSummary | null | undefined, sessionId: string, actionId: string) {
  const action = snapshot?.current_action;
  if (!sessionId || snapshot?.session_id !== sessionId || !actionId || action?.action_id !== actionId
      || action.authority !== 'mapcore' || !action.execution_run_id) return;
  const calls = action.tool_calls || [];
  let count = 0;
  for (const call of calls) {
    if (call.sequence !== count + 1 || !call.call_id || !['completed', 'failed'].includes(call.status)) break;
    count++;
  }
  if (!count) return;
  return {
    params: { known_run_id: action.execution_run_id, after_sequence: String(count), after_call_id: calls[count - 1].call_id },
    restore(session: any) {
      const next = session?.current_action;
      if (next?.tool_calls_after == null) return;
      if (session.session_id !== sessionId || next.action_id !== actionId || next.execution_run_id !== action.execution_run_id
          || next.tool_calls_after !== count || !Array.isArray(next.tool_calls)
          || next.tool_call_count !== count + next.tool_calls.length
          || next.tool_calls.some((c: any, i: number) => c.sequence !== count + i + 1)) {
        throw new Error('The task changed while loading Tool Calls. Reopen the task to refresh.');
      }
      next.tool_calls = [...calls.slice(0, count), ...next.tool_calls];
      delete next.tool_calls_after;
    },
  };
}
