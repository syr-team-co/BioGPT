// Public page names and URLs. API paths, persisted project IDs and chat keys stay unchanged.
export const RESEARCH_WORKSPACE = {
  title: 'Research Workspace', label: 'Workerspace', path: '/workerspace',
} as const;
export const TASK_STUDIO = {
  title: 'Task Studio', label: 'Studio', path: '/studio',
} as const;
export const SPECIALIST_HUB = {
  title: 'Specialist Hub', label: 'Specialist Hub', path: '/specialists',
} as const;

const ROUTE_PATHS = [RESEARCH_WORKSPACE.path, TASK_STUDIO.path, '/specialists', '/runtime', '/automation', '/artifacts', '/settings', '/error'];
export const LEGACY_PATHS: Record<string, string> = {
  '/': RESEARCH_WORKSPACE.path,
  '/projects': RESEARCH_WORKSPACE.path,
  '/biolab': RESEARCH_WORKSPACE.path,
  '/chat': TASK_STUDIO.path,
  '/worker-center': '/specialists',
  '/workflow': '/automation',
  '/file': '/artifacts',
};
const normalizePath = (pathname: string) => pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;

export const canonicalPath = (pathname: string): string => {
  const normalized = normalizePath(pathname);
  return LEGACY_PATHS[normalized]
    || ROUTE_PATHS.find((path) => normalized === path || normalized.startsWith(`${path}/`))
    || normalized;
};

export const legacyPageRedirect = (pathname: string, search = '', hash = ''): string | undefined => {
  const target = LEGACY_PATHS[normalizePath(pathname)];
  return target ? `${target}${search}${hash}` : undefined;
};

export const pageDocumentTitle = (path: string): string => {
  if (path === RESEARCH_WORKSPACE.path) return `${RESEARCH_WORKSPACE.title} · BioGPT`;
  if (path === TASK_STUDIO.path) return `${TASK_STUDIO.title} · BioGPT`;
  if (path === SPECIALIST_HUB.path) return `${SPECIALIST_HUB.title} · BioGPT`;
  return 'BioGPT · Specialist Platform';
};
