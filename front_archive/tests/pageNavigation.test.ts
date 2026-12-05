import assert from 'node:assert/strict';
import { canonicalPath, legacyPageRedirect, pageDocumentTitle, RESEARCH_WORKSPACE, TASK_STUDIO, SPECIALIST_HUB } from '../src/routers/pageNavigation';

assert.equal(RESEARCH_WORKSPACE.label, 'Workerspace');
assert.equal(TASK_STUDIO.label, 'Studio');
assert.equal(SPECIALIST_HUB.label, 'Specialist Hub');
assert.equal(SPECIALIST_HUB.path, '/specialists');
for (const old of ['/', '/projects', '/projects/', '/biolab']) {
  assert.equal(canonicalPath(old), '/workerspace');
  assert.equal(legacyPageRedirect(old, '?project=Bladder_scRNA', '#details'), '/workerspace?project=Bladder_scRNA#details');
}
for (const old of ['/chat', '/chat/']) {
  assert.equal(canonicalPath(old), '/studio');
  assert.equal(legacyPageRedirect(old, '?id=123', '#messages'), '/studio?id=123#messages');
}
for (const current of ['/workerspace', '/studio', '/specialists', '/artifacts', '/settings']) {
  assert.equal(canonicalPath(current), current);
  assert.equal(canonicalPath(`${current}/`), current);
  assert.equal(legacyPageRedirect(current), undefined);
}
assert.equal(canonicalPath('/studio-other'), '/studio-other');
assert.equal(canonicalPath('/workerspace-other'), '/workerspace-other');
assert.equal(canonicalPath('/worker-center'), '/specialists');
assert.equal(pageDocumentTitle('/workerspace'), 'Research Workspace · BioGPT');
assert.equal(pageDocumentTitle('/studio'), 'Task Studio · BioGPT');
assert.equal(pageDocumentTitle('/specialists'), 'Specialist Hub · BioGPT');
assert.equal(pageDocumentTitle('/settings'), 'BioGPT · Specialist Platform');
console.log('Page names and legacy URL compatibility tests passed');
