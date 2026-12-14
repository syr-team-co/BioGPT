const workspaceRoot = '/workspace/project_data';
const normalizePath = (value: string) => value.trim().replace(/\\/g, '/').replace(/\/+$/, '');

/** Use the project mount understood by Task Agents, not the backend host's path. */
export function workspaceFilePath(value: string, projectPath = ''): string {
  const path = normalizePath(value);
  const projectRoot = normalizePath(projectPath);
  for (const root of [workspaceRoot, projectRoot].filter(Boolean)) {
    const windows = /^[A-Za-z]:\//.test(root) || root.startsWith('//');
    const candidate = windows ? path.toLowerCase() : path;
    const prefix = windows ? root.toLowerCase() : root;
    if (candidate === prefix || candidate.startsWith(prefix + '/')) {
      return workspaceRoot + path.slice(root.length);
    }
  }
  // External absolute references must not be falsely placed inside the project.
  if (path.startsWith('/') || /^[A-Za-z]:\//.test(path) || path.includes('://')) return path;
  const relative = path.replace(/^(\.\/)+/, '');
  return !relative || relative === '.' ? workspaceRoot : `${workspaceRoot}/${relative}`;
}

export { copyText as copyPathToClipboard } from '../../utils/copyText';
