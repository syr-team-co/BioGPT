// Windows release builder. Only uses the source checkout, frontend dependencies
// and Windows' .NET Framework compiler. Never exports developer Docker layers.
import { execFileSync } from 'node:child_process';
import { dirname,join,resolve,relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import fs from 'node:fs';
import { desktopPayload } from '../desktop/payload.mjs';
const here=dirname(fileURLToPath(import.meta.url)), root=resolve(here,'../..');
const tmp = join(root, '.tmp'), out = join(root, 'release/windows');
for (const d of [tmp, out]) fs.mkdirSync(d, {recursive:true});
const work = fs.mkdtempSync(join(tmp, 'desktop-'));
const framework = join(process.env.SystemRoot, 'Microsoft.NET/Framework64/v4.0.30319');
const csc = join(framework,'csc.exe');
const {zip,files,hash,read,add,version,notices} = await desktopPayload(work,'windows');
process.chdir(here);
const compile=(file,args)=>execFileSync(csc,[
  '/nologo','/utf8output','/noconfig','/warnaserror+','/codepage:65001','/platform:x64','/optimize+',
  '/r:System.dll','/r:System.Core.dll','/r:System.Drawing.dll','/r:System.Windows.Forms.dll',
  '/r:System.Web.Extensions.dll','/r:System.IO.Compression.dll','/r:Microsoft.CSharp.dll',
  '/out:'+file,...args],{stdio:'inherit',windowsHide:true});
const icon=join(work,'BioGPT.ico'), iconBuilder=join(work,'IconBuilder.exe');
compile(iconBuilder,['IconBuilder.cs']);
execFileSync(iconBuilder,[icon],{windowsHide:true});
const launcher=join(work,'BioGPT.exe'), setup=join(work,'BioGPT-Setup.exe');
const common=['/target:winexe','/win32manifest:app.manifest','/win32icon:'+icon,
  'Program.cs','Desktop.cs','Engine.cs','Window.cs'];
compile(launcher,common);
add('BioGPT.exe',read(launcher));
const payload=await zip.generateAsync({type:'nodebuffer',compression:'DEFLATE',compressionOptions:{level:7}});
fs.writeFileSync(join(work,'app.zip'),payload);
fs.writeFileSync(join(work,'Hash.cs'),'internal static class Packed { internal const string Hash="'+hash(payload)+'"; }');
compile(setup,[...common,'/define:SETUP','/resource:'+join(work,'app.zip')+',BioGPT.zip',
  '/resource:'+join(notices,'LICENSE')+',BioGPT.License',join(work,'Hash.cs'),'Package.cs']);
// Exercise the actual WinForms layout and the installer safety checks headlessly.
const checks=join(work,'Checks.exe');
compile(checks,[...common.filter(s=>s!=='/target:winexe'),'/main:BioGPT.Checks','/define:SETUP',
  'Checks.cs',join(work,'Hash.cs'),'Package.cs']);
execFileSync(checks,[work],{windowsHide:true,stdio:'inherit'});
execFileSync(setup,['--verify'],{windowsHide:true,stdio:'pipe'});
console.log('Preview directory:',work);
const dest=process.argv.includes('--stage')?setup:join(out,'BioGPT-Setup.exe');
if(setup!==dest) fs.copyFileSync(setup,dest);
const sha256=hash(read(dest));
fs.writeFileSync(dest+'.sha256',sha256+'  BioGPT-Setup.exe\n');
fs.writeFileSync(dest+'.manifest.json',JSON.stringify({version,sha256,payload:hash(payload),files:[...files.values()]},null,2)+'\n');
console.log(relative(root,dest),fs.statSync(dest).size,'bytes;',files.size,'files; SHA256:',sha256);
