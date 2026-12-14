export type LazyDirectory<T> = { key: string; relativePath: string; isFile: boolean; children?: T[] };

export function loadedDirectoryKeys<T extends LazyDirectory<T>>(nodes: T[]): string[] {
  return nodes.flatMap((node) => node.children === undefined ? [] : [node.key, ...loadedDirectoryKeys(node.children)]);
}

// Rebuild one consistent snapshot: never retain Ant Tree's loaded marker without children.
export async function refreshExpandedDirectories<T extends LazyDirectory<T>>(
  nodes: T[], expanded: ReadonlySet<string>, fetchDirectory: (path: string) => Promise<T[]>,
): Promise<T[]> {
  // One shared queue across depths. Don't allocate a promise per file or
  // start hundreds of directory requests when many tasks are expanded.
  const pending: T[] = [];
  const copy = (rows: T[]) => rows.map(node => {
    if (node.isFile || !expanded.has(node.key)) return node;
    const target = { ...node };
    pending.push(target);
    return target;
  });
  const snapshot = copy(nodes);
  let next = 0;
  while (next < pending.length) {
    const batch = pending.slice(next, next + 4);
    next += batch.length;
    await Promise.all(batch.map(async node => {
      node.children = copy(await fetchDirectory(node.relativePath));
    }));
  }
  return snapshot;
}
