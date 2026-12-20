// Run against a Vite dist directory. All network traffic and mutations are mocked.
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
const { chromium } = createRequire(import.meta.url)('playwright');
const root = path.resolve(process.argv[2] || 'dist');
assert.ok(existsSync(path.join(root, 'index.html')));
const browser = await chromium.launch(process.env.CHROME_PATH ? {executablePath:process.env.CHROME_PATH} : {});
const page = await browser.newPage({viewport:{width:1366,height:840}, reducedMotion:'reduce', serviceWorkers:'block'});
const origin = 'http://studio.test';
const errors = [], writes = [];
const original = 'outputs/T001/figures/response.pdf';
const output = 'outputs/response.png';
const sample = {
  id:'S001', display_id:'S001', title:'Response by group', source:original, status:'ready',
  folder:'studio/S001', sources:[{path:'tables/observations.csv'}], files:[], messages:[], turns:[],
  source_changes:[], unsupported_files:[], specialist:'Alex', environment:{modified:false,verified:false},
};
let current = { ...sample }, noOutputs = false;
const shot = name => process.env.HELP_SHOTS && page.screenshot({path:path.join(process.env.HELP_SHOTS,name+'.png')});
const btn = name => page.getByRole('button',{name:new RegExp(name+'$')});
const pick = async (name,value) => {
  await page.locator('.ant-select').filter({has:page.getByRole('combobox',{name,exact:true})}).click();
  await page.locator('.ant-select-item-option:visible').filter({hasText:value}).first().click();
};
page.on('pageerror',e => errors.push(e.message));
page.setDefaultTimeout(7000);
await page.routeWebSocket('**/*', () => {});
await page.addInitScript(() => { window.EventSource = class { addEventListener() {} removeEventListener() {} close() {} }; });
await page.route('**/*', async route => {
  const req = route.request(), url = new URL(req.url()), api = url.pathname;
  if (url.origin !== origin) return route.abort();
  if (!api.startsWith('/api/')) {
    const file = path.resolve(root, api.startsWith('/assets/') ? '.' + api : 'index.html');
    if (!file.startsWith(root + path.sep) || !existsSync(file)) return route.abort();
    return route.fulfill({path:file});
  }
  const data = req.method() === 'POST' ? req.postDataJSON() : {};
  if (req.method() !== 'GET' && !api.endsWith('/preview')) writes.push({api,data});
  const reply = json => route.fulfill({json});
  if (api === '/api/studio/projects') return reply([{id:'demo',name:'Example project'}]);
  if (api.endsWith('/environments')) return reply([{id:'team',name:'Alex'}]);
  if (api === '/api/studio/projects/demo/tasks') return reply(req.method()==='GET' ? (writes.length ? [current] : []) : current);
  if (noOutputs && api.endsWith('/files')) {
    if (url.searchParams.get('path') === 'outputs') return route.fulfill({status:400,json:{error:'Select a directory'}});
    return reply([{path:'draft.png',name:'draft.png'}, {path:'studio',name:'studio',directory:true}]);
  }
  if (api.endsWith('/files')) return reply([
    {path:original,name:'response.pdf'}, {path:'outputs/code.R',name:'code.R'},
    {path:'outputs/figures',name:'figures',directory:true},
  ]);
  if (api === '/api/studio/tasks/S001') return reply(current);
  if (api.endsWith('/preview')) return reply({path:'previews/' + (data.path===output ? 'edited' : 'original') + data.page + '.png',
    pages:data.path.endsWith('.pdf') ? 2 : 1});
  if (api.endsWith('/file')) {
    const edited = url.searchParams.get('path').includes('edited');
    const color = edited ? '#17867d' : '#48608c';
    const bars = [86,134,96,176,161,234,182,249].map((h,i) =>
      '<rect x="'+(116+i*95)+'" y="'+(365-h)+'" width="47" height="'+h+'" rx="3" fill="'+color+'"/>'+
      '<text x="'+(139+i*95)+'" y="398" text-anchor="middle">'+String.fromCharCode(65+i)+'</text>').join('');
    return route.fulfill({ contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="480" style="font:20px Arial;fill:#22364a">' +
        '<rect width="960" height="480" fill="white"/><text x="84" y="60" font-size="26">Response by group</text>' +
        '<path d="M84 96V365H866" fill="none" stroke="#334155" stroke-width="2"/>'+bars+'</svg>' });
  }
  if (api.endsWith('/messages')) {
    current={...sample, status:'running',activity:'Redrawing figure', messages:[{role:'user',content:data.message,time:1}]};
    return reply(current);
  }
  if (api.endsWith('/stop')) {
    current={...sample, status:'interrupted'};
    return reply({});
  }
  if (api==='/api/settings/models') return reply({code:200,data:{models:[],providers:{},default_route:{}}});
  return reply({code:200,data:[]});
});
try {
  await page.goto(origin+'/studio');
  const app=page.locator('main.task-studio');
  const edit = page.getByRole('textbox',{name:'Figure edit request'});
  await app.locator('[data-bio-help="studio.picker"]').click();
  await page.getByText('Example project',{exact:true}).first().click();
  await btn('Open figure').click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText('response.pdf',{exact:true}).click();
  assert.equal(await dialog.getByText('code.R').count(),0);
  assert.equal(await dialog.getByText('Environment',{exact:true}).isVisible(),false);
  await dialog.getByText('Options',{exact:true}).click();
  await pick('Starting environment','Alex');
  await btn('Open in Studio').click();
  const image = page.locator('.studio-image img');
  await image.waitFor();
  assert.equal(writes.length,1);
  assert.deepEqual(writes[0].data,{title:'response',source:original,instance_id:'team'});
  assert.equal(await page.locator('.studio-figure').count(),1);
  assert.doesNotMatch(await app.innerText(),/Studio files|Sources|Edit history|Environment|Tool Calls|Workspace:|Task Studio|Delete edit task/);
  assert.equal(await page.getByRole('combobox',{name:'Comparison view'}).count(),0);
  await btn('Next page').click();
  await page.getByAltText('Original, page 2').waitFor();
  await page.waitForFunction(()=>document.querySelector('.studio-image img')?.naturalWidth>0);
  await page.mouse.move(4,4);
  await page.waitForTimeout(300);
  await shot('studio-original');
  await page.locator('.studio-image').hover();
  await page.waitForTimeout(700);
  assert.equal(await page.locator('.bio-help-tip').count(),0,'no hover popup over the canvas');
  const draw = async () => {
    const box = await image.boundingBox();
    await page.mouse.move(box.x+box.width*0.12,box.y+box.height*0.27);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width*0.5,box.y+box.height*0.6);
    await page.mouse.up();
    await app.getByText('Selected area · page 2').waitFor();
  };
  await draw();
  await app.locator('.ant-tag-close-icon').click();
  assert.equal(await app.locator('.studio-region').count(),0);
  await draw();
  await edit.fill('Use teal for the selected bars');
  await edit.dispatchEvent('keydown',{key:'Enter',keyCode:229,isComposing:true,bubbles:true});
  assert.equal(writes.length,1);
  await edit.press('Enter');
  await btn('Stop').waitFor();
  const a = writes[1].data.annotation;
  assert.equal(a.page,2);
  assert.equal(a.path,'/workspace/project_data/'+original);
  assert.ok(Math.abs(a.x-0.12)<0.01 && Math.abs(a.width-0.38)<0.01);
  await btn('Stop').click();
  await btn('Send').waitFor();
  current={...sample, status:'completed',
    files:[{path:output,mtime_ns:1},{path:'scripts/plot.R',mtime_ns:1}],
    messages:[{role:'assistant',time:2,content:'Changed the bar color to teal.'}],
    turns:[{id:'1',status:'completed',started_at:1,calls:[{call_id:'c1',tool:'plot',status:'completed',result:'done'}]}]};
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await page.getByAltText('Edited, page 1').waitFor();
  assert.equal(await btn('Next page').count(),0);
  await btn('Conversation').click();
  await app.getByText('Tool Calls · 1').waitFor();
  await btn('Conversation').click();
  await pick('Comparison view','Compare');
  await page.getByAltText('Original, page 1').waitFor();
  await page.mouse.move(4,4);
  await page.waitForTimeout(400);
  await shot('studio-compare');
  await btn('More options').click();
  await page.getByRole('menuitem',{name:/Downloads/}).click();
  assert.match(await dialog.getByText('scripts/plot.R').locator('..').getAttribute('href'),/download=1/);
  await dialog.getByRole('button',{name:'Close'}).click();
  await dialog.waitFor({state:'hidden'});
  await btn('More options').click();
  await page.getByRole('menuitem',{name:/Edit history/}).click();
  await dialog.getByText('File details').waitFor();
  await dialog.getByRole('button',{name:'Close'}).click();
  await dialog.waitFor({state:'hidden'});
  await page.setViewportSize({width:390,height:844});
  await page.waitForTimeout(360);
  await shot('studio-mobile');
  assert.ok(await app.evaluate(el => el.scrollWidth <= el.clientWidth+1));
  await page.getByRole('button',{name:'Open figure',exact:true}).click();
  await dialog.getByText('response.pdf',{exact:true}).click();
  await dialog.getByText('Options',{exact:true}).click();
  await dialog.getByText('Base environment',{exact:true}).waitFor();
  await dialog.getByRole('button',{name:'Close'}).click();
  await dialog.waitFor({state:'hidden'});
  noOutputs=true;
  await btn('Open figure').click();
  await dialog.getByText('draft.png',{exact:true}).click();
  assert.equal(await dialog.getByText('studio',{exact:true}).count(),0);
  assert.equal(await page.getByText('Select a directory',{exact:true}).count(),0);
  assert.deepEqual(writes.map(w=>w.api),['/api/studio/projects/demo/tasks','/api/studio/tasks/S001/messages','/api/studio/tasks/S001/stop']);
  assert.deepEqual(errors,[]);
  console.log('Studio selection, isolated edit, annotation, stop, compare, downloads, history and mobile layout passed.');
} catch (error) {
  console.log(errors,(await page.locator('body').innerText()).slice(0,570));
  await shot('studio-failure');
  throw error;
} finally {await browser.close();}
