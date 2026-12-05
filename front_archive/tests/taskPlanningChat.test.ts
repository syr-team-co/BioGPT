import assert from 'node:assert/strict';
import { taskPlanningForScope, taskPlanningPrefill, taskPlanningRequest } from '../src/pages/BioLab/TaskPlanningChatUtils';
const context = { action_id: 'act_exact', expected_action_version: 7, operation: 'modify' as const,
  task_no: 'T016', title: 'Example', worker: { worker_id: 42 }, plan: { status: 'completed' } };
assert.deepEqual(taskPlanningRequest(context), { action_id: 'act_exact', expected_action_version: 7, operation: 'modify' });
assert.equal(taskPlanningPrefill(context), 'Please modify T016: ');
assert.match(taskPlanningPrefill({ ...context, operation: 'regenerate' }), /T016.*Task Plan.*select Run/);
assert.doesNotMatch(taskPlanningPrefill({ ...context, operation: 'regenerate' }), /draft.*approval|Review changes/);
assert.equal(taskPlanningForScope(null, undefined), null);
assert.equal(taskPlanningForScope(null, 'worker:42'), null);
const pending = { scopeKey: 'worker:42', context };
assert.equal(taskPlanningForScope(pending, undefined), null);
assert.equal(taskPlanningForScope(pending, 'worker:43'), null);
assert.equal(taskPlanningForScope(pending, 'worker:42'), pending);
console.log('Task modification Chat context tests passed');
