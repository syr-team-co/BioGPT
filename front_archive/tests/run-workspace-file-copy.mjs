import { build } from 'esbuild';
import { createRequire } from 'node:module';

const result = await build({ entryPoints: ['tests/workspaceFileCopy.test.tsx'], bundle: true,
  packages: 'external', platform: 'node', format: 'cjs', write: false });
const compiled = { exports: {} };
new Function('require', 'module', 'exports', result.outputFiles[0].text)(
  createRequire(import.meta.url), compiled, compiled.exports);
await compiled.exports.complete;
