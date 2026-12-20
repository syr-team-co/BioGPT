import assert from 'node:assert/strict';
import { taskUpdateView, taskPlanVersion, taskRunLabel, taskProposalReview } from '../src/pages/BioLab/TaskUpdateUtils';

assert.equal(taskPlanVersion({ delivery_version: 1, plan_version: 2, version: 9 }), 1, 'Internal revisions never change the display edition');
assert.equal(taskPlanVersion({ version: 2 }), 1, 'Legacy edition is derived by the server, never guessed from a lock revision');
assert.equal(taskRunLabel({ delivery_version: 1, plan_version: 2, version: 9, attempt_no: 3, execution_intent: 'resume' }), 'v1');
assert.equal(taskRunLabel({ delivery_version: 2, plan_version: 4, attempt_no: 4, execution_intent: 'rerun' }), 'v2');

const old = { execution_run_id: 'exe_old', status: 'completed', output_dir: 'runs/001' };
const base = { execution_run_id: 'exe_new', execution_intent: 'revise', run_history: [old] };
const discarded = { ...old, execution_run_id: 'discarded', outputs_discarded: true };
assert.equal(taskUpdateView({ ...base, status: 'failed', run_history: [discarded] }).retained, false);
assert.equal(taskUpdateView({ ...base, status: 'failed', run_history: [old, discarded] }).completed?.execution_run_id, 'exe_old');
for (const [status, label] of Object.entries({
  awaiting_confirmation: 'Update awaiting approval', confirmed: 'Update queued', queued_resources: 'Update queued',
  running: 'Update in progress', reviewing: 'Update in progress', failed: 'Update failed', needs_attention: 'Update needs review', cancelled: 'Update stopped',
})) {
  const action = { ...base, status };
  const view = taskUpdateView(action);
  assert.equal(view.retained, true);
  assert.equal(view.label, label);
  assert.equal(view.completed?.execution_run_id, 'exe_old');
  assert.equal(action.status, status, 'display cannot overwrite execution/locking status');
}
assert.equal(taskUpdateView({ ...base, status: 'completed' }).retained, false);
assert.equal(taskUpdateView({ ...base, status: 'cancelled', deleted: true }).retained, false, 'Recycling the whole card must still hide it');
assert.equal(taskUpdateView({ ...base, execution_intent: 'rerun', status: 'running' }).retained, true);
assert.equal(taskUpdateView({ ...base, execution_intent: 'rerun', status: 'failed' }).label, 'Rerun failed');
assert.equal(taskUpdateView({ ...base, run_history: [], status: 'failed' }).retained, false);
assert.equal(taskUpdateView({ ...base, action_status: 'running', status: 'success' }).label, 'Update in progress');
assert.equal(taskUpdateView({ ...base, status: 'running' }, {
  current_execution_run_id: 'different', completed_run: old,
  candidates: [{ action_id: 'x', execution_run_id: 'x1', output_dir: 'x', reason: 'related' }], candidate_count: 1,
}).candidateCount, 0, 'stale projection cannot suggest inputs for a different run');
const done = { ...base, status: 'completed', run_history: [old, { ...old, execution_run_id: 'exe_new' }] };
assert.equal(taskUpdateView(done).completed?.execution_run_id, 'exe_new');
for (const status of ['ready', 'stale', 'failed', 'blocked', 'running']) {
  const view = taskUpdateView(base, { current_execution_run_id: 'different', planning_status: status,
    planning_run_id: 'proposal_saved', planning_error: 'Task changed', candidates: [], candidate_count: 0 });
  assert.equal(view.planningStatus, status, 'Existing proposals remain discoverable across task run changes');
  assert.equal(view.planningRunId, 'proposal_saved');
  assert.equal(view.planningError, 'Task changed');
}
const draft = { status: 'ready', proposal: { reason: 'Add a comparison' } };
assert.equal(taskProposalReview({ draft, run: { status: 'completed', proposal_status: 'ready', can_apply: true } }).canApply, true);
for (const status of ['stale', 'failed', 'blocked', 'running', 'discarded', undefined]) {
  const review = taskProposalReview({ draft, run: { status: 'completed', proposal_status: status, can_apply: true,
    proposal_error: 'Refresh this proposal' } });
  assert.equal(review.canApply, false, 'Only a server-validated ready proposal can be applied');
  assert.equal(review.proposal, draft.proposal, 'Invalid drafts remain readable');
  assert.equal(review.error, 'Refresh this proposal');
}
assert.equal(taskProposalReview({ draft, run: { status: 'completed' } }).canApply, false,
  'Missing validation metadata must not enable Apply');
console.log('Task update display tests passed');
