import assert from 'node:assert/strict';
import { readWorkerTeamResponse } from '../src/pages/BioLab/workerTeamResponse.ts';

const success = { code: 200, data: { team_roster: [{ worker_id: 242 }] } };
assert.deepEqual(await readWorkerTeamResponse(Response.json(success)), success);

for (const status of [400, 404, 409, 500, 503]) {
  await assert.rejects(
    readWorkerTeamResponse(Response.json({ code: status, msg: 'Useful backend reason' }, { status })),
    { message: 'Useful backend reason' },
  );
}
for (const status of [200, 404, 500, 502]) {
  await assert.rejects(
    readWorkerTeamResponse(new Response('<!doctype html><h1>Proxy error</h1>', { status })),
    (error: Error) => error.message.includes(`HTTP ${status}`) &&
      !error.message.includes('Unexpected token') && !error.message.includes('<!doctype'),
  );
}
for (const payload of [null, [], 'wrong', {}]) {
  await assert.rejects(readWorkerTeamResponse(Response.json(payload)), /invalid API response|request failed/);
}
await assert.rejects(readWorkerTeamResponse(new Response(null, { status: 204 })), /HTTP 204/);
await assert.rejects(
  readWorkerTeamResponse(Response.json({ code: 200, msg: 'Not successful' }, { status: 500 })),
  /Not successful/,
);
console.log('Specialist team JSON success, backend errors and HTML/proxy failures passed');
