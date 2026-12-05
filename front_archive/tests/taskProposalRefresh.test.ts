import assert from 'node:assert/strict';
import { createTaskUpdateRefresher, taskProposalReceipt, taskUpdatesWithProposal } from '../src/pages/BioLab/TaskUpdateUtils';

async function main() {
  const receipt = taskProposalReceipt('project-A', { status: 'proposal_ready', action_id: 'act_T008',
    planning_run_id: 'proposal_new_ggsci' })!;
  assert.deepEqual(receipt, { projectPath: 'project-A', actionId: 'act_T008', planningRunId: 'proposal_new_ggsci' });
  assert.equal(taskProposalReceipt('project-A', { content: '修改草案已保存' }), null, 'Only a structured receipt invalidates proposal state');
  const old = { act_T008: { candidates: [], candidate_count: 0, planning_status: 'ready', planning_run_id: 'proposal_old_sci' } };
  assert.equal(taskUpdatesWithProposal(old, receipt).act_T008.planning_run_id, 'proposal_new_ggsci',
    'A new proposal is published even when the ready status did not change');
  const saved = taskProposalReceipt('project-A', {status:'plan_saved', action_id:'act_T008', planning_run_id:'saved-plan'})!;
  assert.equal(saved.applied, true);
  assert.equal(taskUpdatesWithProposal(old, saved).act_T008.planning_status, 'applied',
    'A directly saved plan must refresh the card without inventing an approval step');

  let hidden = false;
  const reads: Array<(value: string) => void> = [];
  const published: string[] = [];
  const refresh = createTaskUpdateRefresher({ isHidden: () => hidden,
    load: () => new Promise<string>(resolve => reads.push(resolve)), publish: value => published.push(value) });
  const first = refresh.refresh();
  refresh.invalidate(); refresh.invalidate();
  assert.equal(reads.length, 1, 'Invalidations coalesce while a read is in flight');
  reads[0]('proposal_old_sci');
  await first;
  assert.deepEqual(published, [], 'A late old read cannot overwrite the receipt hint');
  assert.equal(reads.length, 2, 'Invalidation triggers a follow-up read immediately, without waiting 10 seconds');
  reads[1]('proposal_new_ggsci');
  await Promise.resolve();
  assert.deepEqual(published, ['proposal_new_ggsci']);

  hidden = true;
  refresh.invalidate();
  assert.equal(reads.length, 2, 'Hidden documents do not issue background reads');
  hidden = false;
  const resumed = refresh.refresh(); // visibilitychange
  assert.equal(reads.length, 3, 'Returning to the document drains the pending invalidation');
  refresh.dispose(); reads[2]('old-project-response');
  await resumed;
  assert.deepEqual(published, ['proposal_new_ggsci'], 'Unmount/project switch rejects late responses');
  console.log('Proposal receipt identity, queued refresh and visibility tests passed');
}
void main().catch(error => { console.error(error); process.exitCode = 1; });
