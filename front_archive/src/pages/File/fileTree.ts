import type { FileItem } from '../../apis/type';

export type FileTreeEntry = {
  key: string;
  title: string;
  isLeaf: boolean;
  children?: FileTreeEntry[];
  collection?: string;
  readOnly?: boolean;
  windowsLink?: boolean;
  disableCheckbox?: boolean;
};

const byName = new Intl.Collator(undefined, { sensitivity: 'base' });
const order = (a: FileTreeEntry, b: FileTreeEntry) =>
  Number(a.isLeaf) - Number(b.isLeaf) || byName.compare(a.title, b.title);

/** Project the wire format only once. Skip hidden branches before descending. */
export function fileTree(items: FileItem[], showHidden: boolean): FileTreeEntry[] {
  const result: FileTreeEntry[] = [];
  for (const item of items) {
    const key = item.path.replace(/\\/g, '/');
    const title = item.name.replace(/\\/g, '/').split('/').filter(Boolean).pop() || item.name || 'unknown';
    const name = title.trim();
    if (!showHidden && (name.startsWith('.') || name.toLowerCase() === '__pycache__')) continue;
    const node: FileTreeEntry = { key, title, isLeaf: item.isFile };
    if (item.read_only || item.windows_link) node.disableCheckbox = true;
    if (item.read_only) node.readOnly = true;
    if (item.windows_link) node.windowsLink = true;
    result.push(item.isFile ? node :
      { ...node, collection: item.collection, children: fileTree(item.dirList || [], showHidden) });
  }
  return result.sort(order);
}

// Virtual keys cannot be real absolute paths. Group only the displayed root,
// so the directory cache, parent lookup and file actions always use real paths.
const collectionPrefix = 'collection://';
export const isCollectionKey = (key: string) => key.startsWith(collectionPrefix);

type CollectionFolder = FileTreeEntry & {
  children: FileTreeEntry[];
  selectable: false;
  checkable: false;
  disableCheckbox: true;
};

export function displayRoot(rows: FileTreeEntry[], filter: string) {
  const query = filter.trim().toLowerCase();
  const collections = new Map<string, CollectionFolder>();
  const entries: FileTreeEntry[] = [];
  for (const row of rows) {
    const name = !row.isLeaf && row.collection?.trim();
    if (query && !row.title.toLowerCase().includes(query) && !(name && name.toLowerCase().includes(query))) continue;
    if (!name) {
      entries.push(row);
      continue;
    }
    let folder = collections.get(name);
    if (!folder) {
      folder = {
        key: collectionPrefix + name, title: name, isLeaf: false, children: [],
        selectable: false, checkable: false, disableCheckbox: true,
      };
      collections.set(name, folder);
      entries.push(folder);
    }
    folder.children.push(row);
  }
  return {
    entries: collections.size ? entries.sort(order) : entries,
    collectionKeys: Array.from(collections.values(), folder => folder.key),
  };
}

export function indexFileTree(nodes: FileTreeEntry[]) {
  const result = new Map<string, FileTreeEntry>();
  const visit = (items: FileTreeEntry[]) => {
    for (const item of items) {
      if (!isCollectionKey(item.key)) result.set(item.key, item);
      if (item.children) visit(item.children);
    }
  };
  visit(nodes);
  return result;
}
