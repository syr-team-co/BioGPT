import { fileTree, isCollectionKey, type FileTreeEntry } from './fileTree';
import type { FileItem } from '../../apis/type';

type ReadFolder = (path: string, signal: AbortSignal) =>
  Promise<{workDir: string; files: FileItem[]}>;
const inside = (path: string, branch: string) => path === branch || path.startsWith(branch + '/');

// One cache per mounted browser, never shared between workspaces or tabs.
export class DirectoryCache {
  root = '';
  private rows = new Map<string, FileTreeEntry[]>();
  private requests = new Map<string, AbortController>();
  failed = new Set<string>();
  constructor(private read: ReadFolder, private changed: () => void) {}

  parent(path: string) {
    const parent = path.slice(0, path.lastIndexOf('/'));
    return parent === this.root ? '' : parent;
  }

  busy(path = '') { return this.requests.has(path); }

  cancel(branch?: string) {
    for (const [key, controller] of this.requests) {
      if (branch !== undefined && !inside(key, branch)) continue;
      this.requests.delete(key);
      controller.abort();
    }
  }

  private forget(path: string) {
    this.cancel(path);
    for (const key of this.rows.keys()) if (inside(key, path)) this.rows.delete(key);
    for (const key of this.failed) if (inside(key, path)) this.failed.delete(key);
  }

  async load(path = '', force = false) {
    if (isCollectionKey(path)) return;
    const key = path === this.root ? '' : path;
    if (!force && (this.requests.has(key) || (this.rows.has(key) && !this.failed.has(key)))) return;
    this.requests.get(key)?.abort();
    const controller = new AbortController();
    this.requests.set(key, controller);
    this.failed.delete(key);
    this.changed();
    try {
      const result = await this.read(key, controller.signal);
      if (controller.signal.aborted) return;
      const next = fileTree(result.files, true);
      const directories = new Set(next.filter(row => !row.isLeaf).map(row => row.key));
      for (const row of this.rows.get(key) || []) {
        if (!row.isLeaf && !directories.has(row.key)) this.forget(row.key);
      }
      this.root = result.workDir;
      this.rows.set(key, next);
    } catch {
      if (!controller.signal.aborted) this.failed.add(key);
    } finally {
      if (this.requests.get(key) === controller) {
        this.requests.delete(key);
        this.changed();
      }
    }
  }

  tree(hidden: boolean, path = ''): FileTreeEntry[] {
    const nodes: FileTreeEntry[] = [];
    for (const row of this.rows.get(path) || []) {
      if (!hidden && (row.title.startsWith('.') || row.title.toLowerCase() === '__pycache__')) continue;
      nodes.push(row.isLeaf ? row : { ...row, children: this.tree(hidden, row.key) });
    }
    return nodes;
  }
}
