import assert from 'node:assert/strict';
import { emptyMap, normalizeMap } from '../src/pages/SpecialistStudio/ProjectMapModel';

assert.deepEqual(Object.keys(emptyMap()).sort(), ['direction', 'map_version', 'milestones']);
const map = normalizeMap({ map_version: 3, direction: 'Deliver', phase: 'Old phase', current_task: 'Old task', next_step: 'Old next',
  milestones: [ { milestone_id: 'm1', title: 'QC', status: 'in_progress' },
    { milestone_id: 'm2', title: 'Report', status: 'completed', focused: true, completion_review: { status: 'accepted' } },
    { milestone_id: 'm3', title: 'Compare', status: 'in_progress', focused: false } ] });
assert.equal(map.milestones[0].focused, true);
assert.equal(map.milestones[1].focused, false);
assert.equal(map.milestones[2].focused, false);
assert.equal(map.milestones[1].completion_review?.status, 'accepted');
assert.equal('current_task' in map, false);
assert.equal('next_step' in map, false);
assert.equal('phase' in map, false);
console.log('Project Map model tests passed');
