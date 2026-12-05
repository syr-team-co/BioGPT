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

/** Clipboard API requires a secure context; LAN/HTTP deployments need the fallback. */
export async function copyPathToClipboard(path: string): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(path);
      return;
    }
  } catch {
    // Browser permission policies may block the modern API but allow a user-initiated copy.
  }
  const focused = document.activeElement as HTMLElement | null;
  const field = document.createElement('textarea');
  field.value = path;
  field.readOnly = true;
  field.style.cssText = 'position:fixed;left:0;top:0;opacity:0;pointer-events:none';
  document.body.appendChild(field);
  try {
    field.focus({ preventScroll: true });
    field.select();
    if (!document.execCommand('copy')) throw new Error('Clipboard access was denied');
  } finally {
    field.remove();
    focused?.focus({ preventScroll: true });
  }
}
