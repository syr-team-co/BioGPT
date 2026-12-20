import assert from 'node:assert/strict';
import { ChatHistoryRequests, executionSessionWorkerIdentity, taskWorkerIdentity, specialistChatRunProgressText, specialistChatFailureText } from '../src/pages/BioLab/WorkerChatStateUtils';
import { normalizeExecutionSessionDetails } from '../src/pages/BioLab/BioLabRuntimeUtils';

const scope = 'roster:member_robin';
assert.equal(specialistChatFailureText({result: {content: 'Invalid tool response. No tool was executed.'}}, 'bad JSON'),
  'Invalid tool response. No tool was executed.', 'Do not replace the verified diagnosis with a generic error');
assert.equal(specialistChatFailureText({}, 'Connection timed out'), 'Specialist reply failed: Connection timed out');
assert.equal(specialistChatRunProgressText({status:'running', activityMessage:'正在保存任务规划…'}), '正在保存任务规划…');
assert.equal(specialistChatRunProgressText({status:'running', partialContent:'已核验回复', activityMessage:'正在保存任务规划…'}), '已核验回复');
assert.equal(specialistChatRunProgressText({status:'queued'}), 'Queued for Specialist…');
assert.equal(specialistChatRunProgressText({status:'running', activityStep:3,
  activityMessage:'Codex is generating a response.', startedAt:'2026-11-03T00:00:00Z'},
  Date.parse('2026-11-03T00:00:42Z')), 'Round 3 · Codex is generating a response. · 42s elapsed');
assert.equal(specialistChatRunProgressText({status:'running', partialContent:'Verified final',
  activityStep:3, startedAt:'invalid'}), 'Verified final');
const worker = { sourceScopeKey: scope, workerId: 239, workerType: 'R', rosterEntryId: 'member_robin', workerName: 'Robin' };
const oldSession = normalizeExecutionSessionDetails({ session_id: 'exec_239', worker_id: 239, worker_type: 'R' });
assert.equal(executionSessionWorkerIdentity(worker, oldSession)?.scopeKey, scope);
assert.equal(executionSessionWorkerIdentity({ ...worker, rosterEntryId: undefined }, oldSession)?.scopeKey, scope);
const normalized = normalizeExecutionSessionDetails({ session_id: 'exec_239', worker_id: 239, worker_type: 'R', roster_entry_id: 'member_robin', worker_name: 'Robin' });
assert.equal(normalized?.roster_entry_id, 'member_robin');
assert.equal(executionSessionWorkerIdentity(worker, normalized)?.workerName, 'Robin');

// Imported/automated projects can have a valid execution session and no team roster.
const card = { selected_worker_id: '239', selected_worker_name: 'Robin', worker_type: 'R', execution_session_id: 'exec_239' };
const direct = taskWorkerIdentity(card);
assert.equal(direct?.scopeKey, 'worker:239');
assert.equal(direct?.workerId, 239);
assert.equal(direct?.workerType, 'R', 'Never send a worker:<id> scope as worker_type');
assert.equal(direct?.scopeKey, executionSessionWorkerIdentity(direct, oldSession)?.scopeKey);
assert.equal(taskWorkerIdentity({ ...card, selected_roster_entry_id: 'member_robin' })?.scopeKey, scope);
assert.equal(taskWorkerIdentity(card, {worker_id:239, roster_entry_id:'other', worker_type:'R'})?.scopeKey,
  'worker:239', 'A later roster entry must not overwrite the original session identity');
assert.equal(taskWorkerIdentity({...card, selected_worker_id:242})?.scopeKey, 'worker:242');
assert.equal(taskWorkerIdentity({worker_type:'R'}, {worker_id:239, roster_entry_id:'member_robin', worker_type:'R'})?.scopeKey, scope);

const requests = new ChatHistoryRequests();
const key = `project:${scope}`;
const first = requests.begin(key)!;
assert.equal(requests.begin(key), null, 'opening repeatedly must not duplicate history requests');
assert.equal(requests.begin(key, true), null, 'Refresh must not overlap an in-flight read');
requests.cancel(key); // sending while history loads invalidates the read
assert.equal(first.signal.aborted, true);
assert.equal(requests.isCurrent(key, first), false, 'late history cannot reset sending/loading state');
const second = requests.begin(key)!;
requests.finish(key, first, true);
assert.equal(requests.isCurrent(key, second), true, 'a stale finalizer cannot clear a newer request');
requests.finish(key, second, true);
assert.equal(requests.begin(key), null, 'recently loaded history uses the cache');
const refresh = requests.begin(key, true)!;
refresh.abort(); // deadline
requests.finish(key, refresh, false);
assert.ok(requests.begin(key, true), 'timeout must release the request for retry');
requests.reset();
assert.ok(requests.begin(key), 'project reset releases all stale state');
console.log('Worker chat identity, race, deduplication and timeout checks passed');
