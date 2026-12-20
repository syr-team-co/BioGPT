import assert from 'node:assert/strict';
import { receiptCursor } from '../src/pages/BioLab/ReceiptCursor';
const old = { sequence: 1, call_id: 'a', status: 'completed', result: 'saved' };
const pending = { sequence: 2, call_id: 'b', status: 'running' };
const session: any = { session_id: 'S', current_action: { action_id: 'A', authority: 'mapcore',
  execution_run_id: 'R', tool_calls: [old, pending] } };
assert.equal(receiptCursor(session, 'S', 'B'), undefined);
assert.equal(receiptCursor(session, 'other', 'A'), undefined);
const cursor = receiptCursor(session, 'S', 'A')!;
assert.equal(cursor.params.after_sequence, '1');
const next = structuredClone(session);
Object.assign(next.current_action, { tool_calls: [{ ...pending, status: 'completed' }], tool_calls_after: 1, tool_call_count: 2 });
assert.throws(() => cursor.restore({ ...next, session_id: 'stale' }));
cursor.restore(next);
assert.equal(next.current_action.tool_calls[0].result, 'saved');
assert.equal(next.current_action.tool_calls[1].status, 'completed');
assert.equal(session.current_action.tool_calls[1].status, 'running');
console.log('Tool call receipts: terminal prefix, stale session and mutable tail passed');
