import assert from 'node:assert/strict';
import { workspaceView, saveView } from '../src/pages/BioLab/WorkspaceView';
import { findOnCanvas } from '../src/pages/BioLab/WorkspaceSearch';
import { recoveryHint } from '../src/pages/BioLab/TaskCardPresentation';

const store = new Map<string, string>();
Object.assign(globalThis, { sessionStorage: {
  getItem: (name: string) => store.get(name), setItem: (name: string, data: string) => store.set(name, data),
} });
const view = { x: 20, y: 120, zoom: 1.12 };
saveView('A', { positions: { task: { x: 65, y: -30 }, bad: { x: NaN, y: 0 } }, viewport: view });
saveView('A', { folders: ['outputs', 'data', 'unsafe/../dir', '.biolab/private'] });
assert.deepEqual(workspaceView('A'), { viewport: view, positions: { task: { x: 65, y: -30 } }, folders: ['outputs', 'data'] });
assert.deepEqual(workspaceView('B').positions, {});
saveView('A', { viewport: { x: 0, y: 12, zoom: 9 } });
assert.equal(workspaceView('A').viewport, undefined);
store.set([...store.keys()][0], '{');
assert.deepEqual(workspaceView('A'), {});
const plan: any = { nodes: [
  { id:'a1', task_no:'T004', task_title:'Tumor results', expected_outputs:['figures/UMAP.pdf'], inputs:['data/counts.csv'] },
  { id:'a2', task_no:'T005', task_title:'肿瘤分析' },
],team_roster:[{worker_name:'Robin',worker_type:'R'}] };
assert.deepEqual(findOnCanvas(plan,'robin').map(x=>x.kind),['Specialist']);
for (const q of ['t004', 'Counts', 'umap', 'TUMOR']) assert.equal(findOnCanvas(plan, q)[0].title, 'T004 · Tumor results');
assert.equal(findOnCanvas(plan,'肿瘤')[0].title,'T005 · 肿瘤分析');
assert.equal(plan.nodes[0].id,'a1');
assert.equal(findOnCanvas(null,'demo').length,0);
assert.equal(recoveryHint({status:'completed',error:'401'} as any),'');
assert.match(recoveryHint({status:'failed',error:'401'} as any),/Settings/);
assert.match(recoveryHint({status:'needs_attention',publication_status:'blocked',error:'401'} as any),/File history/);
console.log('Canvas search, project-scoped view preferences and failure hints passed');
