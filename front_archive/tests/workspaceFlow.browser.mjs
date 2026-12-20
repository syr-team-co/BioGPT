// Optional headless integration check against a local Vite build.
// All HTTP and WebSocket requests are intercepted. No project or model is used.
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
const { chromium } = createRequire(import.meta.url)('playwright');
const root = path.resolve(process.argv[2] || 'dist');
assert.ok(existsSync(path.join(root, 'index.html')), 'Build the frontend first');
const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
const origin = 'http://biogpt.test';
const folder = '/app/files/Demo';
const worker = { worker_id: 9, roster_entry_id: 'r9', worker_name: 'Dr Example', worker_type: 'Python', skills: [] };
const second = { ...worker, worker_id: 10, roster_entry_id: 'r10', worker_name: 'Second analyst' };
const chatTurns = [];
const node = (n, status = 'completed') => ({
  id: 'a' + n, action_id: 'a' + n, task_no: 'T' + String(n).padStart(3, '0'),
  label: 'Step ' + n, title: 'Step ' + n, task_title: 'Step ' + n, type: 'execution_action',
  authority: 'mapcore', project_id: 'demo', status: status === 'completed' ? 'success' : status,
  action_status: status, action_version: 1, version: 1, delivery_version: 1, card_revision: 5,
  execution_run_id: status === 'awaiting_confirmation' ? null : 'run' + n,
  execution_session_id: 's' + n, execution_mode: 'tool_loop', specialist_instance_id: 'si9',
  selected_worker_id: 9, selected_roster_entry_id: 'r9', selected_worker_name: worker.worker_name,
  started_at: new Date(Date.now() - 5000).toISOString(), worker_type: 'Python',
  summary: 'Recorded result ' + n, inputs: [], outputs: [], expected_outputs: [],
  instruction: 'Summarize observations for step ' + n, specialist_plan: ['Inspect available data', 'Prepare summary'],
  dependencies: n === 1 ? [] : ['a' + (n - 1)],
});
const cards = [node(1), node(2, 'running'), node(3, 'awaiting_confirmation')];
Object.assign(cards[2],{dependency_status:'waiting_upstream',unmet_dependencies:['a2']});
const output = 'outputs/T001';
const figure = output + '/plots/分组图.png';
Object.assign(cards[0],{output_dir:output,task_root_dir:output,inputs:['data/input.csv'],delivery_version:2,
  run_history:[{ execution_run_id:'old1', delivery_version:1, plan_version:1, status:'completed' }]});
const outputFiles = [figure, figure.replace('.png','.pdf'), output+'/tables/values.csv', output+'/scripts/figure.R', output+'/report.md'];
const canvas = { project_id: 'demo', authority: 'mapcore', plan_name: 'Demo', team_roster: [worker],
  map_revision: 81, nodes: cards };
