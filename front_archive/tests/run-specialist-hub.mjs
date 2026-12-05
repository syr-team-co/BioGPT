// UI-only regression checks; no network, containers or project mutations.
import { build } from 'esbuild';
import { createRequire } from 'node:module';
for (const test of ['pageNavigation', 'workerEditSave']) {
  const result = await build({ entryPoints: [`tests/${test}.test.ts`], bundle: true,
    platform: 'node', format: 'esm', write: false });
  await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`);
}

const ui = await build({ stdin: { resolveDir: process.cwd(), loader: 'tsx', contents: `
  import React from 'react';
  import assert from 'node:assert/strict';
  import fs from 'node:fs';
  import { renderToStaticMarkup } from 'react-dom/server';
  import SpecialistHub from './src/pages/SpecialistStudio';
  import SpecialistSkillsList from './src/pages/WorkerCenter/SpecialistSkillsList';
  const html = renderToStaticMarkup(<SpecialistHub />);
  assert.match(html, /Manage Specialist/);
  assert.match(html, /New Specialist/);
  assert.match(html, /Search by Specialist name/);
  assert.match(html, /Refresh/);
  for (const removed of ['Reusable Specialist Profiles', 'Reusable profiles', 'Project instances',
    'Package environments', 'Specialist Profile Builder', 'worker-center-summary-grid', 'ant-tabs',
    'Open Runtime Center', 'Choose a project']) assert.ok(!html.includes(removed), removed);
  const layout = fs.readFileSync('src/pages/index.tsx', 'utf8');
  assert.match(layout, /product-brand-title">BioGPT</);
  assert.match(layout, /PROJECTS WITH SPECIALISTS/);
  const editor = fs.readFileSync('src/pages/WorkerCenter/index.tsx', 'utf8');
  assert.ok(!editor.includes('worker-card-metrics'));
  const actions = editor.split('<div className="worker-card-actions">')[1].split('</Card>')[0];
  for (const label of ['Manage', 'Edit', 'Save', 'Delete']) assert.ok(actions.includes(label));
  for (const removed of ['Save Snapshot', 'MEMORY.md', '>Skills<']) assert.ok(!actions.includes(removed));
  assert.equal(actions.split('</Button>').length - 1, 4);
  assert.ok(editor.includes('workerForm.getFieldsValue(true)'));
  assert.ok(editor.includes('creatingWorker || Object.keys(requestValues).length'));
  assert.ok(!editor.includes('Manage Skills'));
  assert.ok(!editor.includes('skillsDrawerWorker'));
  assert.ok(editor.includes('children: skillManagementPanel'));
  // Nested Create form must not sit inside a native profile <form> element.
  assert.ok(editor.includes('form={workerForm} layout="vertical" component="div"'));
  for (const operation of ['Create', 'Download']) assert.ok(editor.includes("label: '" + operation + "'"));
  const localSkill = {id:'local-skill', display_name:'Local workflow', enabled:true, description:'Reusable workflow'};
  const builtinSkill = {id:'builtin-skill', display_name:'Shared workflow', is_builtin:true};
  const skillProps = {loading:false, onEdit:()=>{}, onDelete:()=>{}};
  const skillList = renderToStaticMarkup(<SpecialistSkillsList {...skillProps} skills={[localSkill, builtinSkill]} />);
  assert.match(skillList, /Local workflow/);
  assert.match(skillList, /Shared workflow/);
  assert.equal(skillList.split('>Edit</span>').length - 1, 1);
  assert.equal(skillList.split('>Delete</span>').length - 1, 1);
  assert.match(skillList, /Read-only/);
  assert.ok(skillList.includes('<summary>Technical details</summary>'));
  assert.doesNotMatch(skillList, /<details[^>]*open/);
  const builtinsOnly = renderToStaticMarkup(<SpecialistSkillsList {...skillProps} skills={[builtinSkill]} />);
  assert.ok(!builtinsOnly.includes('>Edit</span>') && !builtinsOnly.includes('>Delete</span>'));
  assert.match(renderToStaticMarkup(<SpecialistSkillsList {...skillProps} skills={[]} />), /No Skills available/);
  assert.match(renderToStaticMarkup(<SpecialistSkillsList {...skillProps} loading skills={[]} />), /ant-spin/);
  console.log('Unified Skills actions, built-in read-only guard, empty/loading states and folded metadata passed');
  console.log('Specialist Hub management-only rendering and BioGPT branding passed');
` }, bundle: true, packages: 'external', platform: 'node', format: 'cjs', write: false,
  loader: { '.scss': 'empty', '.css': 'empty' },
  define: { 'process.env.REACT_APP_API_BASE_URL': '""' } });
new Function('require', 'module', 'exports', ui.outputFiles[0].text)(createRequire(import.meta.url), { exports: {} }, {});
