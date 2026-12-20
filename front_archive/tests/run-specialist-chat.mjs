// Isolated UI/receipt regressions: no model calls or project mutations.
import { build } from 'esbuild';
import { createRequire } from 'node:module';

for (const name of ['workerChatClearResponse', 'workerTeamResponse', 'chatImagePreview']) {
  const result = await build({ entryPoints: [`tests/${name}.test.ts`], bundle: true,
    platform: 'node', format: 'esm', write: false });
  await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`);
}

const result = await build({
  stdin: { resolveDir: process.cwd(), loader: 'tsx', contents: String.raw`
    import React from 'react';
    import assert from 'node:assert/strict';
    import fs from 'node:fs';
    import { renderToStaticMarkup } from 'react-dom/server';
    import WorkerChatDrawer from './src/pages/BioLab/components/WorkerChatDrawer';
    const props = {visible:true, workerType:'R', workerDisplayName:'Robin', workerId:null,
      attachments:[], onSend:()=>{}, onClose:()=>{}, onRefresh:()=>{}, onStop:()=>{},
      session:{messages:[{id:'1', role:'worker', timestamp:0, content:'Readable conversation',
        analysisSummary:'Analysis evidence'}], loading:false, sending:false}};
    const html = renderToStaticMarkup(<WorkerChatDrawer {...props} />);
    assert.match(html, /data-drawer-width="min\(1120px, 96vw\)"/);
    assert.match(html, /specialist-chat-drawer/);
    assert.match(html, /Specialist Chat \| Robin/);
    assert.match(html, /class="specialist-chat-message"[^>]*font-size:16px;line-height:1.75/);
    assert.match(html, /<textarea[^>]*font-size:16px/);
    assert.match(html, /font-size:13px/, 'Readable message metadata and input hints');
    assert.match(html, /data-testid="specialist-chat-history"[^>]*overflow-y:auto/);
    assert.match(html, /data-testid="specialist-chat-footer"[^>]*flex-shrink:0/);
    assert.match(html, /aria-label="Send message"/);
    const sending = renderToStaticMarkup(<WorkerChatDrawer {...props}
      session={{...props.session, sending:true}} />);
    assert.match(sending, /aria-label="Stop reply"/);
    assert.match(sending, /Replying… You can keep typing/);
    assert.match(sending, /Readable conversation/, 'Sending retains the transcript');
    const empty = renderToStaticMarkup(<WorkerChatDrawer {...props}
      session={{...props.session, messages:[]}} />);
    assert.match(empty, /No chat history yet/);
    assert.match(empty, /aria-label="Message Specialist"/);
    const css = fs.readFileSync('src/pages/BioLab/components/WorkerChatDrawer.scss', 'utf8');
    assert.match(css, /@media \(max-width: 640px\)/);
    assert.match(css, /width: 100% !important/);
    const preview = fs.readFileSync('src/pages/BioLab/components/WorkerChatDrawer.tsx', 'utf8');
    assert.doesNotMatch(preview, /if \(!apiBaseUrl\) return/, 'Same-origin deployments must load local image thumbnails');
    assert.match(preview, /controller.abort\(\)/, 'Closing or switching preview cancels the old request');
    assert.match(preview, /onError=\{\(\) => \{[\s\S]*?setPreviewUrl\(openUrl\)[\s\S]*?else setError/, 'Try the original once, then show a visible error if it also fails');
    assert.match(preview, /observer\?\.disconnect\(\)/, 'Dispose the lazy thumbnail observer');
    assert.match(preview, /Retry image preview/, 'A failed preview has a retry entry');
    console.log('Specialist Chat: expanded drawer, readable text, fixed composer, mobile sizing and reply controls passed');
  ` },
  plugins: [{ name: 'inline-drawer-for-ssr', setup(builder) {
    builder.onResolve({ filter: /^react-syntax-highlighter\/dist\/esm\/styles\/hljs$/ }, () => ({
      path: 'react-syntax-highlighter/dist/cjs/styles/hljs', external: true,
    }));
    // Ant Design portals do not render during SSR. Stub only the portal shell,
    // preserving all real chat content, controls and event bindings underneath.
    builder.onResolve({ filter: /^antd$/ }, args =>
      args.importer.replaceAll('\\', '/').endsWith('/WorkerChatDrawer.tsx')
        ? { path: 'chat-drawer-shell', namespace: 'test' } : undefined);
    builder.onLoad({ filter: /.*/, namespace: 'test' }, () => ({
      loader: 'tsx', resolveDir: process.cwd(), contents: `
        import React from 'react';
        export { Button, Collapse, Modal, Spin, Tag, Tooltip, Upload, message } from 'antd';
        export function Drawer({rootClassName, width, title, extra, children}) {
          return <section className={rootClassName} data-drawer-width={width}>
            <header>{title}{extra}</header>{children}</section>;
        }
      `,
    }));
  } }],
  bundle: true, packages: 'external', platform: 'node', format: 'cjs', write: false,
  loader: { '.scss': 'empty', '.css': 'empty' },
});
const module = { exports: {} };
new Function('require', 'module', 'exports', result.outputFiles[0].text)(
  createRequire(import.meta.url), module, module.exports);
