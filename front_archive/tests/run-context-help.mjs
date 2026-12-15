import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { build } from 'esbuild';

const result = await build({stdin:{contents:
  "export * from './src/components/ContextHelp/catalog'; export * from './src/components/ContextHelp/targets';",
  resolveDir:process.cwd()},platform:'node',bundle:true,write:false,format:'esm'});
const { tips, areas, areaOf, pageArea, findHelp, helpPosition, tipsEnabled, savePreference } =
  await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));

const authored = new Set();
const walk = (dir) => {
  for (const entry of readdirSync(dir,{withFileTypes:true})) {
    const file = dir + '/' + entry.name;
    if (entry.isDirectory()) {walk(file);continue;}
    if (!entry.name.endsWith('.tsx') && !file.endsWith('/ContextHelp/targets.ts')) continue;
    const content = readFileSync(file,'utf8');
    for (const line of content.split('\n')) {
      if (!/data-bio-help|help: ['"]hub\.|react-flow__|files\.directory/.test(line)) continue;
      for (const match of line.matchAll(/['"]([a-z]+\.[a-zA-Z]+)['"]/g)) {
        if (areas[areaOf(match[1])]) authored.add(match[1]);
      }
    }
  }
};
walk('src');
for (const id of authored) assert.ok(tips[id], 'Missing help: '+id);
for (const [id,[label,description]] of Object.entries(tips)) {
  assert.ok(authored.has(id), 'Unattached help: '+id);
  assert.ok(areas[areaOf(id)] && label.trim() && description.trim());
}

assert.equal(pageArea('/workerspace', true),'canvas');
assert.equal(pageArea('/workerspace', false),'workspace');
assert.equal(pageArea('/artifacts', true),'files');
assert.equal(pageArea('/specialists', false),'hub');
assert.equal(pageArea('/settings', false),'settings');
assert.equal(pageArea('/studio', false),'studio');
assert.ok(findHelp('canvas','').every(x=>x.area==='canvas'));
assert.ok(findHelp('files','RESUME').some(x=>x.key==='canvas.resume'));
assert.ok(findHelp('workspace','reset settings').some(x=>x.key==='settings.reset'));
assert.ok(findHelp('canvas','cancel run').some(x=>x.key==='canvas.cancel'));
assert.equal(findHelp('workspace','not-a-real-search-phrase').length,0);
assert.equal(tipsEnabled(),true,'Storage is optional');
savePreference(false);
globalThis.localStorage = { getItem(){ throw new Error('Denied'); },setItem(){throw new Error('Denied');} };
savePreference(false);
assert.equal(tipsEnabled(),true);
for (const x of [0,160,300]) for (const y of [1,150,310]) {
  const {left, top} = helpPosition({top:y,bottom:y+28,left:x,right:x+20},300,120,320,340);
  assert(left>=10 && left+300<=310 && top>=10 && top+120<=330,'Tips stay on screen');
}
console.log('Verified',authored.size,'help topics, section routing, search, storage and positioning.');
