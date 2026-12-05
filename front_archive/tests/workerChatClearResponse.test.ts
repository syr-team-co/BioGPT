import assert from 'node:assert/strict';
import { readChatClearResponse } from '../src/pages/BioLab/workerChatClearResponse.ts';

const success = { code: 200, data: { messages: [] } };
assert.deepEqual(await readChatClearResponse(Response.json(success)), success);
for (const status of [409, 500, 503]) {
  await assert.rejects(readChatClearResponse(Response.json({
    code: status, msg: 'Identity could not be verified. No chat history was deleted.',
  }, { status })), /Identity could not be verified/);
}
for (const status of [200, 500, 502]) {
  await assert.rejects(readChatClearResponse(new Response('<!doctype html>', { status })),
    (error: Error) => error.message.includes(`HTTP ${status}`) && !error.message.includes('Unexpected token'));
}
await assert.rejects(readChatClearResponse(Response.json({
  code: 409, msg: 'Specialist binding could not be resolved.',
  data: { reason: 'Refresh the project team and retry.' },
}, { status: 409 })), /Refresh the project team and retry/);
await assert.rejects(readChatClearResponse(Response.json({
  code: 503, msg: 'Gateway could not prepare the command.',
  data: { reason: 'Private SQL diagnostics' },
}, { status: 503 })), (error: Error) => !error.message.includes('Private SQL'));
for (const payload of [null, [], {}, 'wrong']) {
  await assert.rejects(readChatClearResponse(Response.json(payload)), /Clear Specialist chat failed/);
}
await assert.rejects(readChatClearResponse(new Response(null, { status: 204 })), /HTTP 204/);
console.log('Chat clear success, binding errors, incomplete cleanup and HTML failures passed');
