// Optional browser smoke test: pass a Vite build directory and install Playwright
// (or set NODE_PATH). All browser requests are intercepted; no live API is used.
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
const { chromium } = createRequire(import.meta.url)('playwright');
const root = path.resolve(process.argv[2] || 'dist');
assert.ok(existsSync(path.join(root, 'index.html')), 'Build the frontend first');
const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
const origin = 'http://biogpt.test';
const failures = [];
const writes = [];
const screenshot = async (page, name) => {
  if (process.env.HELP_SHOTS) await page.screenshot({path: path.join(process.env.HELP_SHOTS, name+'.png')});
};
async function setup(options) {
  const page = await browser.newPage({ reducedMotion: 'reduce', serviceWorkers: 'block', ...options });
  await page.routeWebSocket('**/*', () => {});
  await page.addInitScript(() => {
    window.EventSource = class {
      addEventListener() {}
      removeEventListener() {}
      close() {}
    };
  });
  page.setDefaultTimeout(4400);
  page.on('pageerror', error => { failures.push(error.message); console.error(error.message.slice(0,250)); });
  await page.route('**/*', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname.startsWith('/api/')) {
      if (req.method() !== 'GET') writes.push([req.method(),url.pathname]);
      if (url.pathname === '/api/studio/projects') return route.fulfill({json:[]});
      const data = url.pathname === '/api/files'
        ? { files: [{path:'/app/files/Demo',name:'Demo',isFile:false}] }
        : url.pathname === '/api/settings/models' ? {models:[],providers:{},default_route:{}}
        : url.pathname === '/api/projects/workspace'
        ? { authority: 'mapcore', project:{name:'Demo'}, recent_outcomes: [], in_progress: [], needs_your_decision: [] }
        : ['/api/settings/model-providers/catalog','/api/specialist/profiles'].includes(url.pathname) ? [] : {};
      return route.fulfill({json:{code:200,data}});
    }
    const local = path.resolve(root, url.pathname.startsWith('/assets/') ? '.' + url.pathname : 'index.html');
    if (!local.startsWith(root + path.sep) || !existsSync(local)) return route.abort();
    return route.fulfill({ path: local });
  });
  await page.goto(origin+'/workerspace');
  await page.getByRole('heading',{name:'Your first project'}).waitFor();
  return page;
}
try {
  const p = await setup({ viewport: {width: 1380, height: 856} });
  p.on('console',msg => { if (msg.type() === 'error') console.log('console:',msg.text().slice(0,200)); });
  const mark = key => p.locator('[data-bio-help="' + key + '"]:visible').first();
  const tip = p.locator('.bio-help-tip');
  const showTip = async (key, contains) => {
    await mark(key).hover();
    await tip.waitFor();
    assert.match(await tip.innerText(), contains, key);
    const box = await tip.boundingBox();
    assert(box.x >= 0 && box.y >= 0 && box.x + box.width <= p.viewportSize().width && box.y + box.height <= p.viewportSize().height);
  };
  await screenshot(p,'welcome');
  await showTip('workspace.chooseFirst',/Select a project first/);
  await screenshot(p,'disabled');
  await p.keyboard.press('Escape');
  await tip.waitFor({state:'hidden'});
  await showTip('nav.files',/upload your data/i);
  await showTip('workspace.picker',/Choose a project/);
  await p.mouse.move(1,1);
  await tip.waitFor({state:'hidden'});
  await mark('workspace.model').focus();
  await p.keyboard.press('Tab');
  await tip.waitFor();
  assert.ok(await p.locator(':focus').getAttribute('aria-describedby'));
  await p.keyboard.press('Escape');
  await tip.waitFor({state:'hidden'});
  assert.equal(await p.locator(':focus').getAttribute('aria-describedby'),null);
  await p.keyboard.press('?');
  const search = p.getByRole('textbox',{name:'Search all help'});
  await search.fill('resume');
  await p.getByText('Resume after interruption',{exact:true}).waitFor();
  await p.waitForTimeout(400);
  await screenshot(p,'search');
  await search.fill('refresh projects');
  await p.getByRole('button',{name:'Locate: Refresh projects'}).click();
  await p.locator('[data-bio-located]').waitFor();
  await mark('nav.help').click();
  await p.getByRole('switch',{name:'Hover and keyboard tips'}).click();
  await p.reload();
  await mark('workspace.files').hover();
  await p.waitForTimeout(750);
  assert.equal(await tip.count(),0);
  await mark('nav.help').click();
  await p.getByRole('switch',{name:'Hover and keyboard tips'}).click();
  await p.getByRole('button',{name:'Close',exact:true}).first().click();
  await search.waitFor({ state:'hidden' });
  await p.getByRole('link',{name:'Open Settings'}).click();
  await mark('settings.resources').click();
  await showTip('settings.reset',/reset/i);
  await mark('settings.reset').click();
  const warning = p.locator('.ant-modal-confirm-title').filter({hasText:'Reset all settings?'});
  await warning.waitFor();
  await p.waitForTimeout(380);
  await screenshot(p,'reset');
  assert.equal(await p.locator(':focus').innerText(),'Cancel','Keep destructive action out of initial focus');
  await p.getByRole('button',{name:'Cancel',exact:true}).click();
  await warning.waitFor({state:'hidden'});
  await mark('nav.files').click();
  await showTip('files.newRoot',/project folder/i);
  await mark('nav.studio').click();
  await showTip('studio.picker',/project/i);
  await mark('nav.specialists').click();
  await mark('nav.workspace').click();
  await mark('workspace.picker').click();
  await p.keyboard.type('?');
  assert.equal(await search.isVisible(),false);
  await p.keyboard.press('Escape');
  await p.reload();
  await mark('workspace.picker').click();
  await p.getByText('Demo',{exact:true}).first().click();
  await mark('workspace.back').click();
  await showTip('workspace.open', /does not start/);
  await mark('workspace.edit').click();
  await p.getByText('Project definition',{exact:true}).waitFor();
  await p.waitForTimeout(400);
  await showTip('workspace.objective',/learn/);
  await p.getByRole('button',{name:'Cancel',exact:true}).last().click();
  await mark('nav.help').click();
  await p.locator('.bio-help-demo').click();
  const tour = p.getByRole('dialog',{ name: 'Quick tours' });
  await tour.waitFor();
  await p.keyboard.press('Escape');
  await tour.waitFor({ state: 'hidden' });
  assert.deepEqual(writes,[]);
  const phone = await setup({viewport:{width:375,height:780},isMobile:true,hasTouch:true});
  await screenshot(phone,'narrow');
  await phone.getByRole('button',{name:'Help',exact:true}).tap();
  await phone.getByRole('textbox',{name:'Search all help'}).fill('cancel');
  await phone.getByText('Cancel this run',{exact:true}).waitFor();
  await phone.waitForTimeout(400);
  await screenshot(phone,'touch');
  assert.equal(await phone.locator('.bio-help-tip').count(),0);
  assert.deepEqual(writes,[]);
  assert.deepEqual(failures,[]);
  console.log('Desktop and touch help, disabled hints, keyboard, settings safety and tab navigation passed');
} catch (error) {
  for (const context of browser.contexts()) for (const page of context.pages()) {
    console.log(page.url(),(await page.locator('body').innerText()).slice(0,430));
    await screenshot(page, 'failure');
  }
  throw error;
} finally { await browser.close(); }
