const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../scripts/docker-compose-up.js'), 'utf8');
function launch(platform, args, privateEnv = true, status = 0) {
  const calls = [], stop = {};
  let code;
  try {
    vm.runInNewContext(source, {
      __dirname: '/fixture/scripts',
      process: {platform, argv:['node','script',...args], stderr:{write(){}}, exit(n){code=n; throw stop;}},
      require(name) {
        if (name === 'path') return path.posix;
        if (name === 'fs') return {existsSync: () => privateEnv};
        if (name === 'child_process') return {spawnSync(...values){calls.push(values); return {status};}};
        throw new Error('Unexpected dependency');
      },
    });
  } catch (error) { if(error !== stop) throw error; }
  return {calls,code};
}
let run = launch('linux', ['--build']);
assert.equal(run.calls[0][0], 'bash');
assert.deepEqual(Array.from(run.calls[0][1]), ['/fixture/start.sh','--build']);
run = launch('win32', ['--build','--detach']);
assert.equal(run.calls[0][0], 'powershell.exe');
assert.deepEqual(Array.from(run.calls[0][1]).slice(-2), ['-Build','-Detached']);
run = launch('linux', ['--compose','down']);
assert.ok(run.calls[0][1].includes('docker-compose.mapcore.yml'));
assert.ok(!run.calls[0][1].includes('-v'));
assert.equal(run.calls[0][1].at(-1), 'down');
run = launch('linux', ['--compose','down','--volumes']);
assert.equal(run.code,1);
assert.equal(run.calls.length,0);
run = launch('linux', ['--bad-flag']);
assert.equal(run.code,1);
assert.equal(run.calls.length,0);
assert.equal(launch('linux', [], true, 7).code,7);
console.log('Deployment npm wrapper checks passed.');
