import assert from 'node:assert/strict';
import {
  mergeExecutionSessionSnapshots,
  mergeWorkerChatMessages,
} from '../src/pages/BioLab/BioLabRuntimeUtils';
import type { ExecutionSessionSummary, WorkerChatMessage } from '../src/pages/BioLab/BioLabTypes';

const session = (
  status: string,
  toolCalls: Array<Record<string, unknown>>,
): ExecutionSessionSummary => ({
  session_id: 'ses_live',
  worker_id: 239,
  worker_type: 'scRNAseqSeurat',
  language: 'tool',
  status,
  steps_total: 0,
  checkpoints_total: 0,
  planned_steps_total: 0,
  planned_steps: [],
  current_action: {
    action_id: 'act_live',
    version: 1,
    status,
    title: 'Inspect inputs',
    instruction: 'Inspect inputs',
    execution_mode: 'tool_loop',
    inputs: [],
    expected_outputs: [],
    completion_criteria: [],
    risk_level: 'readonly',
    confirmation_required: true,
    dispatch_id: null,
    output_files: [],
    notebook_path: null,
    summary: '',
    result_digest: {},
    error: '',
    execution_status: status === 'running' ? 'running' : 'pending',
    result_status: 'not_reviewed',
    tool_calls: toolCalls as any,
  },
});

const live = session('running', [
  {
    call_id: 'call_1',
    sequence: 1,
    tool: 'list_dir',
    args: { path: '/workspace/project_data' },
    status: 'completed',
    result: 'five samples',
    exit_code: 0,
  },
]);
const delayedHistory = session('queued', []);
const mergedSession = mergeExecutionSessionSnapshots(live, delayedHistory);

assert.equal(mergedSession.status, 'running');
assert.equal(mergedSession.current_action?.status, 'running');
assert.equal(mergedSession.current_action?.tool_calls?.length, 1);
assert.equal(mergedSession.current_action?.tool_calls?.[0]?.result, 'five samples');

const completed = session('completed', [
  {
    call_id: 'call_1',
    sequence: 1,
    tool: 'list_dir',
    args: { path: '/workspace/project_data' },
    status: 'completed',
    result: 'five samples',
    exit_code: 0,
  },
]);
completed.status = 'idle';
completed.current_action!.execution_status = 'succeeded';
const completedMerged = mergeExecutionSessionSnapshots(live, completed);
assert.equal(completedMerged.status, 'idle');
assert.equal(completedMerged.current_action?.status, 'completed');

const historyMessages: WorkerChatMessage[] = [
  { id: 'boss_1', role: 'boss', content: '开始', timestamp: 1, messageType: 'chat' },
];
const liveMessages: WorkerChatMessage[] = [
  { id: 'boss_1', role: 'boss', content: '开始', timestamp: 1, messageType: 'chat' },
  { id: 'runtime_1', role: 'worker', content: '正在读取文件', timestamp: 2, messageType: 'runtime' },
];
const mergedMessages = mergeWorkerChatMessages(historyMessages, liveMessages);

assert.deepEqual(mergedMessages.map((item) => item.id), ['boss_1', 'runtime_1']);

const parallelPrevious = session('running', [
  {
    call_id: 'call_a',
    sequence: 1,
    tool: 'read_file',
    args: { path: 'a.csv' },
    status: 'completed',
    result: 'A',
  },
]);
parallelPrevious.current_action!.action_id = 'act_a';
parallelPrevious.actions = [parallelPrevious.current_action!];
parallelPrevious.active_action_ids = ['act_a'];
parallelPrevious.selected_action_id = 'act_a';

const parallelIncoming = session('running', [
  {
    call_id: 'call_b',
    sequence: 1,
    tool: 'read_file',
    args: { path: 'b.csv' },
    status: 'completed',
    result: 'B',
  },
]);
parallelIncoming.current_action!.action_id = 'act_b';
parallelIncoming.current_action!.title = 'Inspect B';
parallelIncoming.actions = [parallelIncoming.current_action!];
parallelIncoming.active_action_ids = ['act_a', 'act_b'];
parallelIncoming.selected_action_id = 'act_b';
parallelIncoming.runtime_slots = [
  {
    slot_id: 'slot_b',
    action_id: 'act_b',
    slot_units: 1,
    status: 'running',
  },
];

const mergedParallel = mergeExecutionSessionSnapshots(
  parallelPrevious,
  parallelIncoming,
);
assert.deepEqual(
  mergedParallel.actions?.map((action) => action.action_id),
  ['act_a', 'act_b'],
);
assert.equal(mergedParallel.current_action?.action_id, 'act_b');
assert.equal(mergedParallel.actions?.[0].tool_calls?.[0].result, 'A');
assert.equal(mergedParallel.actions?.[1].tool_calls?.[0].result, 'B');
assert.deepEqual(mergedParallel.active_action_ids, ['act_a', 'act_b']);
