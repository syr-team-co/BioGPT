export type LazyDirectory<T> = { key: string; relativePath: string; isFile: boolean; children?: T[] };

export function loadedDirectoryKeys<T extends LazyDirectory<T>>(nodes: T[]): string[] {
  return nodes.flatMap((node) => node.children === undefined ? [] : [node.key, ...loadedDirectoryKeys(node.children)]);
}

// Rebuild one consistent snapshot: never retain Ant Tree's loaded marker without children.
export async function refreshExpandedDirectories<T extends LazyDirectory<T>>(
  nodes: T[], expanded: ReadonlySet<string>, fetchDirectory: (path: string) => Promise<T[]>,
): Promise<T[]> {
  return Promise.all(nodes.map(async (node) => {
    if (node.isFile || !expanded.has(node.key)) return node;
    const children = await fetchDirectory(node.relativePath);
    return { ...node, children: await refreshExpandedDirectories(children, expanded, fetchDirectory) };
  }));
}