const page = await browser.newPage({ viewport: {width: 1392, height: 896}, reducedMotion: 'reduce', serviceWorkers: 'block' });
const errors = [], writes = [], requests = [];
let mismatch = false, release;
const gate = new Promise(resolve => { release = resolve; });
const shots = async name => {
  if (process.env.HELP_SHOTS) await page.screenshot({ path: path.join(process.env.HELP_SHOTS, name+'.png') });
};
page.on('pageerror', error => errors.push(error.message));
page.setDefaultTimeout(6500);
await page.routeWebSocket('**/*', () => {});
await page.addInitScript(() => {
  window.EventSource = class {
    constructor(url) {
      if (url.includes('/plan/stream')) {
        window.planStream = this;
        window.streamUrl = url;
      } else if (url.includes('init_context_stream')) {
        setTimeout(() => this.onmessage?.({data:'{"type":"done"}'}), 10);
      }
    }
    addEventListener() {}
    removeEventListener() {}
    close() {}
  };
});
await page.route('**/*', async route => {
  const req = route.request(), url = new URL(req.url()), api = url.pathname;
  if (url.origin !== origin) return route.abort();
  if (!api.startsWith('/api/')) {
    const local = path.resolve(root, api.startsWith('/assets/') ? '.' + api : 'index.html');
    if (!local.startsWith(root + path.sep) || !existsSync(local)) return route.abort();
    return route.fulfill({path: local});
  }
  requests.push(api + url.search);
  if (req.method() !== 'GET') writes.push(req.method() + ' ' + api);
  let data = {};
  if (api === '/api/files') data = { files: [{path:folder, name:'Demo', isFile:false}] };
  if (api === '/api/projects/workspace') data = { authority:'mapcore', project:{name:'Demo'},
    recent_outcomes:[], in_progress:[], needs_your_decision:[] };
  if (api === '/api/biolab/history') { await gate; data = []; }
  if (api === '/api/worker/chat/file-operations') data = [];
  if (api === '/api/worker/chat/history') data = {messages:[],
    ...(url.searchParams.get('worker_id') === '10' ? second : worker)};
  if (api === '/api/files/project-attachments') {
    data = {attachment:{attachment_id:'att9',name:'Only9.txt',path:'uploads/Only9.txt'}};
  }
  if (api === '/api/worker/chat/runs') {
    chatTurns.push(req.postDataJSON());
    // A rejected turn must not trigger a retry or any task mutation.
    return route.fulfill({ json: { code: 409, msg: 'Mock chat unavailable' } });
  }
  if (api === '/api/files/tasks/a1/planning-context') data = {action_id:'a1',expected_action_version:1,
    operation:'modify',task_no:'T001',worker};
  if (api === '/api/biolab/project-flow/plan') {
    const id = url.searchParams.get('action_id');
    data = id ? { ...cards.find(item => item.id === id), card_revision: mismatch ? 6 : 5 } : canvas;
  }
  if (api === '/api/files/tasks/a1/unit' && requests.filter(u => u.startsWith(api)).length > 1) {
    data = {results:{file_changes:[]}, run:{references:[],skills:[]}};
  }
  if (api === '/api/files/workspace-search') data = { items: [{kind:'Figure',path:'outputs/Example.png'}] };
  if (api === '/api/files/tasks/a1/runs/old1') data = { ...cards[0], status:'completed', execution_run_id:'old1',
    delivery_version:1, output_dir:'archive/T001/v1', summary:'Previously archived',
    output_bundle:{root_path:'archive/T001/v1',files:[{path:'archive/T001/v1/history-only.png'}]} };
  if (api === '/api/files/output-bundle') data = {files:outputFiles.map(path=>({path,name:path.split('/').pop()}))};
  if (api === '/api/files/preview') data = { type:'image', imgResult: '/api/demo.png', downloadUrl: '/api/demo.png' };
  if (api === '/api/demo.png') return route.fulfill({contentType:'image/png',
    body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64')});
  if (api === '/api/files/figure-index') data = { studio_project_id:'demo', path:url.searchParams.get('path'),
    publication:{task_no:'T001',action_id:'a1',version:2,previous:'outputs/older.png'},
    scripts:[{path:'outputs/plot.R',figure_lines:[18],association:'same_run'}], data:[] };
  if (api === '/api/settings/models') data = { models:[], providers:{}, default_route:{} };
  if (['/api/settings/model-providers/catalog','/api/specialist/profiles'].includes(api)) data = [];
  if (api === '/api/studio/projects') data = [{ id:'demo',name:'Demo' }];
  if (api === '/api/studio/projects/demo/files') data = [{ path:figure,name:'分组图.png',directory:false }];
  if (['/api/studio/projects/demo/tasks','/api/studio/projects/demo/environments'].includes(api)) data = [];
  if (api.startsWith('/api/studio/')) return route.fulfill({json:data});
  return route.fulfill({json:{code:200,data}});
});
const btn = name => page.getByRole('button',{name:new RegExp(name+'$')}).first();
const mark = key => page.locator('[data-bio-help="'+key+'"]:visible').first();
const card = id => page.locator('.react-flow__node[data-id="'+id+'"]');
const count = needle => requests.filter(item => item.includes(needle)).length;
const stream = payload => page.evaluate(value => window.planStream.onmessage({ data:JSON.stringify(value) }), payload);
const search = page.getByRole('combobox',{name:'Search project'});
try {
  await page.goto(origin+'/workerspace');
  await mark('workspace.picker').click();
  await page.getByText('Demo',{exact:true}).first().click();
  // Selecting a project goes straight to its canvas, without creating a Run.
  const guide = async () => {
    await mark('nav.help').click();
    await mark('canvas.guide').click();
  };
  await mark('canvas.find').waitFor();
  await card('a2').waitFor();
  assert.equal(count('view=canvas'),1);
  assert.equal(count('adopt_legacy'),0);
  assert.equal(count('view=card'),0);
  assert.equal(count('/api/biolab/history'),1);
  assert.match(await page.evaluate(() => window.streamUrl), /since=81/);
  assert.match(await card('a2').innerText(),/Waiting for first tool call/);
  await stream({type:'activity_update',activity:{run2:{run_id:'run2',latest_call:{
    sequence:3,tool:'inspect_files',status:'running',description:'PRIVATE TOOL DESCRIPTION'}}}});
  await card('a2').getByText('Reading files · #3').waitFor();
  await stream({type:'activity_update',activity:{run2:{run_id:'run2',latest_call:{
    sequence:2,tool:'run_shell',status:'completed'}}}});
  await page.waitForTimeout(130);
  assert.match(await card('a2').innerText(), /Reading files · #3/);
  assert.doesNotMatch(await card('a2').innerText(), /PRIVATE TOOL DESCRIPTION/);
  release();
  await page.waitForTimeout(220);
  await shots('workspace');
  const opacity = await card('a3').locator('.task-card').evaluate(el => {
    const chain=[];
    for(let node=el;node;node=node.parentElement) if(getComputedStyle(node).opacity !== '1') chain.push([node.className,getComputedStyle(node).opacity]);
    return chain;
  });
  assert.deepEqual(opacity,[]);
  assert.match(await card('a3').innerText(), /Waiting for inputs/);
  assert.ok(await card('a3').getByRole('button',{name:'Run',exact:true}).isDisabled());
  assert.deepEqual(await card('a1').getByRole('button').allTextContents(), ['View results','']);
  assert.equal(await card('a2').getByRole('button',{name:/Pause|Cancel run/}).count(),2);
  assert.equal(await card('a3').getByRole('button',{name:/Run|Edit/}).count(),2);
  assert.equal(count('runtime_status'),0,'Closed project settings do not poll resources');
  await btn('Project settings').click();
  await page.getByText('Reset project state',{exact:true}).waitFor();
  await page.waitForTimeout(160);
  assert.equal(count('runtime_status'),1);
  await page.mouse.click(670,78);
  await page.keyboard.press('Control+k');
  await search.fill('T002');
  await page.keyboard.press('Enter');
  await search.waitFor({state:'hidden'});
  await page.waitForTimeout(420);
  assert.equal(count('view=card'),0,'Finding or hovering never requests a full plan');
  mismatch = true;
  await card('a2').getByText(/T002/).first().dblclick();
  await page.getByText(/This task changed/).waitFor();
  assert.equal(count('view=card'),1);
  mismatch = false;
  await btn('Retry').click();
  await page.locator('.task-center-drawer:visible').getByText('Current status',{exact:true}).last().waitFor();
  await page.mouse.move(1,1);
  await page.waitForTimeout(360);
  await shots('workspace-detail');
  await btn('Close task details').click();
  // A cached, previously opened card must not bypass a new revision check.
  mismatch = true;
  await guide();
  await page.getByRole('button',{name:/Check progress · T002/}).click();
  await page.getByText(/This task changed/).waitFor();
  assert.equal(await page.locator('.ant-popover:visible [data-testid="task-current-status"]').count(),0);
  mismatch = false;
  await btn('Close task details').click();
  await guide();
  await page.getByRole('button',{name:/Explore results · T001/}).click();
  const results = page.locator('.task-center-drawer:visible');
  const tile = results.getByRole('button',{name:'分组图.png',exact:true});
  await tile.waitFor();
  assert.equal(count('output-bundle'),1);
  assert.match(requests.find(x => x.includes('output-bundle')), /run_id=run1/);
  assert.equal(await results.locator('.task-result-tile').count(),1);
  await results.getByRole('button',{name:'Open 分组图.pdf'}).waitFor();
  await page.waitForTimeout(340);
  await shots('task-results');
  await tile.click();
  await btn('Edit in Studio').waitFor();
  await page.getByRole('link',{name:'Open / Download',exact:true}).waitFor();
  await page.keyboard.press('Escape');
  await btn('Edit in Studio').waitFor({state:'hidden'});
  assert.equal(await results.locator('.task-result-tile').count(),1,'Closing preview must not duplicate the gallery');
  await tile.click();
  await btn('Edit in Studio').click();
  const picker = page.getByRole('dialog').filter({hasText:'Choose an original project figure'});
  await picker.locator('.studio-path').filter({hasText:figure}).waitFor();
  assert.equal(await btn('Edit in Studio').isVisible(),false);
  await picker.getByRole('button',{name:'Cancel'}).click();
  await mark('nav.workspace').click();
  await tile.waitFor();
  assert.equal(count('output-bundle'),1,'Studio round trip retains results');
  const switchVersion = async name => {
    await results.locator('.ant-select').first().click();
    await page.locator('.ant-select-item-option:visible').filter({hasText:name}).click();
  };
  await switchVersion('v1 ·');
  await results.getByRole('button',{name:'history-only.png',exact:true}).waitFor();
  assert.equal(await tile.isVisible(),false);
  assert.equal(count('output-bundle'),1,'Historical versions never enumerate the current directory');
  assert.equal(await results.getByRole('button',{name:'Update',exact:true}).count(),0);
  await switchVersion('v2 · Current');
  await tile.waitFor();
  assert.equal(count('output-bundle'),1,'Reuse the verified file list of the same Run');
  await results.getByRole('tab',{name:'Plan',exact:true}).click();
  await results.getByText('Task plan',{exact:true}).first().waitFor();
  const openResults = card('a1').getByRole('button',{name:'View results',exact:true});
  await openResults.click();
  await tile.waitFor();
  await results.getByRole('tab',{name:'Plan',exact:true}).click();
  await openResults.click();
  await tile.waitFor();
  assert.equal(count('output-bundle'),1,'Switching panel tabs reuses the Run listing');
  await page.getByRole('tab',{name:'Activity',exact:true}).click();
  const alert = page.getByRole('alert').filter({visible:true}).filter({hasText:'Incomplete result history'});
  await alert.getByRole('button',{name:'Retry'}).click();
  await page.getByText('No file changes recorded for this run.',{exact:true}).last().waitFor();
  assert.ok(requests.some(url => url.includes('view=card') && url.includes('action_id=a1')));
  await btn('Close task details').click();
  await page.keyboard.press('Control+k');
  await search.fill('Example.png');
  await page.getByRole('option',{name:/Example\.png/}).click();
  await btn('Ask Specialist').waitFor();
  await btn('Compare versions').click();
  await page.getByText('Previous version',{exact:true}).waitFor();
  await shots('workspace-compare');
  await page.keyboard.press('Escape');
  await btn('Sources').click();
  await page.getByText(/plot.R.+L18/).waitFor();
  assert.equal(requests.filter(p => p.includes('/api/files/figure-index') && p.includes('Example.png')).length,1);
  await btn('Sources').click();
  await btn('Ask Specialist').click();
  await page.waitForFunction(() => [...document.querySelectorAll('textarea')].some(el =>
    el.getClientRects().length && el.value.includes('outputs/Example.png')));
  // An example is an editable suggestion, not an implicit request. Even if a
  // project becomes empty, the Specialist's unsent draft must be preserved.
  const chat = page.locator('.specialist-chat-drawer');
  await chat.locator('textarea:visible').first().fill('Keep my draft.');
  await chat.locator('.ant-drawer-close').click();
  await chat.locator('textarea:visible').first().waitFor({state:'hidden'});
  await card('a1').getByRole('button',{name:'Task actions'}).click();
  await page.getByRole('menuitem',{name:'Update',exact:true}).click();
  await page.waitForFunction(() => [...document.querySelectorAll('textarea')].some(el =>
    el.getClientRects().length && el.value.includes('Please modify T001')));
  assert.doesNotMatch(await chat.locator('textarea:visible').first().inputValue(),/Keep my draft/);
  await chat.locator('textarea:visible').first().fill('Revision only');
  await chat.locator('.ant-drawer-close').click();
  await chat.locator('textarea:visible').first().waitFor({state:'hidden'});
  await stream({type:'plan_update',plan:{...canvas,nodes:[],team_roster:[],map_revision:82}});
  await page.locator('.canvas-starter').getByRole('button',{name:'Add Specialist'}).waitFor();
  assert.equal(await page.locator('.workspace-chat-invite:visible,.workspace-chat-bar:visible').count(),0);
  await stream({type:'plan_update',plan:{...canvas,nodes:[],map_revision:83}});
  await mark('canvas.draft').click();
  const composer = chat.locator('textarea:visible').first();
  await composer.waitFor();
  await page.waitForFunction(() => [...document.querySelectorAll('.specialist-chat-drawer textarea')]
    .some(el => el.getClientRects().length && el.value.includes('wait for my approval')));
  const draft = await composer.inputValue();
  assert.match(draft,/Keep my draft\./);
  assert.match(draft,/wait for my approval/);
  assert.doesNotMatch(draft,/Revision only|Please modify/);
  assert.equal(count('view=canvas'),1,'No repeated bootstrap loads');
  assert.deepEqual(errors,[]);
  assert.deepEqual(writes,[]);
  await chat.locator('.ant-drawer-close').click();
  await chat.locator('textarea:visible').first().waitFor({state:'hidden'});
  await stream({type:'plan_update',plan:{...canvas,team_roster:[worker,second],map_revision:84}});
  await card('a1').waitFor();
  assert.equal(await results.isVisible(),false,'A removed task cannot reopen its panel after refresh');
  const dock = page.locator('.workspace-chat-bar');
  const field = dock.getByRole('textbox');
  const select = async name => {
    await dock.locator('.ant-select').click();
    await page.locator('.ant-select-item-option-content:visible').filter({hasText:name}).first().click();
  };
  await field.fill('Private draft 9');
  await select(second.worker_name);
  assert.equal(await field.inputValue(),'');
  await field.fill('Private draft 10');
  await select(worker.worker_name);
  assert.equal(await field.inputValue(),'Private draft 9');
  await dock.getByRole('button',{name:'Open Specialist Chat'}).click();
  await composer.waitFor();
  assert.equal(await composer.inputValue(),'Private draft 9');
  await composer.fill('Updated by 9');
  await chat.locator('input[type=file]').setInputFiles({name:'Only9.txt', mimeType:'text/plain', buffer: Buffer.from('Fixture')});
  await chat.getByText('Only9.txt',{exact:true}).first().waitFor();
  await chat.locator('.ant-drawer-close').click();
  await field.waitFor();
  assert.equal(await field.inputValue(),'Updated by 9');
  await dock.getByText('Review files').waitFor();
  assert.ok(await dock.getByRole('button',{name:'Send to Specialist'}).isDisabled());
  await select(second.worker_name);
  assert.equal(await field.inputValue(),'Private draft 10');
  await field.dispatchEvent('keydown',{key:'Enter',code:'Enter',keyCode:229,isComposing:true,bubbles:true});
  await field.press('Shift+Enter');
  assert.equal(chatTurns.length,0);
  await field.fill('Ask only 10');
  await field.press('Enter');
  await chat.locator('.specialist-chat-message').filter({hasText:'Ask only 10'}).first().waitFor();
  await page.waitForTimeout(180);
  assert.deepEqual(writes,['POST /api/files/project-attachments','POST /api/worker/chat/runs']);
  assert.equal(chatTurns[0].worker_id,10);
  assert.equal(chatTurns[0].roster_entry_id,'r10');
  assert.equal(chatTurns[0].message,'Ask only 10');
  assert.equal(chatTurns[0].task_plan_context,undefined);
  assert.deepEqual(chatTurns[0].attachments,[]);
  await chat.locator('.ant-drawer-close').click();
  await field.waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.waitForTimeout(260);
  await page.locator('.ant-message-notice:visible').first().waitFor({state:'hidden'});
  await shots('workspace-mobile');
  for (const selector of ['.workspace-chat-bar', '.workspace-chat-bar textarea', '.workspace-chat-bar button']) {
    const box = await page.locator(selector).last().boundingBox();
    assert.ok(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= 391 && box.y + box.height <= 845,
      'Visible on a narrow screen: ' + selector);
  }
  await page.setViewportSize({width:1392,height:896});
  await btn('Projects').click();
  await mark('workspace.open').waitFor();
  assert.deepEqual(writes,['POST /api/files/project-attachments','POST /api/worker/chat/runs']);
  assert.deepEqual(errors,[]);
  console.log('Canvas, revision guards, chat isolation, results, archive, Studio round trip, shortcuts, narrow layout and projects navigation passed');
} catch (error) {
  console.log('Page errors', errors, 'writes', writes, 'requests', requests.slice(-16));
  console.log((await page.locator('body').innerText()).slice(0,1100));
  await shots('workspace-failure');
  throw error;
} finally {
  release();
  await browser.close();
}
