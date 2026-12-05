import { build } from 'esbuild';
import { createRequire } from 'node:module';
const unit = await build({entryPoints:['tests/modelProviders.test.ts'], bundle:true,
  platform:'node',format:'esm',write:false});
await import(`data:text/javascript;base64,${Buffer.from(unit.outputFiles[0].text).toString('base64')}`);
const ui = await build({stdin:{resolveDir:process.cwd(),loader:'tsx',contents:`
  import React from 'react';
  import assert from 'node:assert/strict';
  import { renderToStaticMarkup } from 'react-dom/server';
  import ModelProviderSettings, { ProbeSummary } from './src/pages/Settings/ModelProviderSettings';
  import { codexModelOptions } from './src/pages/Settings/CodexModelPicker';
  const candidates = [{id:'gpt-6.1-sol',label:'Sol',source:'suggested'},
    {id:'gpt-5.5',label:'Legacy',source:'local_cache'}];
  const retired = ['gpt-5.5'];
  const options = codexModelOptions(candidates, 'gpt-6.1-sol', retired);
  assert.deepEqual(options.map(row=>row.value), ['gpt-6.1-sol']);
  assert.equal(options[0].disabled, false);
  const oldSelection = codexModelOptions(candidates, 'gpt-5.5', retired)[0];
  assert.equal(oldSelection.disabled, true);
  assert.match(oldSelection.label, /retired for ChatGPT sign-in/);
  const custom = codexModelOptions(candidates, 'future-custom-model', retired)[0];
  assert.equal(custom.value, 'future-custom-model');
  assert.equal(custom.disabled, false);
  const route = {provider_id:'claude',model:'fixture-model',enabled:true};
  const p = {display_name:'Claude API', provider_type:'anthropic', provider_family:'anthropic',
    base_url:'https://api.anthropic.com/v1',api_key_source:'secret',enabled:true,
    has_api_key:true,test_model:'fixture-model'};
  const callbacks = Object.fromEntries(['onAdd','onRemove','onSave','onField','onSelectProvider','onEnabled',
    'onSelectModel','onUse','onTest','onVision','onLogin','onLogout','onCancelLogin'].map(k=>[k,()=>{}]));
  const html = renderToStaticMarkup(<ModelProviderSettings providers={{claude:p}} presets={[]}
    route={route} savedRoute={route} saving={false} testingId="" results={{}} vision={{}}
    loginStatuses={{}} loginStartingId="" logoutId="" fixedIds={new Set()} {...callbacks}/>);
  assert.match(html,/Default model/);
  assert.match(html,/Provider profiles/);
  assert.match(html,/Credentials configured/);
  assert.match(html,/Verify model/);
  assert.match(html,/Use this model/);
  assert.match(html,/Active Runs keep their model binding/);
  assert.match(html,/Claude API keys only/);
  assert.match(html,/Connection and credential settings/);
  assert.ok(!html.includes('<details open'), 'Advanced settings start collapsed');
  assert.match(html,/has not been tested/, 'Configured is never shown as verified');
  assert.match(html,/<button[^>]*disabled[^>]*><span>Use this model/, 'Use requires matching tool verification');
  const summary = renderToStaticMarkup(<ProbeSummary result={{ok:true,requested_model:'m',tool_protocol:'native',
    capabilities:{authentication:'verified',chat:'verified',tool_calls:'verified',vision:'not_tested'}}}/>);
  assert.match(summary,/Chat: Passed/); assert.match(summary,/Tool Calls: Passed/);
  assert.match(summary,/Images: Not tested/);
  const cliHtml = renderToStaticMarkup(<ModelProviderSettings providers={{code:{...p,display_name:'Claude Code login',
    provider_type:'claude_code',api_key_source:'none',claude_config_dir:'instance/claude-code'}}} presets={[]}
    route={{...route,provider_id:'code'}} saving={false} testingId="" results={{}} vision={{}}
    loginStatuses={{}} loginStartingId="" logoutId="" fixedIds={new Set()} {...callbacks}/>);
  assert.match(cliHtml,/Sign in with Claude Code/);
  assert.match(cliHtml,/Check login/);
  assert.match(cliHtml,/Official CLI login/);
  assert.match(cliHtml,/Verify model/);
  assert.ok(!cliHtml.includes('Enter your API key'), 'CLI profile never asks for subscription tokens or API keys');
  console.log('Model provider Settings rendering tests passed');
`},bundle:true,packages:'external',platform:'node',format:'cjs',write:false});
new Function('require','module','exports',ui.outputFiles[0].text)(createRequire(import.meta.url),{exports:{}},{});
