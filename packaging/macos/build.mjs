// Cross-build without Xcode or a developer's Docker images. Release signing
// and notarization (if available) happen later, on an Apple build machine.
import {execFileSync} from 'node:child_process'
import {readFileSync,writeFileSync,mkdirSync,mkdtempSync,realpathSync} from 'node:fs'
import {dirname,join,resolve} from 'node:path'
import {fileURLToPath} from 'node:url'
import JSZip from 'jszip'
import {Resvg} from '@resvg/resvg-js'
import {desktopPayload,hash} from '../desktop/payload.mjs'

const dir=dirname(fileURLToPath(import.meta.url)), root=resolve(dir,'../..')
const out=join(root,'release/macos')
mkdirSync(out,{recursive:true})
mkdirSync(join(root,'.tmp'),{recursive:true})
const tmp=mkdtempSync(join(root,'.tmp/mac-package-'))
const {zip,files,read,version}=await desktopPayload(tmp,'macos')
const app=await zip.generateAsync({type:'nodebuffer',compression:'DEFLATE',compressionOptions:{level:7}})
const digest=hash(app)
writeFileSync(join(tmp,'BioGPT.zip'),app)
console.log('Desktop payload:',tmp,files.size,digest)
if(process.argv.includes('--payload-only'))process.exit(0)

const build=(arch)=>{
  const external=process.env.BIOGPT_MAC_SLICES
  const target=join(external?realpathSync(external):tmp,'BioGPT-'+arch)
  if(!external)execFileSync('go',['build','-buildvcs=false','-trimpath','-ldflags',
    '-s -w -buildid= -X main.payloadSHA='+digest,'-o',target,'.'],
    {cwd:dir,env:{...process.env,CGO_ENABLED:'0',GOOS:'darwin',GOARCH:arch},stdio:'inherit'})
  const slice=read(target)
  if(slice.readUInt32LE(0)!==0xfeedfacf||slice.readUInt32LE(12)!==2||
    slice.readUInt32LE(4)!==(arch==='arm64'?0x100000c:0x1000007)||!slice.includes(Buffer.from(digest)))
    throw Error('Mach-O architecture or archive fingerprint mismatch: '+arch)
  return slice
}

function universal(slices){
  const align=16384
  const offsets=[align,align+Math.ceil(slices[0].length/align)*align]
  const result=Buffer.alloc(offsets[1]+slices[1].length)
  result.writeUInt32BE(0xcafebabe,0)
  result.writeUInt32BE(2,4)
  slices.forEach((b,i)=>{
    const p=8+i*20
    const values=[b.readUInt32LE(4),b.readUInt32LE(8),offsets[i],b.length,14]
    values.forEach((v,j)=>result.writeUInt32BE(v,p+4*j))
    b.copy(result,offsets[i])
  })
  return result
}

function icon(){
  const svg=read(join(root,'front_archive/public/favicon.svg'))
  const blocks=[['icp4',16],['icp5',32],['icp6',64],['ic07',128],['ic08',256],['ic09',512],['ic10',1024]].map(([key,size])=>{
    const image=new Resvg(svg,{fitTo:{mode:'width',value:size}}).render().asPng()
    const header=Buffer.alloc(8)
    header.write(key);header.writeUInt32BE(8+image.length,4)
    return Buffer.concat([header,image])
  })
  const output=Buffer.concat([Buffer.from('icns    '),...blocks])
  output.writeUInt32BE(output.length,4)
  return output
}

const plist=`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>CFBundleDevelopmentRegion</key><string>en</string>
 <key>CFBundleDisplayName</key><string>BioGPT</string>
 <key>CFBundleExecutable</key><string>BioGPT</string>
 <key>CFBundleIconFile</key><string>BioGPT.icns</string>
 <key>CFBundleIdentifier</key><string>com.syrteam.biogpt.desktop</string>
 <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
 <key>CFBundleName</key><string>BioGPT</string>
 <key>CFBundlePackageType</key><string>APPL</string>
 <key>CFBundleShortVersionString</key><string>${version}</string>
 <key>CFBundleVersion</key><string>${version}</string>
 <key>LSMinimumSystemVersion</key><string>13.0</string>
 <key>LSUIElement</key><true/>
 <key>NSHighResolutionCapable</key><true/>
 <key>NSDesktopFolderUsageDescription</key><string>Add a BioGPT desktop shortcut. Your existing files are not replaced.</string>
</dict></plist>
`
const universalApp=universal([build('amd64'),build('arm64')])
const bundle=new JSZip()
const indexes=[]
for(const [name,content,mode] of [
  ['Info.plist',Buffer.from(plist),0o644],
  ['MacOS/BioGPT',universalApp,0o755],
  ['Resources/BioGPT.icns',icon(),0o644],
  ['Resources/BioGPT.zip',app,0o644],
  ['Resources/License.txt',await zip.file('LICENSE').async('nodebuffer'),0o644],
  ['Resources/THIRD_PARTY_NOTICES.md',await zip.file('THIRD_PARTY_NOTICES.md').async('nodebuffer'),0o644]
]){
  const file='BioGPT.app/Contents/'+name
  indexes.push({file,mode:mode.toString(8),bytes:content.length,sha256:hash(content)})
  bundle.file(file,content,{unixPermissions:0o100000|mode,createFolders:true,date:new Date('2000-01-01T00:00:00Z')})
}
const data=await bundle.generateAsync({type:'nodebuffer',platform:'UNIX',compression:'DEFLATE',compressionOptions:{level:8}})
const result=join(process.argv.includes('--stage')?tmp:out,'BioGPT-macOS.zip')
writeFileSync(result,data)
writeFileSync(result+'.sha256',hash(data)+'  BioGPT-macOS.zip\n')
writeFileSync(result+'.manifest.json',JSON.stringify({version,sha256:hash(data),payload:digest,files:indexes,application:[...files.values()]},null,2)+'\n')
console.log(result,data.length,'bytes; SHA-256:',hash(data))
