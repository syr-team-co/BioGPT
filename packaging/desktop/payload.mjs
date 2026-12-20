// Common, allowlisted release payload. The desktop archives never contain
// a checkout, production Docker layers, user data or a live .env.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { dirname, join, resolve, relative, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import fs from 'node:fs';


const here=resolve(dirname(fileURLToPath(import.meta.url)), '../windows');
const root = resolve(here, '../..'), front = join(root, 'front_archive');
const requireFront = createRequire(join(front, 'package.json'));
const JSZip = requireFront('jszip'), esbuild = requireFront('esbuild');

export const hash = buf => createHash('sha256').update(buf).digest('hex');
export async function desktopPayload(work, platform) {
  if (!['windows','macos'].includes(platform)) throw Error('Missing desktop platform');
  const windows = platform === 'windows';
  const zip = new JSZip(), files = new Map();
  const notices = fs.existsSync(join(root,'LICENSE')) ? root : join(here,'notices');
  const version = requireFront('./package.json').version;
  if (!/^\d+\.\d+\.\d+$/.test(version)) throw Error('Expected a numeric version');
  function read(file) {
    if (!fs.lstatSync(file).isFile() || fs.realpathSync(file).toLowerCase() !== resolve(file).toLowerCase())
      throw Error('Not a regular release file: '+file);
    return fs.readFileSync(file);
  }
  function add(name, buf) {
    if (!/^[a-zA-Z0-9_.@/-]+$/.test(name) || /^(?:files|instance)(?:\/|$)|(^|\/)(?:\.{1,2}|\.git|\.env|node_modules|__pycache__|\.tmp|\.biolab)(?:\/|$)/i.test(name) ||
        name.startsWith('/') || files.has(name.toLowerCase())) throw Error('Invalid payload entry: '+name);
    if (!Buffer.isBuffer(buf)) buf=Buffer.from(buf);
    if (/\.(?:py|md|txt|mjs|html|js|ps1|sh|ya?ml|json|example|cs|ini|toml)$/i.test(name) &&
        /(?:-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:sk-(?:proj-|ant-)?[\w-]{32,}|gh[pousr]_\w{30,}|github_pat_\w{40,}|AIza[\w-]{35})\b|(?:[A-Za-z]:[\\/]Users[\\/]|\/mnt\/[a-z]\/syrBioGPT\/))/i.test(buf.toString()))
      throw Error('Possible credential or local path in '+name+'; inspect before release');
    files.set(name.toLowerCase(), {name, sha256:hash(buf), bytes:buf.length});
    zip.file(name, buf, {createFolders:false,date:new Date('2000-01-01T00:00:00Z')});
  }
  const sourceFiles = [
    'app.py','app_config.py','init_db.py','memory_core.py','util.py','requirements.txt',
    'alembic.ini','pyproject.toml','.env.example','.dockerignore','Dockerfile',
    'docker-compose.yml','docker-compose.mapcore.yml',
    'scripts/deployment_bootstrap.py',
    ...(windows?['docker-compose.windows-folders.yml','scripts/start-file-watch.ps1','scripts/watch-project-files.ps1',
    'scripts/windows-folders.ps1','scripts/windows_folder_mount.py','scripts/BioGPTFolderPicker.cs']:[])
  ];
  const paths = execFileSync('git',['ls-files','-z','--cached','--others','--exclude-standard','--','backend','migrations'],{cwd:root,encoding:'utf8'}).split('\0').filter(Boolean);
  for(const name of [...sourceFiles,...paths.filter(n=>/^(?:backend|migrations)\/(?:[\w-]+\/)*[\w.-]+\.py$/.test(n) ||
      /^backend\/(?:prompts\/[\w-]+\.txt|skills\/worker\/[\w/-]+\.(?:md|json|yaml))$/.test(n) || n==='migrations/script.py.mako')].sort()) {
    if (!fs.existsSync(join(root,name)) && !sourceFiles.includes(name)) continue; // tracked deletions
    add(name,read(join(root,name)).toString().replace(/\r\n/g,'\n'));
  }
  if (windows && !files.has('backend/services/files/windows_folders.py')) throw Error('Missing Windows folder support');
  for(const name of ['LICENSE','THIRD_PARTY_NOTICES.md']) add(name,read(join(notices,name)));
  const upstream = read(join(root,'Dockerfile.backend')).toString().replace(/\r\n/g,'\n');
  const pins = ['CODEX_CLI_VERSION','CODEX_CLI_SHA512','CLAUDE_CODE_VERSION'].map(key=>{
    const line=upstream.split('\n').find(value=>value.startsWith('ARG '+key+'='));
    if (!line || !/^ARG [A-Z0-9_]+=[a-zA-Z0-9./+=]+$/.test(line)) throw Error('Missing pin '+key);
    return line;
  });
  const downloader=read(join(here,'../desktop/download.py')).toString().replace(/\r\n/g,'\n');
  const deps=read(join(root,'requirements.txt')).toString();
  if(!downloader.includes("'"+pins[2].split('=')[1]+"'") ||
     ![...deps.matchAll(/https:\/\/download\.pytorch\.org\/whl\/cpu\/(\S+)/g)].every(m=>downloader.includes(decodeURIComponent(m[1]))))
    throw Error('Windows dependency checksums must match Dockerfile.backend and requirements.txt');
  add('Dockerfile.backend',read(join(here,'Dockerfile.backend')).toString().replace(/\r\n/g,'\n').replace('# INSTALLER_CLI_ARGS',pins.join('\n')));
  add('scripts/desktop_download.py',downloader);
  add('scripts/desktop_constraints.txt',read(join(here,'constraints.txt')).toString().replace(/\r\n/g,'\n'));
  add('front_archive/Dockerfile.prod',read(join(here,'Dockerfile.frontend')));
  add('front_archive/package.json',read(join(front,'package.json')));
  if (windows) add('desktop-runtime.sh',read(join(here,'runtime.sh')).toString().replace(/\r\n/g,'\n'));

  for(const key of Object.keys(process.env)) if (/^(?:REACT_APP_|VITE_)/i.test(key)) delete process.env[key];
  process.env.NODE_ENV='production';
  const previous = process.cwd();
  process.chdir(front);
  const { build }=await import(pathToFileURL(join(front,'node_modules/vite/dist/node/index.js')));
  const ui = join(work,'ui');
  const used = new Set();
  function trackModule(p) {
    const file=resolve(front,p.split('?')[0]);
    if (!file.includes(sep+'node_modules'+sep)) return;
    let d=dirname(file);
    while (d.startsWith(front+sep) && !fs.existsSync(join(d,'package.json'))) d=dirname(d);
    if(d!==front && d.startsWith(front+sep)) used.add(d);
  }
  await build({
    root:front, logLevel:'error', envDir:work, publicDir:false,
    define:{'process.env.REACT_APP_API_BASE_URL':'""'},
    build:{outDir:ui,sourcemap:false},
    plugins:[{name:'notices',generateBundle(_opts,bundle){
      for(const chunk of Object.values(bundle)) if(chunk.type==='chunk')
        for(const id of Object.keys(chunk.modules)) trackModule(id.replace(/^\0/,''));
    }}]
  });
  for(const name of fs.readdirSync(ui,{recursive:true}).sort()) {
    if(fs.lstatSync(join(ui,name)).isDirectory()) continue;
    if(!/^(index\.html|assets\/[\w.-]+)$/.test(name.split(sep).join('/'))) throw Error('Unexpected Vite asset: '+name);
    add('front_archive/dist/'+name.split(sep).join('/'),read(join(ui,name)));
  }
  add('front_archive/dist/favicon.svg',read(join(front,'public/favicon.svg')));
  const proxy=await esbuild.build({
    absWorkingDir:front,entryPoints:['./server.mjs'],platform:'node',target:'node20',format:'esm',
    bundle:true,write:false,metafile:true,legalComments:'inline',
    banner:{js:'import {createRequire as __req} from "node:module"; const require=__req(import.meta.url);'}
  });
  for(const mod of Object.keys(proxy.metafile.inputs)) trackModule(mod);
  add('front_archive/server.mjs',proxy.outputFiles[0].contents);
  let credits='BioGPT — bundled frontend components\n';
  for(const dir of [...used].sort()) {
    const pkg=JSON.parse(read(join(dir,'package.json')));
    if(!pkg.name) continue;
    credits+='\n\n---- '+pkg.name+' '+pkg.version+' · '+JSON.stringify(pkg.license||'see upstream')+' ----\n';
    const license=fs.readdirSync(dir).find(f=>/^(?:licen[sc]e|copying)(?:[-.]?(?:mit|txt|md))?$/i.test(f));
    if(license && fs.statSync(join(dir,license)).isFile()) credits+=read(join(dir,license)).toString().trim();
  }
  add('FRONTEND_NOTICES.txt',credits);
  process.chdir(previous);
  return {zip,files,hash,read,add,version,notices};
}
