import assert from 'node:assert/strict';
import { proxySettingsPatch } from '../src/pages/Settings/SettingsPatchUtils';

const saved = {enabled:false, apply_to_workers:true, bypass_hosts:['localhost'],
  has_proxy_url:true, proxy_url_masked:'http://proxy.test:7890'};
assert.equal(proxySettingsPatch(saved, {...saved}), undefined,
  'Saving another panel must not overwrite a newer server-side proxy toggle');
assert.deepEqual(proxySettingsPatch(saved, {enabled:true}), {enabled:true});
assert.deepEqual(proxySettingsPatch(saved, {apply_to_workers:false}), {apply_to_workers:false});
assert.deepEqual(proxySettingsPatch(saved, {proxy_url:' http://new.test:7890 '}), {proxy_url:'http://new.test:7890'});
assert.equal(proxySettingsPatch(saved, {proxy_url:'  '}), undefined, 'Blank URL retains saved credentials');
assert.deepEqual(proxySettingsPatch(saved, {bypass_hosts:['localhost','custom.internal']}),
  {bypass_hosts:['localhost','custom.internal']});
console.log('Settings proxy: only intentional field changes are submitted');
