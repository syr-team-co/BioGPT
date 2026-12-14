import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createTaskSourceResolver, type TaskSourceNode, type TaskSourceRun } from '../src/pages/BioLab/TaskLineageUtils';

const taskDisplaySources = (node: TaskSourceNode, all: TaskSourceNode[], run?: TaskSourceRun) =>
  createTaskSourceResolver(all)(node, run);

const chain = Array.from({ length: 5000 }, (_, i) => ({
  id: String(i), merged_into_action_id: String(i + 1), dependencies: ['upstream'],
}));
const lookup = createTaskSourceResolver(chain);
assert.deepEqual(lookup({ id: '5000', dependencies: ['first'] }), ['first', 'upstream']);
assert.deepEqual(lookup({ id: 'consumer', dependencies: ['0', '1', '4999'] }), ['5000']);
const cycle = createTaskSourceResolver([
  {id: 'p', merged_into_action_id: 'x'}, {id: 'x', merged_into_action_id: 'y'}, {id: 'y', merged_into_action_id: 'x'},
]);
assert.deepEqual(cycle({id: 'z', dependencies: ['p', 'y', 'x']}), ['x', 'y']);

const upstream: TaskSourceNode = { id: 'A' };
const extra: TaskSourceNode = { id: 'B' };
const other: TaskSourceNode = { id: 'C' };
const v1 = { execution_run_id: 'run1', plan_version: 1, input_refs: [{ producer_action_id: 'A' }] };
const v2 = { execution_run_id: 'run2', plan_version: 2, input_refs: [{ producer_action_id: 'B' }] };
const task: TaskSourceNode = {
  id: 'task', action_id: 'task', execution_run_id: 'run3',
  graph_baseline: { dependencies: ['A'], plan_version: 1 },
  dependencies: [], input_refs: [{ producer_action_id: 'task', producer_execution_run_id: 'run2' }],
  run_history: [v1, v2],
};
const nodes = [upstream, extra, other, task];
const original = JSON.stringify(nodes);
assert.deepEqual(taskDisplaySources(task, nodes), ['A'], 'Self-result revision retains fixed v1 edge');
assert.equal(JSON.stringify(nodes), original, 'Rendering must not change execution dependencies or history');
assert.deepEqual(taskDisplaySources({ ...task, input_refs: v2.input_refs }, nodes), ['A', 'B']);
assert.deepEqual(taskDisplaySources({ ...task, input_refs: [{ producer_action_id: 'C' }] }, nodes), ['A', 'C'],
  'v3 must not carry over the extra B edge from v2');
assert.deepEqual(taskDisplaySources(task, nodes, v2), ['A', 'B'], 'Selected history shows baseline + that run');
assert.deepEqual(taskDisplaySources(task, nodes, v1), ['A'], 'Current additions never leak into selected v1');
assert.deepEqual(taskDisplaySources(task, nodes, { execution_run_id: 'empty', input_refs: [] }), ['A']);
assert.deepEqual(taskDisplaySources({ ...task, dependencies: ['B'], input_refs: [] }, nodes), ['A'],
  'Explicit empty current inputs keep baseline, not stale scheduling dependencies');
assert.deepEqual(taskDisplaySources({ ...task, input_refs: undefined, dependencies: ['C'] }, nodes), ['A', 'C']);
assert.deepEqual(taskDisplaySources({ ...task, input_refs: [
  { producer_action_id: 'A' }, { producer_action_id: 'B' }, { producer_action_id: 'B' },
  { producer_action_id: 'task' }, { producer_action_id: null },
] }, nodes), ['A', 'B'], 'Deduplicate and exclude raw/self inputs');

// An empty v1 is still a frozen baseline: later versions cannot replace it.
const emptyBaseline = { ...task, graph_baseline: { dependencies: [] } };
assert.deepEqual(taskDisplaySources(emptyBaseline, nodes), []);
assert.deepEqual(taskDisplaySources(emptyBaseline, nodes, v2), ['B']);
assert.deepEqual(taskDisplaySources(emptyBaseline, nodes), []);

// Older server-owned histories supply only the earliest available original run.
const legacy = { ...task, graph_baseline: undefined, run_history: [
  { execution_run_id: 'foreign', source_action_id: 'another_task', plan_version: 1, input_refs: [{ producer_action_id: 'C' }] },
  { ...v2, plan_version: 4 }, { ...v1, plan_version: 2 },
] };
assert.deepEqual(taskDisplaySources(legacy, nodes), ['A']);
assert.deepEqual(taskDisplaySources({ ...legacy, run_history: [] }, nodes), [],
  'Do not fabricate a missing original source from unrelated history');
for (const execution_intent of ['revise', 'resume', 'rerun']) {
  assert.deepEqual(taskDisplaySources({ ...task, execution_intent }, nodes), ['A']);
}

// Actual task merges fold identities, exclude resulting self-edges, and retain
// the fixed baseline of the logical cards being combined.
const merged: TaskSourceNode = { id: 'merged' };
assert.deepEqual(taskDisplaySources(task, [...nodes, { ...upstream, merged_into_action_id: 'merged' }, merged]), ['merged']);
assert.deepEqual(taskDisplaySources(merged, [
  merged, { ...task, merged_into_action_id: 'merged' }, upstream,
]), ['A']);
assert.deepEqual(taskDisplaySources(merged, [
  merged, { ...task, merged_into_action_id: 'merged' }, { ...upstream, merged_into_action_id: 'merged' },
]), []);

// Optional read-only smoke check of deployed project metadata.
if (process.argv[2]) {
  const plan = JSON.parse(readFileSync(process.argv[2], 'utf8'));
  const actual = plan.nodes.find((node: any) => node.task_no === 'T009');
  assert.ok(actual?.graph_baseline, 'T009 fixed baseline has been projected');
  assert.ok(actual.graph_baseline.dependencies.includes('act_0a60b459827f44e4'), 'T008 remains baseline of T009');
  assert.ok(taskDisplaySources(actual, plan.nodes).includes('act_0a60b459827f44e4'));
  assert.ok(!actual.dependencies.includes('act_0a60b459827f44e4'), 'Baseline must not alter current runtime dependencies');
  console.log('Actual T009: fixed T008 source retained, current runtime dependencies unchanged');
}
console.log('Task graph baseline and per-version source tests passed');
