import assert from 'node:assert/strict';
import { canUseTest, probeKey, providerDraft, selectionForProvider, testModel } from '../src/pages/Settings/ModelProviderUtils';
import type { ModelProviderPreset, ModelProviderTestVO } from '../src/apis/type';

const preset: ModelProviderPreset = {id:'anthropic', label:'Claude API', provider_type:'anthropic',
  base_url:'https://api.anthropic.com/v1', api_key_env:'ANTHROPIC_API_KEY', models:['fixture'], auth:'api_key'};
const provider = providerDraft(preset);
assert.equal(provider.provider_type, 'anthropic');
assert.equal(provider.api_key_source, 'secret');
assert.equal(provider.api_key, '');
assert.equal(provider.test_model, '', 'No silent model selection on add');
const route = {provider_id:'codex', model:'codex-model', display_name:'Worker', enabled:true};
assert.equal(selectionForProvider(route,'claude',provider).model, '', 'Never reuse a different vendor model ID');
assert.equal(selectionForProvider(route,'codex',provider).model, 'codex-model');
assert.equal(selectionForProvider(route,'claude',{...provider,test_model:'verified-model'}).model, 'verified-model');
assert.equal(testModel(provider,route), 'codex-model');
assert.equal(testModel({...provider,test_model:'independent-model'},route), 'independent-model');
const good: ModelProviderTestVO = {ok:true, requested_model:'verified-model', capabilities:{
  authentication:'verified', chat:'verified', tool_calls:'verified', vision:'not_tested'}};
assert.ok(canUseTest(good,'verified-model'));
assert.ok(!canUseTest(good,'another-model'));
assert.ok(!canUseTest({ok:true,requested_model:'verified-model'},'verified-model'), 'Catalog or credentials alone cannot enable Use');
assert.ok(!canUseTest({...good,capabilities:{...good.capabilities!,tool_calls:'failed'}},'verified-model'));
for (const change of [{api_key:'changed'},{clear_api_key:true},{base_url:'https://different.example/v1'},
  {provider_type:'openai_compatible'},{api_key_source:'env'},{oauth_auth_file:'different.json'}]) {
  assert.notEqual(probeKey(provider,'m',false),probeKey({...provider,...change},'m',false));
}
assert.notEqual(probeKey(provider,'m',false),probeKey(provider,'other',false));
assert.notEqual(probeKey(provider,'m',false),probeKey(provider,'m',true));
console.log('Model provider selection and stale verification tests passed');
const cli = providerDraft({...preset,id:'claude_code',label:'Claude Code login',provider_type:'claude_code',auth:'cli'});
assert.equal(cli.api_key_source,'none');
assert.equal(cli.claude_config_dir,'instance/claude-code');
assert.equal(cli.oauth_auth_file,'');
assert.notEqual(probeKey(cli,'sonnet',false),probeKey({...cli,claude_config_dir:'different-native-login'},'sonnet',false));
