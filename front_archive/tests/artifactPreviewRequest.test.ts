import assert from 'node:assert/strict';
import {loadArtifactPreview, PreviewRequestGate} from '../src/pages/BioLab/ArtifactPreviewUtils';

const originalFetch = globalThis.fetch;
let status = 200;
let body: unknown = {code:200, data:{type:'image', imgResult:'/file/图.png', downloadUrl:'/file/图.png?download=1'}};
globalThis.fetch = (async (_input, init) => {
  if (init?.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  return new Response(JSON.stringify(body), {status});
}) as typeof fetch;
try {
  const image = await loadArtifactPreview('/project/图.png', 'https://api.test/');
  assert.equal(image.imgResult, 'https://api.test/file/图.png');
  assert.equal(image.downloadUrl, 'https://api.test/file/图.png?download=1');
  status = 409;
  body = {code:409, msg:'Permission denied: protected path', data:null};
  await assert.rejects(loadArtifactPreview('/project/图.png'), /HTTP 409.*Permission denied/);
  status = 200;
  await assert.rejects(loadArtifactPreview('/project/图.png'), /code 409.*Permission denied/);
  body = {code:200, data:null};
  await assert.rejects(loadArtifactPreview('/project/图.png'), /no usable file preview/);
  globalThis.fetch = (async () => new Response('<html>Proxy unavailable</html>', {status:502})) as typeof fetch;
  await assert.rejects(loadArtifactPreview('/project/图.png'), /HTTP 502/);

  const gate = new PreviewRequestGate();
  const old = gate.begin();
  const latest = gate.begin();
  assert.ok(old.signal.aborted);
  assert.equal(gate.isCurrent(old), false, 'Stale success/error/finally cannot update current preview');
  assert.equal(gate.isCurrent(latest), true);
  gate.cancel();
  assert.ok(latest.signal.aborted);
  assert.equal(gate.isCurrent(latest), false, 'Closing, unmounting or changing project invalidates pending work');
  assert.equal(gate.isCurrent(gate.begin()), true, 'A closed preview can be reopened');
  console.log('Shared preview request: URL normalization, actual errors, stale responses, close/reset cancellation passed');
} finally {
  globalThis.fetch = originalFetch;
}
