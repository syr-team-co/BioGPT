import assert from 'node:assert/strict';
import { continuationToolCalls, loadContinuationRuns, startPreparedTask } from '../src/pages/BioLab/TaskContinuationUtils';

const run = (id: string, intent = 'rerun', base?: string): any => ({
  action_id: 'a1', execution_run_id: id, execution_intent: intent, base_execution_run_id: base,
  version: 8, status: 'failed', title: 'Plot', instruction: 'Plot', action_hash: 'fresh-hash',
  tool_calls: [{call_id: 'repeated-id', sequence: 1, tool: 'read_file', args: {path: id}, status: 'completed', result: id}],
});
const first = run('r1', 'revise', 'old-edition');
const second = run('r2', 'resume', 'r1');
const current = run('r3', 'resume', 'r2');
const loaded: string[] = [];
const previous = await loadContinuationRuns(current, async id => {
  loaded.push(id); return {r1: first, r2: second}[id];
});
assert.deepEqual(loaded, ['r2', 'r1']);
assert.deepEqual(previous.map(r => r.execution_run_id), ['r1', 'r2']);
const calls = continuationToolCalls(current, previous);
assert.deepEqual(calls.map(c => c.sequence), [1, 2, 3]);
assert.deepEqual(calls.map(c => c.result), ['r1', 'r2', 'r3']);
assert.equal(new Set(calls.map(c => c.call_id)).size, 3, 'Same local call ids never overwrite prior runs');
assert.equal(calls[1].runLabel, 'Resume 1');
assert.deepEqual(current.tool_calls.map(c => c.sequence), [1], 'Display numbering never changes receipts');
assert.deepEqual(await loadContinuationRuns(run('r4'), async () => { throw new Error('Rerun must not fetch earlier calls'); }), []);
await assert.rejects(loadContinuationRuns(current, async () => run('r2', 'resume', 'r3')), /Invalid continuation history/);
await assert.rejects(loadContinuationRuns(current, async () => ({...second, action_id: 'other'})), /does not match/);
await assert.rejects(loadContinuationRuns(current, async () => { throw new Error('History unavailable'); }), /unavailable/);

const started: any[] = [];
await startPreparedTask({execution_session: {actions: [{...run('other'), action_id: 'other'},
  {...current, status: 'awaiting_confirmation'}], current_action: run('unrelated')}}, 'a1', async a => { started.push(a); });
assert.equal(started.length, 1, 'One click directly starts the prepared run');
assert.equal(started[0].execution_run_id, 'r3');
assert.equal(started[0].version, 8);
assert.equal(started[0].action_hash, 'fresh-hash');
await assert.rejects(startPreparedTask({execution_session: {current_action: {...current, action_id: 'other'}}}, 'a1', async () => { throw new Error('Do not dispatch wrong task'); }), /No startable continuation/);
await assert.rejects(startPreparedTask({execution_session: {current_action: {...current, status: 'awaiting_confirmation'}}}, 'a1', async () => { throw new Error('Stale confirmation'); }), /Stale confirmation/);
console.log('Resume one-click dispatch and continuous Tool Call history tests passed');
