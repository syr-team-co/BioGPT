import { build } from 'esbuild';
import { createRequire } from 'node:module';

const result = await build({ entryPoints: ['tests/workspaceFileCopy.test.tsx'], bundle: true,
  packages: 'external', platform: 'node', format: 'cjs', write: false });
const compiled = { exports: {} };
new Function('require', 'module', 'exports', result.outputFiles[0].text)(
  createRequire(import.meta.url), compiled, compiled.exports);
await compiled.exports.complete;

const tree = await build({ entryPoints: ['tests/projectFileTree.test.ts'], bundle: true,
  platform: 'node', format: 'esm', write: false });
await import('data:text/javascript;base64,' + Buffer.from(tree.outputFiles[0].text).toString('base64'));
