import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Button } from 'antd';
import { ChatImagePreview } from '../../src/pages/BioLab/components/WorkerChatDrawer';

function Fixture() {
  const [latest, setLatest] = useState(false);
  const examples = [
    {id:'same-origin', title:'Same-origin API · Chinese project path', path:'outputs/共表达程序/新版图.png', base:''},
    {id:'no-base', title:'API base omitted', path:'outputs/default.png'},
    {id:'explicit-base', title:'Explicit API base · relative image URL', path:'outputs/prefixed.png', base:location.origin + '/'},
    {id:'retry', title:'Transient HTTP error · retry to recover', path:'outputs/flaky.png', base:''},
    {id:'broken-image', title:'Image download failure · visible error', path:'outputs/broken.png', base:''},
    {id:'remote', title:'Direct web image URL', path:location.origin + '/mock-assets/remote.svg', base:''},
    {id:'switch', title:'Switch source while request is pending', path:latest ? 'outputs/latest.png' : 'outputs/slow.png', base:''},
  ];
  return <main style={{padding:24, fontFamily:'Arial,sans-serif', background:'#f8fafc', minHeight:'100dvh'}}>
    <h2 style={{marginTop:0}}>Chat thumbnails · isolated regression</h2>
    <p>Real thumbnail component; synthetic images only. No project data, credentials or model calls.</p>
    <Button onClick={() => setLatest(true)}>Switch pending preview to latest</Button>
    <div style={{display:'grid', gridTemplateColumns:'repeat(auto-fit,minmax(320px,1fr))', gap:20, marginTop:16}}>
      {examples.map(example => <section key={example.id} data-testid={example.id}>
        <h3 style={{fontSize:14}}>{example.title}</h3>
        <ChatImagePreview rawPath={example.path} apiBaseUrl={example.base} currentFolder="/mock/project" />
      </section>)}
    </div>
  </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture />);
