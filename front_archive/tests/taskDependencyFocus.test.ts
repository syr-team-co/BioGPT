import assert from 'node:assert/strict';
import { taskDependencyFocus, taskDependencyEdges, taskLinkDirection, taskLinkMotion, taskLinkOpacity } from '../src/pages/BioLab/TaskDependencyFocus';

const links = [
  { id: 'a-b', source: 'a', target: 'b' },
  { id: 'b-c', source: 'b', target: 'c' },
  { id: 'b-d', source: 'b', target: 'd' },
  { id: 'c-e', source: 'c', target: 'e' },
  { id: 'x-y', source: 'x', target: 'y' },
  { id: 'b-b', source: 'b', target: 'b' },
];
const before = JSON.stringify(links);
const focused = taskDependencyFocus(links, 'b');
assert.deepEqual([...focused.inputs], ['a']);
assert.deepEqual([...focused.outputs], ['c', 'd']);
assert.deepEqual([...focused.directions], [['a-b', 'input'], ['b-c', 'output'], ['b-d', 'output']]);
assert.equal(focused.directions.has('c-e'), false, 'Do not claim indirect consumers use this task directly');
assert.equal(JSON.stringify(links), before, 'Highlighting never mutates saved dependencies');
assert.equal(taskDependencyFocus(links, null).directions.size, 0, 'Clearing restores the normal map');
assert.equal(taskDependencyFocus(links, 'missing').directions.size, 0);
assert.equal(taskDependencyFocus([], 'b').directions.size, 0, 'Unresolved inputs do not create guessed links');
assert.deepEqual([...taskDependencyFocus(links, 'c').inputs], ['b'], 'Selection changes update direction');
assert.deepEqual([...taskDependencyFocus(links.filter(link => link.id !== 'b-d'), 'b').outputs], ['c']);
assert.equal(taskDependencyFocus([...links, {id:'a-b-2',source:'a',target:'b'}], 'b').inputs.size, 1,
  'The legend counts tasks, not files or duplicate edges');
console.log('Task dependency focus: direct sources, consumers, clear, stale links and immutability passed');

for (const zoom of [0.15, 0.235, 0.5, 1, 2]) {
  const motion = taskLinkMotion(1000, zoom);
  assert.ok(Math.abs(motion.scale * zoom - 2) < 0.00001, 'Double-sized chevrons remain screen-sized at overview zoom');
  assert.ok(1000 * zoom / motion.count >= 5 && 1000 * zoom / motion.count < 5.2,
    'Long routes use a continuous chain of evenly spaced arrows');
  assert.ok(Math.abs(1000 * zoom / motion.count / motion.pulseDelay - 80) < 0.00001,
    'Opacity wave travels source to target at a stable screen speed');
}
assert.equal(taskLinkMotion(0, 1).count, 1);
assert.equal(taskLinkMotion(100000, 1).count, 512, 'Bound animated DOM on unusually long routes');
assert.equal(taskLinkMotion(100, 0).scale, 2);
assert.ok(Number.isFinite(taskLinkMotion(NaN, NaN).pulseDelay));

const pulse = taskLinkMotion(1000, 1);
for (const index of [0, 1, 5, 10, 50]) {
  assert.ok(Math.abs(taskLinkOpacity(index * pulse.pulseDelay, index, pulse) - 1) < 0.00001,
    'The bright peak reaches each subsequent sign later, not all at once');
}
assert.ok(taskLinkOpacity(0, 8, pulse) < taskLinkOpacity(8 * pulse.pulseDelay, 8, pulse),
  'A dim sign visibly brightens as the source-to-target wave reaches it');
for (let frame = 0; frame < 100; frame++) {
  const opacity = taskLinkOpacity(frame / 30, 8, pulse);
  assert.ok(opacity >= 0.06 && opacity <= 1);
  assert.ok(Math.abs(opacity - taskLinkOpacity(frame / 30 + pulse.pulseDuration, 8, pulse)) < 0.00001,
    'Wave loops smoothly and never relies on a remount');
}

const plainEdges = links.map(edge => ({ ...edge, type: 'smoothstep', animated: false, style: { stroke: '#94a3b8' } }));
const originalEdges = JSON.stringify(plainEdges);
assert.ok(taskDependencyEdges(plainEdges, null).every(edge => edge.type === 'smoothstep' && !edge.animated),
  'Initial and cleared states use ordinary static lines');
const selectedEdges = taskDependencyEdges(plainEdges, 'b');
assert.equal(selectedEdges.filter(edge => edge.type === 'taskDependency').length, 3,
  'Only selected task direct inputs and outputs have flowing chevrons');
assert.equal(selectedEdges.find(edge => edge.id === 'a-b')?.data.direction, 'input');
assert.equal(selectedEdges.find(edge => edge.id === 'b-c')?.data.direction, 'output');
assert.equal(selectedEdges.find(edge => edge.id === 'c-e')?.type, 'smoothstep');
assert.equal(taskDependencyEdges(plainEdges, null).filter(edge => edge.type === 'taskDependency').length, 0,
  'Clicking the empty canvas removes every navigation overlay');
assert.equal(JSON.stringify(plainEdges), originalEdges, 'Selected styling never leaks into the normal graph');

// Old decorated edges must not animate after switching or clearing selection.
const staleEdges = selectedEdges.map(edge => ({ ...edge, type: 'taskDependency', animated: true,
  data: { ...edge.data, direction: 'input', focusedTaskId: 'old-task' } }));
const switched = taskDependencyEdges(staleEdges, 'c');
assert.deepEqual(switched.filter(edge => edge.type === 'taskDependency').map(edge => edge.id), ['b-c', 'c-e']);
assert.ok(switched.filter(edge => edge.type !== 'taskDependency').every(edge =>
  !edge.animated && !edge.data.direction && !edge.data.focusedTaskId));
assert.ok(taskDependencyEdges(staleEdges, null).every(edge =>
  edge.type === 'smoothstep' && !edge.animated && !edge.data.direction && !edge.data.focusedTaskId));
assert.equal(taskLinkDirection({ source: 'x', target: 'y' }, 'c'), undefined);
const duplicateIds = plainEdges.map(edge => ({ ...edge, id: 'duplicate' }));
assert.equal(taskDependencyEdges(duplicateIds, 'b').filter(edge => edge.type === 'taskDependency').length, 3,
  'Endpoint matching cannot highlight unrelated edges even if IDs collide');
