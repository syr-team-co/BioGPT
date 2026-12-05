// Style wiring regression; validate real element bounds separately in a browser.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { compile } from 'sass';

const graph = fs.readFileSync('src/pages/BioLab/components/PlanGraph.tsx', 'utf8');
assert.match(graph, /className="task-card-actions nodrag nopan"/);
assert.match(graph, /fontSize: densityConfig\.metaSize/,
  'The card supplies the font size for each density');
assert.match(graph, /onClick=\{\(e\) => e\.stopPropagation\(\)\}/,
  'Controls do not activate the parent card');

const { css } = compile('src/pages/BioLab/index.scss', {style: 'expanded'});
const rules = new Map(Array.from(css.matchAll(/([^{}]+)\{([^{}]*)\}/g),
  match => [match[1].trim(), match[2]]));
const toolbar = rules.get('.task-card .task-card-actions');
const button = rules.get('.task-card .task-card-actions > .ant-btn');
assert.ok(toolbar && button, 'Rules are scoped to canvas controls, not the details toolbar');
for (const property of ['display: flex', 'flex-wrap: wrap', 'width: 100%', 'min-width: 0']) {
  assert.ok(toolbar.includes(property), property);
}
for (const property of ['font-size: inherit !important', 'height: auto', 'min-width: 0',
  'max-width: 100%', 'white-space: normal', 'padding: 0.25em 0.5em', 'gap: 0.35em']) {
  assert.ok(button.includes(property), property);
}
assert.match(rules.get('.task-card .task-card-actions > .ant-btn > span:not(.ant-btn-icon)'),
  /overflow-wrap: anywhere/, 'Long labels stay readable rather than being clipped');
assert.match(rules.get('.task-card .task-card-actions > .ant-btn > .ant-btn-icon'),
  /flex-shrink: 0/, 'Pause and loading icons retain their shape');
assert.doesNotMatch(toolbar + button, /overflow:\s*hidden|transform:\s*scale|position:\s*absolute/,
  'Controls use normal layout instead of clipping or visual scaling');
console.log('Task card controls: density-relative sizing, constrained width, wrapping, and icon/label safeguards passed');
