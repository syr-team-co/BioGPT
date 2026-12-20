/** Display preferences only. Never restore a task status or a selection from storage. */
type Point = { x: number; y: number };
type View = { viewport: Point & { zoom: number }; positions: Record<string, Point>; folders: string[] };
const finite = (n: unknown) => typeof n === 'number' && Number.isFinite(n) && Math.abs(n) < 1e8;
const point = (p: any): p is Point => finite(p?.x) && finite(p?.y);
const key = (project: string) => 'biogpt:view:1:' + project;

export function workspaceView(project?: string): Partial<View> {
  if (!project) return {};
  try {
    const raw = JSON.parse(sessionStorage.getItem(key(project)) || '{}');
    const view: Partial<View> = {};
    if (point(raw.viewport) && finite(raw.viewport.zoom) && raw.viewport.zoom >= .15 && raw.viewport.zoom <= 2) {
      view.viewport = raw.viewport;
    }
    view.positions = Object.fromEntries(Object.entries(raw.positions || {}).filter(([_, p]) => point(p)).slice(-500)) as View['positions'];
    view.folders = Array.isArray(raw.folders) ? raw.folders.filter((x: unknown) =>
      typeof x === 'string' && x.length < 1024 && !x.split('/').some(part => part.startsWith('.'))).slice(0, 36) : [];
    return view;
  } catch { return {}; }
}

export function saveView(project: string | undefined, changes: Partial<View>) {
  if (!project) return;
  try { sessionStorage.setItem(key(project), JSON.stringify({ ...workspaceView(project), ...changes })); }
  catch { /* Private browsing or quota exceeded: keep using in-memory state. */ }
}
