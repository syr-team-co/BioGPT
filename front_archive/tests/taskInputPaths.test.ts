import assert from 'node:assert/strict';
import { declaredInputTree, projectInputPath } from '../src/pages/BioLab/TaskInputPaths';

const project = '/app/files/demo';
for (const value of ['outputs/T024/report.md', '/workspace/project_data/outputs/T024/report.md',
  '/app/files/demo/outputs/T024/report.md']) assert.equal(projectInputPath(value, project), 'outputs/T024/report.md');
assert.equal(projectInputPath('./my data', project), 'my data');
assert.equal(projectInputPath('/workspace/project_data', project), '');
assert.equal(projectInputPath('clinical notes.docx', project), 'clinical notes.docx');
for (const bad of ['T024 results', 'T024 object and cluster/QC tables', '/etc/passwd', '../demo',
  'outputs/../secret', '/app/files/demo2/report.md', 'https://example.com/data.csv', '.biolab/control.json']) {
  assert.equal(projectInputPath(bad, project), null, bad);
}
const tree = declaredInputTree(['outputs/T024/objects/data.rds', 'outputs/T024/tables/summary.csv',
  'outputs/T024/objects/data.rds', 'T008 annotation results'], project);
assert.equal(tree.roots.length, 1);
assert.equal(tree.roots[0].path, 'outputs/T024');
assert.equal(tree.roots[0].declared, false, 'Synthetic parent expands only declared files, not unrelated inputs');
assert.equal(tree.roots[0].children.length, 2);
assert.equal(tree.roots[0].children[0].children.length, 1, 'Duplicate paths are deduplicated');
assert.equal(tree.roots[0].children[0].children[0].declared, true);
assert.deepEqual(tree.unavailable, ['T008 annotation results']);
const directory = declaredInputTree(['outputs/T024/tables/a.csv', 'outputs/T024'], project);
assert.equal(directory.roots[0].declared, true, 'An explicitly selected input directory browses its real contents');
console.log('Task input path tests passed');
