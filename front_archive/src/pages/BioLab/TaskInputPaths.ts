export interface DeclaredInputNode {
  path: string;
  label: string;
  declared: boolean;
  children: DeclaredInputNode[];
}

/** Only paths inside the selected project can be browsed. Never infer a T-number's folder. */
export function projectInputPath(value: string, projectPath: string): string | null {
  let path = value.trim().replace(/^`|`$/g, '').replace(/\\/g, '/');
  if (!path || /[\n\r\0*?\[\]]/.test(path) || path.includes('://')) return null;
  const roots = ['/workspace/project_data', projectPath.replace(/\\/g, '/').replace(/\/+$/, '')].filter(Boolean);
  for (const root of roots) {
    if (path === root || path.startsWith(root + '/')) { path = path.slice(root.length).replace(/^\/+/, ''); break; }
  }
  if (path.startsWith('/') || /^[A-Za-z]:/.test(path)) return null;
  const explicitRelative = path.startsWith('./');
  path = path.replace(/^\.\//, '').replace(/\/+$/, '');
  if (path === '.' || !path) return '';
  if (path.split('/').some(p => !p || p === '..' || p.startsWith('.'))) return null;
  if (!explicitRelative && !/^[^\s/]+\//.test(path) && !/^[^/]+\.[A-Za-z0-9][A-Za-z0-9._-]{0,15}$/.test(path)) return null;
  return path;
}

export function declaredInputTree(paths: string[], projectPath: string) {
  const roots: DeclaredInputNode[] = [], unavailable: string[] = [];
  for (const value of Array.from(new Set(paths))) {
    const path = projectInputPath(value, projectPath);
    if (path === null) { unavailable.push(value); continue; }
    const parts = path.split('/');
    // Group files by their Task Unit. A declared directory itself remains a lazy live branch.
    const rootPath = parts[0] === 'outputs' && parts.length > 2 ? parts.slice(0, 2).join('/') : path;
    let node = roots.find(n => n.path === rootPath);
    if (!node) { node = {path: rootPath, label: rootPath || 'Project folder', declared: false, children: []}; roots.push(node); }
    if (path !== rootPath) {
      for (const part of path.slice(rootPath.length + 1).split('/')) {
        const nextPath = node.path + '/' + part;
        let child = node.children.find(n => n.path === nextPath);
        if (!child) { child = {path: nextPath, label: part, declared: false, children: []}; node.children.push(child); }
        node = child;
      }
    }
    node.declared = true;
  }
  return {roots, unavailable};
}
