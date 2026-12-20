import assert from 'node:assert/strict';
import { groupResults } from '../src/pages/BioLab/TaskResults';
import { workspaceRoster, chatDraftKey } from '../src/pages/BioLab/WorkspaceRoster';
import { resolveChatImagePath } from '../src/pages/BioLab/ChatImagePreviewUtils';
import type { StrategyPlan } from '../src/pages/BioLab/BioLabTypes';

const paths = [
  'one/plots/样本.PDF', 'two/plots/样本.png', 'one/plots/样本.png', 'one/plots/single.pdf',
  'report.pdf', 'design.md', 'groups.csv.gz', 'table.tsv', 'analysis.R', 'plots.py', 'large.rds',
];
const items = paths.map(path => ({ path }));
const results = groupResults(items);
assert.equal(results.figures.length, 3);
assert.equal(results.figures[0].pdf, undefined);
assert.equal(results.figures[1].pdf, items[0], 'Pair by full stem, not basename, even with PDF first');
assert.equal(results.figures[2].pdf, items[3]);
assert.equal(results.figures[2].image, undefined);
assert.deepEqual(results.reports.map(file => file.path).sort(), ['design.md', 'report.pdf']);
assert.deepEqual(results.tables, items.slice(6, 8));
assert.deepEqual(results.scripts, items.slice(8, 10));
assert.deepEqual(items.map(f => f.path), paths, 'Grouping must not modify the complete list');
assert.equal(resolveChatImagePath('/workspace/project_data/中文.pdf','/app/files/test'), '/app/files/test/中文.pdf');
assert.equal(resolveChatImagePath('/workspace/project_data2/other.png','/app/files/test'), '/workspace/project_data2/other.png');
const roster = (data: Partial<StrategyPlan>) => workspaceRoster(data as StrategyPlan, name => name);
const nodes = [{ id: 'a1', selected_roster_entry_id: 'r1', worker_type: 'R', selected_worker_id: 1 }] as StrategyPlan['nodes'];
const team = [{ worker_type: 'R', roster_entry_id: 'r1' }, { worker_type: 'R', roster_entry_id: 'r2' }];
const pending = roster({ authority: 'mapcore', nodes, team_roster: team });
assert.equal(pending[0].worker_id, 1);
assert.ok(!pending[1].worker_id, 'Do not resolve an unrelated slot just because the types match');
assert.equal(roster({ authority: 'mapcore', nodes, team_roster: [] }).length, 0);
assert.equal(roster({ authority: 'legacy', nodes, team_roster: [] })[0].worker_id, 1);
assert.deepEqual(roster({ authority: 'mapcore', nodes, team_roster: [team[0], { ...team[1], worker_id: 2 }, team[0]] })
  .map(worker => worker.__key), ['roster:r1', 'roster:r2']);
const key = chatDraftKey('demo', 'roster:r1');
assert.notEqual(key, chatDraftKey('demo', 'roster:r2'));
assert.notEqual(key, chatDraftKey('other', 'roster:r1'));
assert.notEqual(key, chatDraftKey('demo', 'roster:r1', 'a1'));
console.log('Task results, project path and Specialist isolation tests passed.');
