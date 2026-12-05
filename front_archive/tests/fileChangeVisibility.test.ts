import assert from 'node:assert/strict';
import { visibleFileChanges } from '../src/pages/BioLab/FileChangeVisibility';

const change = (kind: string, status: string) => ({
  operation_id: `${kind}-${status}`, status, authority: 'mapcore', managed_change: true,
  requested_by: { kind },
});
const cardChanges = ['pending', 'queued', 'running', 'succeeded', 'failed'].map(s => change('human', s));
const specialistChanges = ['pending', 'queued', 'running', 'succeeded', 'cancelled'].map(s => change('specialist', s));
const all = [...cardChanges, ...specialistChanges];
assert.deepEqual(visibleFileChanges(all, false, true).map(c => c.operation_id), [
  'specialist-pending', 'specialist-queued', 'specialist-running',
], 'Task-card commands never reappear under Chat, including during execution');
assert.equal(visibleFileChanges([change('human', 'succeeded')], false, true).length, 0,
  'The completed T006 recycle receipt must not keep a Chat panel visible');
assert.equal(visibleFileChanges([change('specialist', 'succeeded')], false, true).length, 0,
  'Completed Chat operations also belong in history');
assert.deepEqual(visibleFileChanges(all, true, true), all,
  'File history retains every receipt for inspection and restore');
assert.deepEqual(visibleFileChanges(cardChanges), cardChanges,
  'Non-Chat controls keep their own operation previews/status');
assert.equal(visibleFileChanges([{ status: 'pending' }], false, true).length, 1,
  'Legacy scope-filtered Chat proposals still work');
assert.equal(visibleFileChanges([{ status: 'pending', authority: 'mapcore' }], false, true).length, 0,
  'Unknown origin is not assumed to be a Chat proposal');
console.log('File-change Chat visibility tests passed');
