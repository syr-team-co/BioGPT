// Isolated image-viewer regression: no model calls, project edits, or image resampling.
import { build } from 'esbuild';
import { createRequire } from 'node:module';

const requests = await build({ entryPoints:['tests/artifactPreviewRequest.test.ts'], bundle:true,
  platform:'node', format:'esm', write:false });
await import(`data:text/javascript;base64,${Buffer.from(requests.outputFiles[0].text).toString('base64')}`);

const result = await build({ stdin: { resolveDir: process.cwd(), loader: 'tsx', contents: String.raw`
  import React from 'react';
  import assert from 'node:assert/strict';
  import fs from 'node:fs';
  import { renderToStaticMarkup } from 'react-dom/server';
  import ArtifactImagePreview, { imagePreviewScale } from './src/pages/BioLab/components/ArtifactImagePreview';
  import { pdfDocumentPreviewUrl } from './src/pages/BioLab/ArtifactPreviewUtils';
  const pdfSource = '/file/files/project/figure.pdf?download=inline&signature=unchanged';
  const pdfPreview = pdfDocumentPreviewUrl(pdfSource);
  assert.equal(pdfPreview.split('#')[0], pdfSource, 'Viewer options do not alter original PDF/file-query parameters');
  const pdfOptions = new URLSearchParams(pdfPreview.split('#')[1]);
  assert.equal(pdfOptions.get('navpanes'), '0', 'No thumbnail sidebar by default');
  assert.equal(pdfOptions.get('pagemode'), 'none');
  assert.equal(pdfOptions.get('view'), 'FitH', 'Document uses the available width');
  assert.equal(pdfOptions.get('toolbar'), '1', 'Keep page navigation, zoom, print and download');
  const existingOptions = new URLSearchParams(pdfDocumentPreviewUrl(pdfSource + '#page=3&zoom=50&navpanes=1&pagemode=thumbs').split('#')[1]);
  assert.equal(existingOptions.get('page'), '3', 'Preserve selected page');
  assert.equal(existingOptions.get('zoom'), null, 'A stale 50% zoom must not override fit-to-width');
  assert.equal(existingOptions.get('navpanes'), '0');
  assert.equal(existingOptions.get('pagemode'), 'none');
  assert.equal(pdfDocumentPreviewUrl(''), '');
  const natural = {width:4500, height:7200};
  const viewport = {width:1500, height:850};
  const width = imagePreviewScale('width', natural, viewport, 1);
  assert.equal(width, (1500 - 32) / 4500);
  assert.ok(natural.height * width > viewport.height, 'Tall figures fill width and scroll instead of shrinking to 440px');
  const page = imagePreviewScale('page', natural, viewport, 1);
  assert.ok(natural.height * page <= viewport.height - 32, 'Fit page shows the whole figure');
  assert.ok(natural.width * page <= viewport.width - 32);
  assert.equal(imagePreviewScale('zoom', natural, viewport, 1), 1, '100% means intrinsic pixels, not fitted size');
  assert.equal(imagePreviewScale('zoom', natural, viewport, 100), 8);
  assert.equal(imagePreviewScale('zoom', natural, viewport, 0), 0.01);
  assert.equal(imagePreviewScale('width', {width:0, height:0}, viewport, 1), 1, 'Safe before image load');
  assert.ok(imagePreviewScale('width', natural, {width:375,height:650}, 1) < width, 'Responds to narrow screens');
  assert.ok(imagePreviewScale('width', natural, {width:1920,height:1080}, 1) > width, 'Expanded panel refits automatically');
  const html = renderToStaticMarkup(<ArtifactImagePreview src="/original-figure.png" alt="Composite figure" />);
  for (const label of ['Fit width', 'Fit page', '100% / Original size', 'Zoom in', 'Zoom out', 'Fullscreen image']) {
    assert.ok(html.includes(label), 'Viewer control: ' + label);
  }
  assert.match(html, /overflow:auto/);
  assert.match(html, /max-height:none/);
  assert.match(html, /src="\/original-figure.png"/, 'Uses original image, no thumbnail or canvas conversion');
  const drawer = fs.readFileSync('src/pages/BioLab/components/ArtifactPreviewDrawer.tsx', 'utf8');
  assert.doesNotMatch(drawer, /maxHeight: 440/);
  assert.match(drawer, /min\(1600px, 98vw\)/);
  assert.match(drawer, /expanded \? '100vw'/);
  assert.ok(drawer.indexOf('Stored Path:') > drawer.indexOf("key: 'notes'"), 'Paths live in Notes, not above the figure');
  assert.match(drawer, /Open \/ Download original/, 'Original-file access remains available');
  assert.match(drawer, /!hasImage && hasFrame/, 'Document and PDF previews remain supported');
  assert.match(drawer, /previewType === 'pdf'\s*\? pdfDocumentPreviewUrl/, 'Only PDF frame URLs receive native viewer settings');
  assert.match(drawer, /href=\{previewData.downloadUrl\}/, 'Open/download still points to the unmodified source');
  assert.match(drawer, /maskClosable=\{false\}/, 'Accidental clicks outside the preview do not close it');
  const viewer = fs.readFileSync('src/pages/BioLab/components/ArtifactImagePreview.tsx', 'utf8');
  assert.match(viewer, /onLoadCapture/);
  assert.match(viewer, /event.target as HTMLImageElement/, 'rc-image load events originate at img but currentTarget is the wrapper');
  assert.doesNotMatch(viewer, /event.currentTarget.naturalWidth/);
  assert.match(viewer, /mask: false/, 'Hover must not obscure scientific text under a dark mask');
  assert.match(viewer, /maskClosable: false/, 'Fullscreen preview remains open when its backdrop is clicked');
  console.log('Artifact preview: image fit/zoom/resize and PDF sidebar-hidden, page-width, original URL/navigation controls passed');
` }, bundle: true, packages: 'external', platform: 'node', format: 'cjs', write: false });
const module = { exports: {} };
new Function('require', 'module', 'exports', result.outputFiles[0].text)(
  createRequire(import.meta.url), module, module.exports);
