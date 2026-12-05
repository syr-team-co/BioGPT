// Keep npm and native launchers on the same checked deployment path.
const { spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const root = path.resolve(__dirname, '..');
const args = process.argv.slice(2);
const windows = process.platform === 'win32';
if (args[0] === '--compose') {
  const command = args.slice(1);
  if (![['ps'], ['logs', '-f'], ['down']].some(allowed => JSON.stringify(allowed) === JSON.stringify(command))) {
    process.stderr.write('Unsupported management action. Volume deletion is never automatic.\n');
    process.exit(1);
  }
  const compose = ['compose'];
  if (fs.existsSync(path.join(root, 'instance/mapcore/deploy.env'))) {
    compose.push('--env-file', '.env', '--env-file', 'instance/mapcore/deploy.env', '-f', 'docker-compose.yml', '-f', 'docker-compose.mapcore.yml');
  }
  const result = spawnSync('docker', [...compose, ...command], {cwd:root, stdio:'inherit'});
  if (result.error) process.stderr.write('Docker action failed: ' + result.error.message + '\n');
  process.exit(typeof result.status === 'number' ? result.status : 1);
}
const mapping = {'--build':'-Build', '--detach':'-Detached', '-d':'-Detached', '--attach':'-Attach'};
for (const arg of args) {
  if (!Object.prototype.hasOwnProperty.call(mapping, arg)) {
    process.stderr.write('Unknown startup argument: ' + arg + '\n');
    process.exit(1);
  }
}
const result = windows
  ? spawnSync('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(root, 'start.ps1'), ...args.map(a => mapping[a])], {cwd:root, stdio:'inherit'})
  : spawnSync('bash', [path.join(root, 'start.sh'), ...args], {cwd:root, stdio:'inherit'});
if (result.error) process.stderr.write('Could not start deployment: ' + result.error.message + '\n');
process.exit(typeof result.status === 'number' ? result.status : 1);
