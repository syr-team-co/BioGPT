import assert from 'node:assert/strict';
import {
  normalizeExecutionSessionAction,
  reconcileExecutionActionSnapshots,
  mergeExecutionSessionSnapshots,
} from '../src/pages/BioLab/BioLabRuntimeUtils';
import { toolLoopStatusTag } from '../src/pages/BioLab/TaskLifecycleUtils';
import type { ExecutionSessionAction, ExecutionSessionSummary } from '../src/pages/BioLab/BioLabTypes';

const action = (extra: Partial<ExecutionSessionAction> = {}): ExecutionSessionAction => ({
  action_id: 'act_20', version: 1, execution_run_id: 'run_1', attempt_no: 1,
  title: 'Inspect inputs', instruction: 'Inspect inputs', status: 'awaiting_confirmation',
  execution_mode: 'tool_loop', inputs: [], expected_outputs: [], completion_criteria: [],
  output_files: [], risk_level: 'readonly', tool_calls: [], ...extra,
});
const failed = action({ status: 'failed', execution_status: 'failed', error: 'Connection timed out',
  updated_at: '2026-09-20T03:03:00Z', completed_at: '2026-09-20T03:03:00Z' });
const pending = action({ updated_at: '2026-09-20T03:00:00Z' });
const merged = reconcileExecutionActionSnapshots(pending, failed)!;
assert.equal(merged.status, 'failed');
assert.equal(merged.error, 'Connection timed out');
assert.equal(merged.tool_calls?.length, 0);
assert.equal(reconcileExecutionActionSnapshots(merged, pending)?.status, 'failed');
assert.deepEqual(toolLoopStatusTag(merged, 'idle'), { color: 'error', label: 'Tool loop: failed' });
assert.equal(toolLoopStatusTag(action({ status: 'running' }), 'idle').label, 'Tool loop: running');

// Graph lifecycle aliases, not the canvas' display state, define the action.
const projected = normalizeExecutionSessionAction({ ...failed, status: 'error', version: 1,
  action_status: 'failed', action_version: 3, updated_at: '2026-09-21T00:00:00Z', action_updated_at: failed.updated_at });
assert.equal(projected?.status, 'failed');
assert.equal(projected?.version, 3);
assert.equal(projected?.updated_at, failed.updated_at);

const call = { call_id: 'call1', sequence: 1, tool: 'read_file', args: {}, status: 'completed', result: 'observed' };
const rich = action({ status: 'running', tool_calls: [call], updated_at: '2026-09-20T03:01:00Z' });
assert.equal(reconcileExecutionActionSnapshots(rich, failed)?.tool_calls?.[0].result, 'observed');
assert.equal(reconcileExecutionActionSnapshots(failed, rich)?.status, 'failed');
assert.equal(reconcileExecutionActionSnapshots(failed, rich)?.tool_calls?.[0].result, 'observed');

// A rerun may retain the plan version. Neither calls nor failed lifecycle carry over.
const rerun = action({ status: 'running', execution_run_id: 'run_2', attempt_no: 2,
  updated_at: '2026-09-20T03:04:00Z' });
assert.deepEqual(reconcileExecutionActionSnapshots({ ...failed, tool_calls: [call] }, rerun), rerun);
assert.deepEqual(reconcileExecutionActionSnapshots(rerun, { ...failed, tool_calls: [call] }), rerun);
assert.equal(reconcileExecutionActionSnapshots(action({ execution_run_id: undefined }), rerun)?.execution_run_id, 'run_2');
assert.deepEqual(reconcileExecutionActionSnapshots(rerun, action({ execution_run_id: undefined })), rerun);
assert.equal(reconcileExecutionActionSnapshots(failed, action({ version: 2, execution_run_id: undefined }))?.status, 'awaiting_confirmation');

// Discard detaches the old Run while keeping the plan/delivery version. Delayed
// terminal snapshots must not put discarded results back on the current card.
const discarded = action({status:'interrupted', result_status:'discarded', tool_calls:[call]});
const ready = action({version:2, plan_version:1, delivery_version:1,
  execution_run_id:undefined, attempt_no:undefined, result_status:'not_reviewed', summary:''});
assert.deepEqual(reconcileExecutionActionSnapshots(discarded, ready), ready);
assert.deepEqual(reconcileExecutionActionSnapshots(ready, discarded), ready);

// Delayed details cannot restore a prior pause state.
const paused = action({ status: 'running', pause_state: 'paused', pause_requested: true,
  updated_at: '2026-09-20T03:01:00Z' });
const resumed = action({ status: 'running', pause_state: 'running', pause_requested: false,
  updated_at: '2026-09-20T03:02:00Z' });
assert.equal(reconcileExecutionActionSnapshots(resumed, paused)?.pause_requested, false);
assert.equal(toolLoopStatusTag(paused, 'idle').label, 'Tool loop: Paused');

const session = (current_action: ExecutionSessionAction): ExecutionSessionSummary => ({
  session_id: 's1', worker_id: 2, worker_type: 'specialist', language: 'tool', status: 'idle',
  steps_total: 0, checkpoints_total: 0, planned_steps_total: 0, planned_steps: [], current_action,
});
assert.equal(mergeExecutionSessionSnapshots(session(pending), session(failed)).current_action?.status, 'failed');
assert.deepEqual(mergeExecutionSessionSnapshots(session({ ...failed, tool_calls: [call] }), session(rerun)).current_action, rerun);
console.log('Execution action lifecycle reconciliation tests passed');
