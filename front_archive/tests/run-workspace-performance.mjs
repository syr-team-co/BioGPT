// Run from front_archive/ with node tests/run-workspace-performance.mjs.
import { build } from 'esbuild';
import { createRequire } from 'node:module';

const folders = await build({
  entryPoints: ['tests/directoryCache.test.ts'], platform: 'node', format: 'esm', bundle: true, write: false,
});
await import('data:text/javascript;base64,' + Buffer.from(folders.outputFiles[0].text).toString('base64'));

const bundle = await build({
  entryPoints: ['tests/workspacePerformance.test.tsx'],
  platform: 'node', format: 'cjs', bundle: true, packages: 'external', write: false,
});
const test = { exports: {} };
new Function('require', 'module', 'exports', bundle.outputFiles[0].text)(
  createRequire(import.meta.url), test, test.exports,
);
