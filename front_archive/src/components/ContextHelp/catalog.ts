import { canvasHelp } from './canvas';
import { filesHelp } from './files';
import { setupHelp } from './setup';
import { workspaceHelp } from './workspace';
import { RESEARCH_WORKSPACE, SPECIALIST_HUB, TASK_STUDIO } from '../../routers/pageNavigation';

export const areas: Record<string, string> = {
  nav: 'Navigation', workspace: 'Workspace', canvas: 'Project canvas', files: 'Files',
  studio: 'Studio', hub: 'Specialist Hub', settings: 'Settings', runtime: 'Runtime', workflow: 'Workflow',
};
export type Tip = readonly [title: string, instruction: string];
export const tips: Readonly<Record<string, Tip>> = {
  ...workspaceHelp, ...canvasHelp, ...filesHelp, ...setupHelp,
};
export const areaOf = (key: string) => key.split('.')[0];
export function pageArea(path: string, canvas: boolean) {
  if (path === RESEARCH_WORKSPACE.path) return canvas ? 'canvas' : 'workspace';
  if (path === TASK_STUDIO.path) return 'studio';
  if (path === SPECIALIST_HUB.path) return 'hub';
  return ({ '/artifacts': 'files', '/runtime': 'runtime', '/automation': 'workflow',
    '/settings': 'settings' } as Record<string, string>)[path] || 'nav';
}

const normalize = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
const searchIndex = Object.entries(tips).map(([key, [title, instruction]]) => ({
  key, title, instruction, area: areaOf(key),
  words: normalize([areas[areaOf(key)], title, instruction].join(' ')),
}));
export function findHelp(area: string, query: string) {
  const phrase = normalize(query);
  const fragments = phrase.split(' ');
  return searchIndex
    .filter(item => phrase ? fragments.every(word => item.words.includes(word)) : item.area === area)
    .sort((a, b) => {
      const rank = (item: typeof a) => (normalize(item.title).includes(phrase) ? 2 : 0) + Number(item.area === area);
      return rank(b) - rank(a);
    });
}
