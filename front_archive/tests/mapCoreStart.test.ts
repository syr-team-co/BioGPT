import assert from 'node:assert/strict';
import { verifyMapCoreStart } from '../src/pages/BioLab/MapCoreActions';
import type { ExecutionSessionAction } from '../src/pages/BioLab/BioLabTypes';

const action = { authority: 'mapcore', action_id: 'task-22', version: 4 } as ExecutionSessionAction;
const preview = { snapshot: { action_id: 'task-22', action_version: 4 }, approval_hash: 'verified-input-snapshot' };
const originalFetch = globalThis.fetch;
const requests: URL[] = [];
let responseBody: any = { code: 200, data: preview };
let httpStatus = 200;
globalThis.fetch = async (url, options) => {
  assert.ok(!options?.method || options.method === 'GET', 'Verification must not run or mutate tasks');
  requests.push(new URL(String(url)));
  return new Response(JSON.stringify(responseBody), { status: httpStatus });
};
try {
  assert.equal(await verifyMapCoreStart('http://localhost:5000', '/app/files/project with spaces', action), preview.approval_hash,
    'Start obtains its receipt directly, without waiting for a modal confirmation');
  assert.equal(requests.length, 1);
  assert.equal(requests[0].pathname, '/api/mapcore/start-preview');
  assert.equal(requests[0].searchParams.get('project_path'), '/app/files/project with spaces');
  assert.equal(requests[0].searchParams.get('action_id'), action.action_id);
  assert.equal(await verifyMapCoreStart('', '', { ...action, authority: undefined }), undefined);
  assert.equal(requests.length, 1, 'Legacy confirmation does not request a MapCore receipt');

  responseBody = { code: 200, data: { ...preview, snapshot: { ...preview.snapshot, action_version: 5 } } };
  await assert.rejects(verifyMapCoreStart('http://localhost:5000', '/test', action), /Task changed/);
  responseBody = { code: 200, data: { ...preview, snapshot: { ...preview.snapshot, action_id: 'other-task' } } };
  await assert.rejects(verifyMapCoreStart('http://localhost:5000', '/test', action), /Task changed/);
  for (const hash of [undefined, null, '', ' ', 123]) {
    responseBody = { code: 200, data: { ...preview, approval_hash: hash } };
    await assert.rejects(verifyMapCoreStart('http://localhost:5000', '/test', action), /Unable to verify/);
  }
  responseBody = { code: 409, msg: 'Inputs changed' };
  httpStatus = 409;
  await assert.rejects(verifyMapCoreStart('http://localhost:5000', '/test', action), /Inputs changed/);
  globalThis.fetch = async () => { throw new Error('Network unavailable'); };
  await assert.rejects(verifyMapCoreStart('http://localhost:5000', '/test', action), /Network unavailable/);
} finally {
  globalThis.fetch = originalFetch;
}
console.log('One-click MapCore start preserves identity, version and input verification');
