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
  const many = Array.from({length: 42}, (_, i) => node('T' + i));
  let active = 0, peak = 0;
  const expanded = new Set(many.flatMap(n => [n.key, n.key + '/figures']));
  const refreshed = await refreshExpandedDirectories(many, expanded, async path => {
    peak = Math.max(peak, ++active);
    await Promise.resolve();
    active--;
    return path.endsWith('/figures') ? [node(path + '/plot.pdf', true)] : [node(path + '/figures')];
  });
  assert.equal(peak, 4, 'Bound parallel requests across expanded branches');
  assert.equal(loadedDirectoryKeys(refreshed).length, 84);
  assert.equal(refreshed[41].children?.[0].children?.[0].key, 'T41/figures/plot.pdf');
  assert(many.every(row => row.children === undefined));
  console.log('Project file tree refresh tests passed');
}
await test();
