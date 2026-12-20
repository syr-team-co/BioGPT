import assert from 'node:assert/strict';
import { normalizeExecutionSessionAction } from '../src/pages/BioLab/BioLabRuntimeUtils';
import { canRejectTaskPlan, taskCardState, taskStartIssue, taskCurrentActivity, taskActivityCalls, taskResultSummary, taskFailureReason, taskVersionRecords, taskPlanSteps, applyTaskActivityDelta } from '../src/pages/BioLab/TaskCardPresentation';

const action = normalizeExecutionSessionAction({
  authority: 'mapcore', action_id: 'a1', task_no: 'T023', title: 'Revise manuscript', instruction: 'Use verified results',
  status: 'awaiting_confirmation', execution_mode: 'tool_loop', version: 4, delivery_version: 3,
  specialist_plan: ['Read sources', 'Update manuscript'], inputs: ['outputs/T008/report.md'],
  expected_outputs: ['report.md'], completion_criteria: ['Read and verify outputs'],
  code_provenance: { mode: 'self_written', references: [{ location: '/workspace/reference.R', source_type: 'file' }] },
  planned_skills: [{ location: '/workspace/skills/manuscript/SKILL.md', reason: 'Evidence-based writing' }],
})!;
assert.equal(canRejectTaskPlan({...action, version:1, delivery_version:1, run_history:[]}), true,
  'The first pending Plan can be rejected without an earlier result');
assert.equal(canRejectTaskPlan({...action, run_history:[]}), true, 'Later pending Plans also need no fallback');
for (const status of ['running', 'paused', 'confirmed', 'completed', 'failed', 'interrupted']) {
  assert.equal(canRejectTaskPlan({...action, status}), false, status);
}
assert.equal(canRejectTaskPlan({...action, runtime_active:true}), false);
assert.equal(canRejectTaskPlan({...action, execution_run_id:'run1'}), false);
assert.equal(canRejectTaskPlan({...action, authority:undefined}), false);
const graph = {nodes:[{id:'a1',execution_run_id:'r2'}],edges:[{source:'a0',target:'a1'}]};
assert.equal(applyTaskActivityDelta(graph, {r1:{run_id:'r1'}}), graph, 'Old Run progress is ignored');
const updated = applyTaskActivityDelta(graph, {r2:{run_id:'r2'}});
assert.equal(updated.edges, graph.edges);
assert.deepEqual(updated.nodes[0].activity, {run_id:'r2'});
assert.equal(applyTaskActivityDelta(updated, {r2:{run_id:'r2'}}), updated, 'No needless graph rerender');
const receipt = {call_id:'c2',sequence:2,tool:'inspect_files',status:'completed'};
const finished = applyTaskActivityDelta(updated, {r2:{run_id:'r2',latest_call:receipt}});
for (const late of [undefined, {...receipt,sequence:1}, {...receipt,status:'running'}]) {
  assert.equal(applyTaskActivityDelta(finished, {r2:{run_id:'r2',latest_call:late}}), finished, 'A late update must not roll back progress');
}
assert.equal(taskActivityCalls({...action, execution_run_id:'r2', tool_calls:[{...receipt,args:{},status:'running'}],
  activity:finished.nodes[0].activity}).latest?.status,'completed');
assert.match(taskResultSummary({...action, result_digest:{direct_answer:'Reached the step limit for this turn; tell me how to continue.'}}), /No result explanation/);
assert.equal(taskStartIssue(action), '', 'MapCore must use a fresh start-preview, not a removed legacy action_hash');
assert.equal(action.planned_skills?.[0].display_name, 'manuscript');
assert.equal(action.planned_skills?.[0].location, '/workspace/skills/manuscript/SKILL.md');
assert.equal(action.code_provenance?.references?.[0].locator, '/workspace/reference.R');
assert.match(taskStartIssue({ ...action, authority: undefined }), /verification/);
assert.equal(taskStartIssue({ ...action, authority: undefined, action_hash: 'hash', dependency_resolution_version: 1 }), '');
assert.match(taskStartIssue({ ...action, specialist_plan: [] }), /incomplete/);
assert.equal(taskStartIssue({ ...action, expected_outputs: [], completion_criteria: [] }), '');
assert.match(taskStartIssue({ ...action, authority: undefined, expected_outputs: [] }), /incomplete/);
assert.match(taskStartIssue({ ...action, unmet_dependencies: ['T008'] }), /T008/);
assert.match(taskStartIssue({ ...action, execution_mode: 'frozen_notebook' }), /legacy notebook/);
for (const status of ['running', 'paused', 'stopping', 'reviewing', 'queued_resources', 'confirmed', 'queued', 'interrupted', 'cancelled']) {
  assert.equal(taskCardState({ status }).phase, 'during', status);
}
for (const status of ['completed', 'failed', 'needs_attention']) {
  assert.equal(taskCardState({ status }).phase, 'after', status);
}
assert.equal(taskCardState({ status: 'reviewing' }).label, 'Running', 'Evidence review is an internal step, not another card phase');
const publicationBlocked = normalizeExecutionSessionAction({...action, status:'needs_attention',
  publication_status:'blocked', publication_error:'Destination changed', summary:'Publication blocked: Destination changed'})!;
