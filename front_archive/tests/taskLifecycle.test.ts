import assert from 'node:assert/strict';
import { authoritativeActionNodeStatus, canRecycleExecutionAction, isTaskCanvasVisible, taskMergeUnavailableReason, taskPauseLabel } from '../src/pages/BioLab/TaskLifecycleUtils';

assert.equal(taskPauseLabel({ status: 'running', pause_requested: true }), 'Pausing');
assert.equal(taskPauseLabel({ status: 'running', pause_state: 'paused', pause_requested: true }), 'Paused');
assert.equal(taskPauseLabel({ status: 'completed', pause_state: 'paused' }), '');
assert.equal(isTaskCanvasVisible({ action_status: 'cancelled', stop_requested_at: 'now' }), true, 'Stopping retains the card');
assert.equal(isTaskCanvasVisible({ action_status: 'cancelled', stop_requested_at: 'now', deleted: true }), false, 'Only explicit deletion hides it');

for (const status of ['awaiting_confirmation', 'completed', 'failed', 'needs_attention', 'cancelled']) {
  assert.equal(canRecycleExecutionAction({ status }), true, status);
}
for (const status of ['confirmed', 'queued_resources', 'queued', 'running', 'reviewing', '']) {
  assert.equal(canRecycleExecutionAction({ status }), false, status);
}
assert.equal(canRecycleExecutionAction({ status: 'success', action_status: 'cancelled' }), true);
assert.equal(canRecycleExecutionAction({ status: 'completed', action_status: 'running' }), false);
assert.equal(canRecycleExecutionAction({ status: 'cancelled', deleted: true }), false);

// T012 v3 was cancelled, then v4 became an unconfirmed resume. Old run events
// and local caches must not hide or recolour the new Action version.
const resumed = { action_status: 'awaiting_confirmation', status: 'proposed' };
assert.equal(authoritativeActionNodeStatus(resumed), 'proposed');
assert.equal(isTaskCanvasVisible(resumed, 'cancelled'), true);
assert.equal(isTaskCanvasVisible(resumed, 'running'), true);
assert.equal(isTaskCanvasVisible({ ...resumed, deleted: true }, 'proposed'), false);
assert.equal(isTaskCanvasVisible({ ...resumed, merged_into_action_id: 'main' }, 'proposed'), false);
assert.equal(isTaskCanvasVisible({ action_status: 'cancelled' }, 'proposed'), false);
assert.equal(isTaskCanvasVisible({ action_status: 'cancelled' }, 'cancelled', true), true);
assert.equal(isTaskCanvasVisible({ action_status: 'cancelled', merged_sources: [{}] }), true);
assert.equal(isTaskCanvasVisible({ status: 'cancelled' }), false, 'Legacy nodes still respect their display status');
assert.equal(authoritativeActionNodeStatus({ action_status: 'running' }), 'running');
assert.equal(authoritativeActionNodeStatus({ action_status: 'completed' }), 'success');
assert.equal(authoritativeActionNodeStatus({}), undefined);
assert.equal(taskMergeUnavailableReason({ latest_status: 'cancelled' }), '');
assert.equal(taskMergeUnavailableReason({ latest_status: 'cancelled', action_status: 'awaiting_confirmation' }), 'A plan is awaiting approval; merging is unavailable');
assert.equal(taskMergeUnavailableReason({ latest_status: 'running' }), 'This task is queued or running. Stop it first.');
assert.equal(taskMergeUnavailableReason({ latest_status: 'completed', merge_operation_id: 'op1' }), 'Merge is still in progress');
assert.equal(taskMergeUnavailableReason({ latest_status: 'completed', file_error: 'missing' }), 'Task files need review');
console.log('Task lifecycle tests passed');
