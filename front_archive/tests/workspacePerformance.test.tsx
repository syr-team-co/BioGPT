import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import LessonScene from '../src/components/QuickTours/LessonScene';
import { duration, lessonIds, lessons, stepAt, stepMs, suggestedLesson } from '../src/components/QuickTours/lessons';
import { fileTree, indexFileTree } from '../src/pages/File/fileTree';
import { projectTree } from '../src/components/ProjectPicker';

const options = Array.from({length: 900}, (_, i) => ({
  label: 'Sample ' + i, value: '/projects/' + i, collection: 'Archive',
}));
const projectNodes = projectTree([...options, {label: 'Current', value: 'studio-id'}]);
assert.equal(projectNodes.length, 2);
assert.deepEqual(projectNodes[0], {title: 'Current', value: 'studio-id', isLeaf: true});
const archive = projectNodes[1];
assert('children' in archive);
assert.equal(archive.selectable, false);
assert.equal(archive.children.length, options.length);
assert.equal(archive.children[23].value, options[23].value);
assert.equal(archive.children[23].title, options[23].label);
assert.equal(projectTree([{label:'Ungrouped', value:'original'}])[0].value, 'original');

assert.equal(suggestedLesson('/workerspace', false), 'project');
assert.equal(suggestedLesson('/workerspace', true), 'run');
assert.equal(suggestedLesson('/studio', false), 'studio');
assert.equal(suggestedLesson('/settings', false), 'model');
for (const id of lessonIds) {
  const { steps } = lessons[id];
  assert.equal(stepAt(id, -1), 0);
  assert.equal(stepAt(id, duration(id)), steps.length - 1, 'End frame stays visible');
  steps.forEach(({ title, caption }, i) => {
    assert(title && caption);
    assert.equal(stepAt(id, i * stepMs), i);
    assert.equal(stepAt(id, (i + 1) * stepMs - 1), i);
    const html = renderToStaticMarkup(<LessonScene lesson={id} step={i} />);
    assert.equal(html.match(/class="tour-pointer"/g)?.length, 1, 'One target per frame');
    assert.doesNotMatch(html, /<image|<script|href=|<form|<iframe|undefined|NaN/);
  });
}

const leaf = (name: string) => ({
  name, path: 'D:\\Project\\' + name, isFile: true, dirList: [],
});
const rows = Array.from({ length: 5000 }, (_, i) => leaf('data-' + i + '.csv'));
const raw = [leaf('z.txt'), {name: 'Project', path: 'D:\\Project', isFile: false, dirList: [
  ...rows, leaf('.hidden'), leaf('__pycache__'), leaf('图.pdf'),
]}];
const tree = fileTree(raw, false);
const index = indexFileTree(tree);
assert.equal(tree[0].title, 'Project');
assert.equal(index.size, rows.length + 3);
assert.equal(index.get('D:/Project/图.pdf')?.title, '图.pdf');
assert.equal(index.get('D:/Project/z.txt')?.children, undefined);
assert.equal(index.has('D:/Project/.hidden'), false);
assert.equal(indexFileTree(fileTree(raw, true)).size, rows.length + 5);
assert.equal(rows[0].path, 'D:\\Project\\data-0.csv', 'Input remains unmodified');
console.log('Quick tours, playback boundaries and large file tree checks passed');
