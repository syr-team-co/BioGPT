import assert from 'node:assert/strict';
import dagre from '@dagrejs/dagre';
import { createTaskLayoutCache, layoutTaskGraph, rememberTaskPositions,
  refreshTaskNodes, type TaskPositions } from '../src/pages/BioLab/TaskGraphInteraction';
import { taskDependencyEdges } from '../src/pages/BioLab/TaskDependencyFocus';
import { createTaskSourceResolver } from '../src/pages/BioLab/TaskLineageUtils';

// Synthetic projects intentionally reuse the same IDs. No network, LLM or real files.
const projects = [
  { name: 'chain', count: 25, parents: (i: number) => [i - 1], fast: false },
  { name: 'fork-join', count: 16, parents: (i: number) => i === 15
    ? Array.from({ length: 14 }, (_, k) => k + 1) : [0], fast: false },
  { name: 'balanced-tree', count: 120, parents: (i: number) => [Math.floor((i - 1) / 3)], fast: false },
  { name: 'shared-input', count: 110, parents: (i: number) => [i - 1, 0], fast: true },
  { name: 'wide-fan', count: 500, parents: () => [0], fast: true },
  { name: 'multiple-roots', count: 1000, parents: (i: number) => i % 40 ? [i - 1] : [], fast: true },
  { name: 'deep-pipeline', count: 2500, parents: (i: number) => [i - 1], fast: true },
];
const width = 284, height = 150;
for (const project of projects) {
  const ids = Array.from({ length: project.count }, (_, i) => 'T' + i);
  const cards = ids.map((id, i) => ({ id, dependencies: i ? project.parents(i).map(p => ids[p]) : [] }));
  const resolve = createTaskSourceResolver(cards);
  const edges = cards.flatMap(card => resolve(card).map(source => ({
    id: source + '→' + card.id, source, target: card.id, type: 'smoothstep', animated: false,
  })));
  const normalLayout = () => {
    const g = new dagre.graphlib.Graph();
    g.setDefaultEdgeLabel(() => ({}));
    g.setGraph({ rankdir: 'LR', ranksep: 80, nodesep: 24, marginx: 24, marginy: 24 });
    for (const id of ids) g.setNode(id, {width, height});
    for (const e of edges) g.setEdge(e.source, e.target);
    dagre.layout(g);
    return Object.fromEntries(ids.map(id => {
      const p = g.node(id);
      return [id, { x: p.x - width / 2, y: p.y - height / 2 }];
    }));
  };
  const layout = createTaskLayoutCache();
  let calls = 0;
  const start = performance.now();
  const positions = layout(ids, edges, 'mini', () => layoutTaskGraph(ids, edges, width, height, () => {
    calls++;
    return normalLayout();
  }));
  const elapsed = performance.now() - start;
  assert.equal(calls, project.fast ? 0 : 1, project.name);
  assert.equal(new Set(ids.map(id => JSON.stringify(positions[id]))).size, ids.length);
  for (const edge of edges) {
    assert.ok(positions[edge.source].x + width <= positions[edge.target].x,
      'Every directed edge flows left to right');
  }
  for (let pass = 0; pass < 12; pass++) {
    const focus = ids[pass];
    const styled = taskDependencyEdges(edges, focus);
    assert.equal(layout(ids, styled, 'mini', () => assert.fail('Selection must not relayout')), positions);
    styled.forEach((edge, index) => {
      const adjacent = edge.source === focus || edge.target === focus;
      assert.equal(edge.type === 'taskDependency', adjacent);
      if (!adjacent) assert.equal(edge, edges[index], 'Preserve unrelated edge references');
    });
  }
  assert.equal(taskDependencyEdges(edges, null), edges);
  const moved: TaskPositions = {};
  const nodes = ids.map(id => ({ id, position: positions[id], data: { status: 'pending' } }));
  assert.equal(refreshTaskNodes([], nodes, moved)[0].position, positions.T0, 'New project ignores old positions');
  rememberTaskPositions(moved, [{ type: 'position', id: 'T0', position: { x: 99, y: 120 }, dragging: true }]);
  const updated = refreshTaskNodes(nodes, nodes.map(n => ({ ...n, data: { status: 'completed' } })), moved);
  assert.deepEqual(updated[0].position, moved.T0);
  assert.equal(updated[1].data.status, 'completed');
  let baseline = '';
  if (project.name === 'shared-input') {
    const original = performance.now();
    normalLayout();
    baseline = ', original Dagre: ' + (performance.now() - original).toFixed(2) + 'ms';
  }
  console.log(project.name, ids.length, 'cards', edges.length, 'links, layout:', elapsed.toFixed(2) + 'ms' + baseline);
}

const ids = Array.from({ length: 600 }, (_, i) => 'node' + i);
const cycle = ids.map((source, i) => ({ source, target: ids[(i + 1) % ids.length] }));
const positions = layoutTaskGraph(ids, cycle, width, height, () => assert.fail('Bound cyclic graph work'));
assert.equal(new Set(Object.values(positions).map(p => JSON.stringify(p))).size, ids.length);
assert.ok(Object.values(positions).every(p => Number.isFinite(p.x + p.y)));
console.log('Large cyclic projection: all 600 tasks still visible');
