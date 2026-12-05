import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import httpProxy from 'http-proxy';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const distDir = path.join(__dirname, 'dist');
const port = Number(process.env.PORT || 80);
const backendTarget = process.env.BACKEND_TARGET || 'http://backend:5000';

const proxy = httpProxy.createProxyServer({ target: backendTarget, ws: true, changeOrigin: true });

const contentTypes = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
};

function serveFile(req, res) {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  let pathname = decodeURIComponent(url.pathname);
  if (pathname === '/') pathname = '/index.html';
  let filePath = path.normalize(path.join(distDir, pathname));
  if (!filePath.startsWith(distDir)) {
    res.writeHead(403);
    res.end('Forbidden');
    return;
  }
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
    filePath = path.join(distDir, 'index.html');
  }
  const ext = path.extname(filePath);
  res.writeHead(200, {
    'Content-Type': contentTypes[ext] || 'application/octet-stream',
    // Always reload the current entry document after deploying new hashed assets.
    ...(ext === '.html' ? { 'Cache-Control': 'no-store' } : {}),
  });
  fs.createReadStream(filePath).pipe(res);
}

const server = http.createServer((req, res) => {
  const rawUrl = req.url || '/';
  if (rawUrl.startsWith('/api/api/')) {
    // Compatibility for older bundled UI code that already uses baseURL=/api
    // while also passing paths like /api/chat/list.
    req.url = rawUrl.replace(/^\/api\/api/, '/api');
    proxy.web(req, res, { target: backendTarget });
    return;
  }
  if (rawUrl.startsWith('/api/')) {
    // Backend routes are mounted under /api (for example /api/files).
    // Keep the prefix when proxying; stripping it makes folder/project APIs 404.
    proxy.web(req, res, { target: backendTarget });
    return;
  }
  if (rawUrl.startsWith('/socket.io/') || rawUrl.startsWith('/file/')) {
    proxy.web(req, res, { target: backendTarget });
    return;
  }
  serveFile(req, res);
});

server.on('upgrade', (req, socket, head) => {
  if ((req.url || '').startsWith('/socket.io/')) {
    proxy.ws(req, socket, head, { target: backendTarget });
  } else {
    socket.destroy();
  }
});

proxy.on('error', (err, req, res) => {
  console.error('[frontend proxy]', err.message);
  if (res && typeof res.writeHead === 'function') {
    if (!res.headersSent) {
      res.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8' });
    }
    res.end('Bad gateway');
    return;
  }
  // For websocket upgrade errors, http-proxy passes the raw socket here, not
  // an HTTP ServerResponse. Do not call writeHead on it; just close cleanly.
  if (res && typeof res.destroy === 'function') {
    res.destroy();
  }
});

server.listen(port, '0.0.0.0', () => {
  console.log(`syrBioGPT frontend listening on :${port}, backend=${backendTarget}`);
});