assert.equal(taskCardState(publicationBlocked).label, 'Publication blocked');
assert.equal(taskCardState(publicationBlocked).phase, 'after');
assert.equal(taskFailureReason(publicationBlocked), 'Publication blocked: Destination changed');
assert.equal(taskCardState({ status: 'running', pause_requested: true }).label, 'Pausing');
assert.equal(taskCardState({ status: 'paused' }).label, 'Paused');
assert.equal(taskCardState({ status: 'awaiting_confirmation' }).label, 'Awaiting confirmation');
assert.match(taskCurrentActivity({ ...action, status: 'reviewing' }), /confirmed plan/);
assert.match(taskCurrentActivity({ ...action, status: 'running', tool_calls: [{
  call_id: 'c3', sequence: 3, tool: 'read_file', args: {}, status: 'completed',
}] }), /next step/);
const preview = {run_id:'r1', latest_call:{call_id:'c2', sequence:2, tool:'run_shell', status:'running', description:'Plot threshold response'},
  last_completed_call:{call_id:'c1', sequence:1, tool:'read_file', status:'completed', description:'Read score table'}};
assert.equal(taskCurrentActivity({...action, status:'running', execution_run_id:'r1', activity:preview}), 'Plot threshold response');
assert.equal(taskActivityCalls({...action, execution_run_id:'r1', activity:preview}).completed?.description, 'Read score table');
assert.equal(taskActivityCalls({...action, execution_run_id:'r2', activity:preview}).latest, undefined, 'An old Run cannot supply new progress');
assert.equal(taskActivityCalls({...action, tool_calls:[{call_id:'x',sequence:1,tool:'run_shell',args:{},status:'completed',exit_code:1}]}).completed, undefined);
assert.deepEqual(taskVersionRecords({...action, run_history: [
  {execution_run_id:'v1early',status:'failed',delivery_version:1,started_at:'2026-01-01'},
  {execution_run_id:'v1latest',status:'completed',delivery_version:1,started_at:'2026-01-03'},
  {execution_run_id:'v2rejected',status:'completed',delivery_version:2,outputs_discarded:true},
  {execution_run_id:'v3',status:'completed',delivery_version:3},
]}).map(r => r.execution_run_id), ['v1latest']);
assert.deepEqual(taskPlanSteps({...action, specialist_plan:['Read input', ' ', {title:'', description:''}, {title:'Plot', description:'Compare thresholds'}]}), ['Read input', 'Plot — Compare thresholds']);
assert.deepEqual(taskPlanSteps({...action, specialist_plan:[' ']}), ['Use verified results']);
assert.match(taskResultSummary({...action, summary:'Tool Call loop succeeded. 5 calls recorded.'}), /No result explanation/);
assert.equal(taskResultSummary({...action, result_digest:{direct_answer:'Trends remain stable.'}, summary:'Transport log'}), 'Trends remain stable.');
assert.equal(taskFailureReason({...action, error:'Connection failed', result_digest:{direct_answer:'Old successful result'}}), 'Connection failed');
assert.equal(normalizeExecutionSessionAction({ ...action, result_digest: { conclusion: 'Actual result' } })?.result_digest?.direct_answer, 'Actual result');
console.log('Task presentation, MapCore start readiness and location-based Skills passed');
