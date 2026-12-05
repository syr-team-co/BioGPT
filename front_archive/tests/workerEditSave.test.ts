import assert from 'node:assert/strict';
import { workerEditChanges } from '../src/pages/WorkerCenter/workerEditSave';

const baseline = {
  worker_name: 'CliExpert', worker_type: 'python', persona_prompt: 'Clinical analyst',
  is_saved: true, docker_image_id: 'saved:v1', tool_notes: 'Installed tools\n',
  experience_pack: 'Verified memories\n',
};

// Directly entering a lazy document tab must not send an empty identity PATCH.
assert.deepEqual(workerEditChanges({ tool_notes: 'Installed tools\nNew note\n' }, baseline, false), {
  profile: {}, documents: [{ field: 'tool_notes', path: 'TOOLS.md', content: 'Installed tools\nNew note\n' }],
});
assert.deepEqual(workerEditChanges(baseline, baseline, false), { profile: {}, documents: [] });
assert.deepEqual(workerEditChanges({ ...baseline, experience_pack: 'New memory' }, baseline, false), {
  profile: {}, documents: [{ field: 'experience_pack', path: 'MEMORY.md', content: 'New memory' }],
});

// An unloaded/failed document must never be replaced with a placeholder/empty value.
assert.deepEqual(workerEditChanges({ tool_notes: '', experience_pack: '' }, { worker_name: 'CliExpert' }, false), {
  profile: {}, documents: [],
});
// An unchanged tab must not overwrite a newer edit made in the Workspace file tree.
assert.deepEqual(workerEditChanges({ ...baseline, worker_name: 'Renamed' }, baseline, false), {
  profile: { worker_name: 'Renamed' }, documents: [],
});
// Deliberately clearing a loaded document or an optional image selection is supported.
assert.deepEqual(workerEditChanges({ ...baseline, tool_notes: '', docker_image_id: undefined }, baseline, false), {
  profile: { docker_image_id: '' }, documents: [{ field: 'tool_notes', path: 'TOOLS.md', content: '' }],
});
assert.deepEqual(workerEditChanges({ ...baseline, persona_prompt: 'Updated role', experience_pack: '\n' }, baseline, false), {
  profile: { persona_prompt: 'Updated role' }, documents: [{ field: 'experience_pack', path: 'MEMORY.md', content: '\n' }],
});
assert.deepEqual(workerEditChanges(baseline, { tool_notes: '', experience_pack: '' }, true), {
  profile: { worker_name: 'CliExpert', worker_type: 'python', persona_prompt: 'Clinical analyst', is_saved: true, docker_image_id: 'saved:v1' },
  documents: [
    { field: 'tool_notes', path: 'TOOLS.md', content: baseline.tool_notes },
    { field: 'experience_pack', path: 'MEMORY.md', content: baseline.experience_pack },
  ],
});
console.log('Specialist edit change-only saves, lazy tabs, unloaded documents and creation passed');
