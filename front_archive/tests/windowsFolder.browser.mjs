// All requests intercepted: the browser must never provide a disk path or upload data.
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
const { chromium } = createRequire(import.meta.url)('playwright');
const root = path.resolve(process.argv[2] || 'dist');
const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath:process.env.CHROME_PATH } : {});
const page = await browser.newPage({viewport:{width:1300,height:750}, reducedMotion:'reduce', serviceWorkers:'block'});
const origin = 'http://localhost:39871';
const name = '数据 示例 - Win-0123456789abcdef';
const folder = '/app/files/' + name, api = '/api/files/windows-folder';
const token = 'a'.repeat(48), opens = [], posts = [], errors = [];
let selected = false, polls = 0;
page.setDefaultTimeout(7000);
page.on('pageerror', e => errors.push(e.message));
await page.routeWebSocket('**/*', () => {});
await page.addInitScript(() => { window.EventSource = class { addEventListener() {} removeEventListener() {} close() {} }; });
await page.route('**/*', async route => {
  const req=route.request(), url=new URL(req.url()), key=url.pathname;
  if (url.origin !== origin) return route.abort();
  if (!key.startsWith('/api/')) {
    const file = path.resolve(root, key.startsWith('/assets/') ? '.' + key : 'index.html');
    if (!file.startsWith(root+path.sep) || !existsSync(file)) return route.abort();
    return route.fulfill({path:file});
  }
  let data={};
  if (req.method() !== 'GET') posts.push([key+url.search, req.headers()['x-biogpt-picker'],req.postData()]);
  if (key === '/api/files') data={files:[], windows_folder_picker:true};
  if (key === api) return route.fulfill({status:202,json:{code:202,data:{id:token,status:'pending'}}});
  if (key === '/api/files/children') {
    const dir=url.searchParams.get('path') || '';
    const files=dir === '' ? [{name,path:folder,windows_link:true,isFile:false}]
      : dir === folder ? [{name:'raw',path:folder+'/raw',isFile:false,read_only:true},
        {name:'outputs',path:folder+'/outputs',isFile:false}]
      : dir === folder+'/raw' ? [{name:'counts.csv',path:dir+'/counts.csv',isFile:true,read_only:true}] : [];
    data={workDir:'/app/files',files};
  }
  if (key === api+'/'+token) {
    polls++;
    data= !selected ? {status:'cancelled'} : polls < 3 ? {status:'pending'} : {status:'ready',name,path:folder};
  }
  if (key === '/api/projects/workspace') {
    opens.push(url.searchParams.get('project_path'));
    data={authority:'mapcore',project:{name},recent_outcomes:[],in_progress:[],needs_your_decision:[]};
  }
  if (key === '/api/biolab/project-flow/plan') data={authority:'mapcore',nodes:[],team_roster:[],map_revision:1};
  if (key === '/api/settings/models') data={models:[],providers:{},default_route:{}};
  if (['/api/biolab/history','/api/specialist/profiles','/api/settings/model-providers/catalog','/api/worker/chat/file-operations'].includes(key)) data=[];
  return route.fulfill({json:{code:200,data}});
});
try {
  await page.goto(origin+'/workerspace');
  const first = page.getByRole('button',{name:/Open Windows folder/});
  await Promise.all([page.waitForResponse(r => r.url() === origin + api + '/' + token), first.click()]);
  await page.locator('.ant-message-notice').waitFor({state:'hidden'});
  assert.equal(polls,1);
  assert.deepEqual(opens,[]);
  assert.ok(await first.isVisible());
  selected=true;
  await page.locator('[data-bio-help="workspace.picker"]').click();
  const option=page.getByText('Open Windows folder…',{exact:true});
  await option.waitFor();
  await page.waitForTimeout(340);
  if(process.env.HELP_SHOTS) await page.screenshot({path:path.join(process.env.HELP_SHOTS,'windows-picker.png')});
  await option.click();
  await page.locator('.project-workspace-advanced').waitFor();
  assert.deepEqual(opens,[folder]);
  assert.equal(polls,3);
  await page.goto(origin+'/artifacts');
  const row=label => page.locator('.file-tree-node').filter({has:page.getByText(label,{exact:true})});
  const control=(label,action) => row(label).locator('[data-bio-help="files.'+action+'"]');
  await row(name).getByText(name,{exact:true}).click();
  await row('raw').getByText('Read-only',{exact:true}).waitFor();
  assert.equal(await control(name,'deleteFolder').count(),0);
  for(const action of ['deleteFolder','newSubfolder','uploadHere']) {
    assert.equal(await control('raw',action).count(),0);
    assert.equal(await control('outputs',action).count(),1);
  }
  await row('raw').getByText('raw',{exact:true}).click();
  await row('counts.csv').waitFor();
  assert.equal(await row('counts.csv').locator('button').count(),0);
  if(process.env.HELP_SHOTS) await page.screenshot({path:path.join(process.env.HELP_SHOTS,'windows-files.png')});
  assert.deepEqual(posts,[[api,'native',null],[api,'native',null]]);
  assert.deepEqual(errors,[]);
  console.log('Windows picker: cancel/open, no upload or Run, protected raw/ and writable outputs/ passed.');
} catch (error) {
  console.log({errors,opens,posts,polls}, (await page.locator('body').innerText()).slice(0,320));
  throw error;
} finally {await browser.close();}
