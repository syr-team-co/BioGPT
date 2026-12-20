import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import type { Node } from 'reactflow';
import { createTaskLayoutCache, rememberTaskPositions, refreshTaskNodes, type TaskPositions } from '../src/pages/BioLab/TaskGraphInteraction';

const layout = createTaskLayoutCache();
let calls = 0;
const compute = () => ({ a: { x: ++calls, y: 1 } });
const link = { source: 'a', target: 'b' };
const first = layout(['a', 'b'], [link], 'full', compute);
assert.equal(layout(['a', 'b'], [{...link}], 'full', compute), first, 'Status refresh reuses geometry');
layout(['a', 'b'], [], 'full', compute);
layout(['b', 'a'], [], 'full', compute);
layout(['b', 'a'], [], 'mini', compute);
createTaskLayoutCache()(['b', 'a'], [], 'mini', compute);
assert.equal(calls, 5, 'Links, order, density and project changes invalidate layout');

const positions: TaskPositions = {};
const previous: Node[] = [{ id: 'a', position: { x: 10, y: 20 }, data: { status: 'running' },
  dragging: true, selected: true, width: 220 }];
const next: Node[] = [{ id: 'a', position: { x: 0, y: 0 }, data: { status: 'completed' } },
  { id: 'b', position: { x: 500, y: 100 }, data: {} }];
rememberTaskPositions(positions, [{ type: 'position', id: 'a', position: { x: 80, y: 90 }, dragging: true }]);
let refreshed = refreshTaskNodes(previous, next, positions);
assert.deepEqual(refreshed[0].position, { x: 80, y: 90 }, 'Polling mid-drag keeps the new position');
assert.equal(refreshed[0].dragging, true);
assert.equal(refreshed[0].selected, true);
assert.equal(refreshed[0].width, 220);
assert.equal(refreshed[0].data.status, 'completed', 'Live task data still refreshes');
assert.deepEqual(refreshed[1].position, { x: 500, y: 100 }, 'New cards use their initial layout');
rememberTaskPositions(positions, [{ type: 'position', id: 'a', position: { x: 110, y: 140 }, dragging: false }]);
refreshed = refreshTaskNodes(refreshed.map(node => ({ ...node, dragging: false })), next, positions);
assert.deepEqual(refreshed[0].position, { x: 110, y: 140 }, 'Position stays after mouse-up and polling');
rememberTaskPositions(positions, [{ type: 'dimensions', id: 'a', dimensions: { width: 300, height: 300 } },
  { type: 'position', id: 'a', position: { x: 0, y: 0 } }]);
assert.deepEqual(positions.a, { x: 110, y: 140 }, 'Measurement and automatic layout do not overwrite manual movement');
assert.deepEqual(previous[0].position, { x: 10, y: 20 }, 'Never mutate previous React Flow state');
const graph = readFileSync('src/pages/BioLab/components/PlanGraph.tsx', 'utf8');
assert.doesNotMatch(graph, /<TaskPhaseContent compact/, 'Summary and file lists stay off the canvas');
assert.match(graph, /className="task-open-results"/, 'Completed cards open their results directly');
assert.doesNotMatch(graph, /cardAction && <div className="nodrag/,
  'Task text is draggable; only actual controls should opt out');
assert.match(graph, /className="task-card-actions nodrag nopan"/, 'Controls must not start drags or canvas pans');
assert.match(graph, /open=\{detailsOpen && !dragging && !ctx.pinnedDetailsNodeId\}/, 'Hover details must not obscure a drag');
assert.match(graph, /trigger=\{\['hover'\]\}/, 'Hover restores task details without changing click navigation');
assert.match(graph, /mouseEnterDelay=\{0\.35\}/, 'Brief pointer crossings do not obscure the map');
assert.match(graph, /aria-label="Close task details"/, 'Explicit details can be closed');
assert.match(graph, /const detailsPinned = ctx.pinnedDetailsNodeId === node.id/,
  'Pinning is scoped to a task ID, not the live node object replaced by polling');
assert.match(graph, /!detailsPinned && !ctx.pinnedDetailsNodeId\) setDetailsOpen\(open\)/,
  'Mouse leave must not close a pinned view or open competing hover details');
assert.match(graph, /detailsPinned && ctx.drawerHost.current && <Drawer/,
  'Pinned task details stay in the workspace outside the zoomed graph');
assert.match(graph, /rootClassName="task-center-drawer" getContainer=\{ctx.drawerHost.current\}/);
assert.match(graph, /<CanvasTaskDetails node=\{node\}[^\n]*pinned=\{false\}/,
  'Hover stays a read-only summary without requests or action commands');
assert.match(graph, /setDetailsOpen\(false\); \}, \[ctx.projectPath\]\)/,
  'Switching projects still dismisses the previous project details');
assert.doesNotMatch(graph, /window.addEventListener\('keydown', close\)/,
  'Escape in a nested file/image preview must not dismiss the background details');
assert.match(graph, /label: 'Plan and inputs', onClick:/, 'All card sizes retain an explicit plan action');
assert.match(graph, /!isExecutionAction \|\| isReadOnlyPlanningNode\) && <Button data-bio-help="canvas.details"/,
  'Legacy and read-only cards keep an explicit details button');
assert.match(graph, /type: "smoothstep"/, 'Default map links are ordinary lines');
assert.doesNotMatch(graph, /readTaskLinkFocus|saveTaskLinkFocus/, 'A new visit must not automatically restore arrows');
assert.match(graph, /onPaneClick=\{\(\) => setRelationNodeId\(null\)\}/, 'Blank canvas clears navigation');
assert.doesNotMatch(graph, /task-dependency-(legend|hint)|Data direction, not running status/,
  'Dependency arrows do not add a floating relationship banner over the canvas');
assert.doesNotMatch(graph, /MarkerType.ArrowClosed/, 'No oversized terminal triangle beside the fine chevrons');
assert.match(graph, /onNodesChange=\{handleNodesChange\}/);
const workspace = readFileSync('src/pages/BioLab/index.tsx', 'utf8');
assert.match(workspace, /key: "console", label: "Tool Calls"/, 'The bottom panel opens Tool Calls directly');
assert.doesNotMatch(workspace, /key: "console", label: "Details"|Notebook download strip/,
  'No obsolete Details wrapper or notebook artifact strip');
const terminal = readFileSync('src/pages/BioLab/components/ConsoleTerminal.tsx', 'utf8');
assert.doesNotMatch(terminal, /setActiveTab|renderEventsPanel|prevToolCallsLenRef/,
  'Live polling never switches sub-tabs or exits fullscreen when calls arrive');
assert.match(terminal, /event.key === 'Escape'/, 'Tool Calls fullscreen can be closed with Escape');
console.log('Task graph: body dragging, protected controls and live-refresh position preservation passed');
