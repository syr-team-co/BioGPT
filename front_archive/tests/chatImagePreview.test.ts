import assert from 'node:assert/strict';
import { loadChatImagePreview, resolveChatImagePath } from '../src/pages/BioLab/ChatImagePreviewUtils';

const project = '/mock/project';
const relative = 'outputs/T037_共表达基因程序/module_location_variation/图.png';
const resolved = `${project}/${relative}`;
assert.equal(resolveChatImagePath(relative, project + '/'), resolved);
assert.equal(resolveChatImagePath('./' + relative, project), resolved);
assert.equal(resolveChatImagePath('/workspace/project_data/' + relative, project), resolved);
assert.equal(resolveChatImagePath(relative, 'D:\\project\\'), 'D:/project/' + relative);
for (const path of ['D:\\project\\figure.png', '/mnt/d/project/figure.png', '/srv/project/figure.png', 'https://example.test/figure.png']) {
  assert.equal(resolveChatImagePath(path, project), path, 'Absolute paths and URLs are not prefixed with a project');
}

const originalFetch = globalThis.fetch;
const requests: Array<{url:string; signal?:AbortSignal | null}> = [];
let status = 200;
let body: unknown = {code:200, data:{type:'image', imgResult:'/file/mock/图.png', downloadUrl:'/file/mock/图.png?n=download'}};
globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
  requests.push({url:String(input), signal:init?.signal});
  if (init?.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  return new Response(JSON.stringify(body), {status});
}) as typeof fetch;
try {
  for (const base of ['', undefined]) {
    const result = await loadChatImagePreview(resolved, base);
    assert.equal(result.previewUrl, '/file/mock/图.png');
    assert.equal(result.openUrl, '/file/mock/图.png?n=download');
    const url = new URL(requests.at(-1)!.url, 'http://same-origin.test');
    assert.equal(url.pathname, '/api/files/preview');
    assert.equal(url.searchParams.get('path'), resolved, 'Chinese project paths survive URL encoding');
  }
  assert.equal(requests.length, 2, 'An empty/omitted API base must still send a same-origin request');
  const remoteApi = await loadChatImagePreview(resolved, 'https://backend.test///');
  assert.ok(requests.at(-1)!.url.startsWith('https://backend.test/api/files/preview?'));
  assert.equal(remoteApi.previewUrl, 'https://backend.test/file/mock/图.png');
  assert.equal(remoteApi.openUrl, 'https://backend.test/file/mock/图.png?n=download');
  const count = requests.length;
  for (const base of ['', 'https://backend.test']) {
    const url = 'https://images.test/figure.png?version=2';
    assert.deepEqual(await loadChatImagePreview(url, base), {previewUrl:url, openUrl:url});
  }
  assert.equal(requests.length, count, 'Web image URLs never go through the local-file preview API');
  const controller = new AbortController();
  await loadChatImagePreview(resolved, '', controller.signal);
  assert.equal(requests.at(-1)!.signal, controller.signal);
  controller.abort();
  await assert.rejects(loadChatImagePreview(resolved, '', controller.signal), {name:'AbortError'});
  await assert.rejects(loadChatImagePreview('', ''), /No image path/);
  status = 404;
  await assert.rejects(loadChatImagePreview(resolved, ''), /HTTP 404/);
  status = 200;
  body = {code:409, data:null};
  await assert.rejects(loadChatImagePreview(resolved, ''), /code 409/);
  body = {type:'pdf', imgResult:null};
  await assert.rejects(loadChatImagePreview(resolved, ''), /No image/);
  body = {type:'image', imgResult:'   '};
  await assert.rejects(loadChatImagePreview(resolved, ''), /No image/);
  body = {type:'image', imgResult:'https://cdn.test/image.png', downloadUrl:'https://cdn.test/download.png'};
  assert.deepEqual(await loadChatImagePreview(resolved, 'https://backend.test'), {
    previewUrl:'https://cdn.test/image.png', openUrl:'https://cdn.test/download.png',
  });
  console.log('Chat image preview: same-origin requests, Chinese paths, remote URLs, API prefixes, aborts and errors passed');
} finally {
  globalThis.fetch = originalFetch;
}
