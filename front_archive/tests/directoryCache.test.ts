import assert from 'node:assert/strict';
import { DirectoryCache } from '../src/pages/File/directoryCache';
import { displayRoot, indexFileTree, isCollectionKey } from '../src/pages/File/fileTree';
import type { FileItem } from '../src/apis/type';

const entry = (name: string, folder = '') => ({
  path: '/files/' + folder + name, name, isFile: !!folder, dirList: [],
});
const pending: { path: string; signal: AbortSignal; done: (files: FileItem[]) => void; fail: () => void }[] = [];
const cache = new DirectoryCache((path, signal) => new Promise((resolve, reject) => {
  pending.push({ path, signal, done: files => resolve({ workDir: '/files', files }), fail: () => reject(Error()) });
}), () => {});
const root = cache.load();
pending[0].done([entry('A'), entry('AB'), entry('.internal')]);
await root;
assert.equal(pending.length, 1);
assert.equal(cache.tree(false).length, 2);
assert.equal(cache.tree(true).length, 3);
assert.equal(cache.parent('/files/A'), '');
const a = cache.load('/files/A');
void cache.load('/files/A');
const b = cache.load('/files/AB');
assert.equal(pending.length, 3);
cache.cancel('/files/A');
assert(pending[1].signal.aborted && !pending[2].signal.aborted);
const first = cache.load('/files/A');
const fresh = cache.load('/files/A', true);
assert(pending[3].signal.aborted);
pending[4].done([entry('new.pdf', 'A/')]);
pending[3].done([entry('old.pdf', 'A/')]);
pending[1].done([]);
pending[2].fail();
await Promise.all([first, fresh, a, b]);
assert(cache.failed.has('/files/AB'));
assert.equal(cache.tree(false)[0].children?.[0].title, 'new.pdf');
await cache.load('/files/A');
assert.equal(pending.length, 5, 'Reopening a cached directory should not issue a request');
const retry = cache.load('/files/AB');
pending[5].done([]);
await retry;
assert(!cache.failed.size);
const refresh = cache.load('/files', true);
pending[6].done([entry('AB')]);
await refresh;
assert.deepEqual(cache.tree(false).map(r => r.title), ['AB']);
const recreate = cache.load('', true);
pending[7].done([entry('A'), entry('AB')]);
await recreate;
assert.deepEqual(cache.tree(false)[0].children, [], 'Never reuse the contents of a removed directory');
console.log('One-level loads, filters, cancellation, reuse, retries and stale responses passed');

const reads: string[] = [];
const project = (name: string, collection = 'Quick cases') => ({ ...entry(name), collection });
let projects: FileItem[] = [
  project('Alpha'), project('Beta'), project('.private'), project('Gamma', 'Other'),
  entry('Long workflow'), entry('Quick cases'), { ...project('README'), isFile: true },
];
const grouped = new DirectoryCache(async path => {
  reads.push(path);
  return { workDir: '/files', files: path ? [entry('report.csv', 'Alpha/')] : projects };
}, () => {});
await grouped.load();
const display = (filter = '', hidden = false) => displayRoot(grouped.tree(hidden), filter);
const initial = display();
assert.equal(initial.collectionKeys.length, 2);
const folder = initial.entries.find(row => isCollectionKey(row.key) && row.title === 'Quick cases')!;
assert.deepEqual(folder.children?.map(item => item.key), ['/files/Alpha', '/files/Beta']);
assert.equal('selectable' in folder && folder.selectable === false, true);
assert.equal('checkable' in folder && folder.checkable === false, true);
assert.deepEqual(initial.entries.filter(row => !isCollectionKey(row.key)).map(row => row.key),
  ['/files/Long workflow', '/files/Quick cases', '/files/README'], 'Ungrouped projects, name collisions and files stay at root');
const indexed = indexFileTree(initial.entries);
assert(!indexed.has(folder.key));
assert.equal(indexed.get('/files/Alpha')?.title, 'Alpha');
assert.equal(grouped.parent('/files/Alpha'), '');
await grouped.load(folder.key, true);
assert.deepEqual(reads, [''], 'Virtual folders never trigger directory requests');
assert.deepEqual(display(' bETA ').collectionKeys, [folder.key]);
assert.deepEqual(display('beta').entries[0].children?.map(row => row.title), ['Beta']);
assert.equal(display('quick').entries.find(row => row.key === folder.key)?.children?.length, 2);
assert.equal(display('.private').entries.length, 0);
assert.equal(display('.private', true).entries[0].children?.[0].title, '.private');
await grouped.load('/files/Alpha');
assert.equal(display('Alpha').entries[0].children?.[0].children?.[0].key, '/files/Alpha/report.csv');
projects = [entry('Alpha'), project('Beta', 'Other')];
await grouped.load('', true);
assert(!display().collectionKeys.includes(folder.key));
assert.equal(display('Alpha').entries[0].children?.[0].title, 'report.csv', 'Reassignment keeps real directory cache');
assert.deepEqual(reads, ['', '/files/Alpha', '']);
console.log('Virtual root collections, physical paths, filtering and regrouping passed');
