import { build } from 'esbuild';
import { createRequire } from 'node:module';
const result = await build({stdin:{resolveDir:process.cwd(),loader:'tsx',contents:`
  import React from 'react';
  import assert from 'node:assert/strict';
  import { renderToStaticMarkup } from 'react-dom/server';
  import ModelLibrarySettings, { SavedModelCard } from './src/pages/Settings/ModelLibrarySettings';
  import { ClaudeCodeSignInPrompt } from './src/pages/Settings/ClaudeCodeLogin';
  const base = {id:'fixture',name:'My Claude',model:'claude-fixture',provider_id:'claude',
    provider_name:'Claude connection',provider_type:'anthropic',enabled:true,is_default:false,
    verification_status:'verified',verified_at:'2026-11-04T00:00:00Z'};
  const card = model => renderToStaticMarkup(<SavedModelCard model={model} busy={false}
    defaultEnabled={true} onEdit={()=>{}} onDefault={()=>{}} onRemove={()=>{}}/>);
  const html = card(base);
  assert.match(html,/Set as default/);
  assert.match(html,/Last checked:/);
  assert.match(html,/Verified/);
  assert.match(html,/Images not tested/);
  assert.match(card({...base,legacy:true,verification_status:'not_tested'}),/Verification not recorded/);
  assert.match(card({...base,verification:{capabilities:{vision:'failed'}}}),/Image test failed/);
  assert.ok(!html.includes('Use this model'));
  for (const status of ['stale','not_tested','failed']) {
    assert.match(card({...base,verification_status:status}), /button[^>]*disabled[^>]*>[\\s\\S]*?Set as default/);
  }
  const current = card({...base,is_default:true});
  assert.match(current,/Current default/);
  assert.match(current,/button[^>]*disabled[^>]*>[\\s\\S]*?Delete/);
  const cli = card({...base,provider_type:'claude_code'});
  assert.match(cli,/Claude Code login/);
  const page = renderToStaticMarkup(<ModelLibrarySettings presets={[]} onChanged={()=>{}}/>);
  assert.match(page,/AI Models/);
  assert.match(page,/Add model/);
  assert.match(page,/Active Runs keep their model binding/);
  assert.ok(!page.includes('Provider profiles'));
  const prompt = (props = {}) => renderToStaticMarkup(<ClaudeCodeSignInPrompt
    verificationUrl="https://claude.ai/oauth/authorize?fixture=true" code="" onCodeChange={()=>{}} onSubmit={()=>{}} {...props}/>);
  const login = prompt();
  assert.match(login, /<a[^>]*ant-btn-primary/);
  assert.ok(login.includes('href="https://claude.ai/oauth/authorize?fixture=true"'));
  assert.match(login, /target="_blank"/);
  assert.match(login, /rel="noopener noreferrer"/);
  assert.match(login, /Open official sign-in page/);
  assert.match(login, /Opens in a new tab/);
  assert.match(login, /1\\. Open the official page/);
  assert.match(login, /2\\. Paste the authorization code/);
  assert.match(login, /<label for="[^"]+"/);
  assert.match(login, /not a URL or proxy address/);
  assert.match(login, /<button[^>]*disabled[^>]*>[\\s\\S]*?Complete sign-in/);
  const waiting = prompt({verificationUrl:undefined});
  assert.match(waiting, /Preparing sign-in link/);
  assert.ok(!waiting.includes('<a '), 'No clickable target until the CLI supplies a sign-in URL');
  assert.ok(!prompt({code:'fixture-code#fixture-state'}).match(/<button[^>]*disabled/), 'A real code enables submission');
  for (const code of ['http://192.0.2.1:7890', ' https://example.com/login ']) {
    const invalid = prompt({code});
    assert.match(invalid, /aria-invalid="true"/);
    assert.match(invalid, /This is a URL, not an authorization code/);
    assert.match(invalid, /<button[^>]*disabled[^>]*>[\\s\\S]*?Complete sign-in/);
  }
  assert.match(prompt({code:'fixture-code',disabled:true}), /<button[^>]*disabled/);
  console.log('Saved model cards and simplified Settings rendering passed');
`}, bundle:true, packages:'external', platform:'node', format:'cjs', write:false});
new Function('require','module','exports',result.outputFiles[0].text)(createRequire(import.meta.url),{exports:{}},{});
