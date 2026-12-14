import assert from 'node:assert/strict';
import { shouldRefreshExecutionDetails as refresh, sessionAction } from '../src/pages/BioLab/ExecutionSessionPollingPolicy';
import { mergeExecutionSessionSnapshots, normalizeExecutionSessionDetails, reconcileExecutionActionSnapshots } from '../src/pages/BioLab/BioLabRuntimeUtils';
import { SessionReads } from '../src/pages/BioLab/SessionReads';
import type { ExecutionSessionAction, ExecutionSessionSummary } from '../src/pages/BioLab/BioLabTypes';

const call = { call_id:'call1', sequence:1, tool:'read_file', args:{}, status:'completed', result:'Saved result' };
const action = (extra: Partial<ExecutionSessionAction> = {}): ExecutionSessionAction => ({
  action_id:'a1', version:2, execution_run_id:'run1', status:'running', execution_mode:'tool_loop',
  title:'Test', instruction:'Test', inputs:[], expected_outputs:[], output_files:[],
  completion_criteria:[], risk_level:'standard', updated_at:'2026-10-05T10:00:00Z', ...extra,
});
const session = (...actions: ExecutionSessionAction[]): ExecutionSessionSummary => ({
  session_id:'s1', worker_id:1, worker_type:'analysis', language:'tool', status:'idle',
  steps_total:0, checkpoints_total:0, planned_steps_total:0, planned_steps:[], actions,
  current_action:actions.at(-1),
});
const running = action();
assert.equal(refresh(running, session(running), session(running)), true, 'Task running overrides idle Session');
const paused = action({status:'paused', tool_calls:[call], tool_call_count:1});
assert.equal(refresh(paused, session(paused), null), true, 'Open a paused task still loads history');
assert.equal(refresh(paused, session(paused), session(paused)), false, 'Loaded stable paused history does not busy-poll');
assert.equal(refresh(paused, session(paused), session({...paused, tool_calls:[]})), true, 'Missing receipts must be fetched');
assert.equal(refresh({...paused, updated_at:'2026-10-05T10:01:00Z'}, session(paused), session(paused)), true);
const another = action({action_id:'a2', execution_run_id:'run2', status:'completed'});
assert.equal(sessionAction(session(paused, another), 'a1')?.execution_run_id, 'run1');
assert.equal(refresh(paused, session(paused, another), session(another)), true, 'Same worker, different task');
assert.equal(refresh(paused, session(paused, another), session(paused, another)), false);
assert.equal(refresh({...paused, execution_run_id:'run3'}, session(paused), session(paused)), true, 'Same task, new Run');
assert.equal(refresh({...paused, version:3}, session(paused), session(paused)), true, 'New plan revision');
assert.equal(refresh(null, session(running, another), session(running, another)), true, 'Worker view tracks all active tasks');
assert.equal(refresh(another, session(running, another), session(running, another)), false, 'Selected finished task stays isolated');
for (const status of ['confirmed','queued','queued_resources','running','reviewing','stopping']) {
  const live = action({status});
  assert.equal(refresh(live, session(live), session(live)), true, status);
}
for (const status of ['paused','completed','failed','interrupted','awaiting_confirmation']) {
  const stable = action({status, tool_calls:[call], tool_call_count:1});
  assert.equal(refresh(stable, session(stable), session(stable)), false, status);
}
assert.equal(refresh(paused, {...session(paused), session_id:'new-session'}, session(paused)), true);
// Empty graph/status snapshots never erase saved receipts; a new Run never inherits them.
assert.equal(reconcileExecutionActionSnapshots(paused, {...paused, tool_calls:[]})?.tool_calls?.[0].result, 'Saved result');
assert.deepEqual(reconcileExecutionActionSnapshots(paused, action({execution_run_id:'new', attempt_no:2}))?.tool_calls, undefined);
const compact = normalizeExecutionSessionDetails({
  ...session(another), focused:true, selected_action_id:'a2', actions:[],
  active_action_ids:['a1'], status:'running', runtime_slots:[{run_id:'run1', action_id:'a1'}],
})!;
const merged = mergeExecutionSessionSnapshots(session(running), compact);
assert.equal(merged.current_action?.action_id, 'a2');
assert.equal(merged.actions?.length, 2);
assert.deepEqual(merged.active_action_ids, ['a1']);
assert.equal(merged.runtime_slots?.[0].slot_id, 'run1');
assert.equal(merged.status, 'running');
const released = normalizeExecutionSessionDetails({...compact, active_action_ids:[], runtime_slots:[], status:'idle'})!;
assert.deepEqual(mergeExecutionSessionSnapshots(merged, released).runtime_slots, []);

const reads = new SessionReads();
const requests: Array<{signal: AbortSignal, complete: () => void}> = [];
const load = async (signal: AbortSignal) => {
  await new Promise<void>(complete => requests.push({signal, complete}));
  signal.throwIfAborted();
  return 'details';
};
const first = reads.request('Robin', 'project/1', load);
assert.equal(reads.request('Robin', 'project/1', load), first);
const independent = reads.request('Other', 'project/1', load);
const next = reads.request('Robin', 'project/2', load);
assert.equal(requests.length, 3);
assert.equal(requests[0].signal.aborted, true);
assert.equal(requests[1].signal.aborted, false);
requests[0].complete();
await assert.rejects(first, {name:'AbortError'});
assert.equal(reads.request('Robin', 'project/2', load), next, 'Late cleanup cannot discard a newer request');
requests[2].complete();
assert.equal(await next, 'details');
const changed = reads.request('Robin', 'another-project/2', load);
reads.cancel();
requests[1].complete();
requests[3].complete();
await Promise.all([independent, changed].map(p => assert.rejects(p, {name:'AbortError'})));
assert.equal(await reads.request('Robin', 'another-project/2', async () => 'fresh'), 'fresh');
console.log('Execution Session polling: task/run selection, pause, continuation, receipts and request races passed');
