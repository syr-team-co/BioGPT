import assert from 'node:assert/strict';
import { loadedDirectoryKeys, refreshExpandedDirectories } from '../src/pages/BioLab/ProjectFileTreeUtils';

type Node = { key: string; relativePath: string; isFile: boolean; children?: Node[] };
const node = (path: string, isFile = false): Node => ({ key: path, relativePath: path, isFile });
async function test() {
  const calls: string[] = [];
  const snapshot = await refreshExpandedDirectories([node('outputs'), node('closed')], new Set(['outputs', 'outputs/T012']), async (path) => {
    calls.push(path);
    return path === 'outputs' ? [node('outputs/T012')] : [node('outputs/T012/new.csv', true)];
  });
  assert.deepEqual(calls.sort(), ['outputs', 'outputs/T012']);
  assert.deepEqual(loadedDirectoryKeys(snapshot), ['outputs', 'outputs/T012']);
  assert.equal(snapshot[0].children?.[0].children?.[0].key, 'outputs/T012/new.csv');
  assert.equal(snapshot[1].children, undefined);
  const empty = await refreshExpandedDirectories([node('outputs')], new Set(['outputs']), async () => []);
  assert.deepEqual(empty[0].children, []);
  assert.deepEqual(loadedDirectoryKeys(empty), ['outputs']);
  await assert.rejects(() => refreshExpandedDirectories([node('outputs')], new Set(['outputs']), async () => { throw new Error('offline'); }), /offline/);
  assert.equal(snapshot[0].children?.[0].children?.length, 1, 'Failed refresh cannot mutate the old snapshot');
  console.log('Project file tree refresh tests passed');
}
void test();
