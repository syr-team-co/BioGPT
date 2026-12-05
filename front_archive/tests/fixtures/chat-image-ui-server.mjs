// Local-only fake file API for the real chat thumbnail. Never starts BioGPT's backend.
import path from 'node:path';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

const attempts = new Map();
const server = await createServer({
  configFile:false, root:process.cwd(),
  resolve:{alias:{src:path.resolve('src')}},
  define:{'process.env.NODE_ENV':JSON.stringify('development')},
  server:{host:'0.0.0.0', port:5520, strictPort:true},
  plugins:[{
    name:'mock-file-api',
    configureServer(vite) {
      vite.middlewares.use((request, response, next) => {
        const url = new URL(request.url, 'http://fixture');
        if (url.pathname.startsWith('/mock-assets/')) {
          if (url.pathname.endsWith('broken.svg')) {response.writeHead(404); response.end(); return;}
          response.writeHead(200, {'Content-Type':'image/svg+xml', 'Cache-Control':'no-store'});
          response.end('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="640" height="360" fill="#fff"/><path d="M60 300V60M60 300H590" stroke="#94a3b8" fill="none" stroke-width="2"/><path d="M80 270L180 180L280 220L390 100L550 75" fill="none" stroke="#7c3aed" stroke-width="5"/><text x="95" y="40" font-family="Arial" font-size="20">Synthetic image · loaded successfully</text></svg>');
          return;
        }
        if (url.pathname !== '/api/files/preview') return next();
        const filePath = url.searchParams.get('path') || '';
        const attempt = (attempts.get(filePath) || 0) + 1;
        attempts.set(filePath, attempt);
        if (filePath.endsWith('/flaky.png') && attempt === 1) {
          response.writeHead(503, {'Content-Type':'application/json'});
          response.end(JSON.stringify({code:503, data:null})); return;
        }
        if (filePath.endsWith('/refresh.png') && attempt > 1) {
          response.writeHead(409, {'Content-Type':'application/json'});
          response.end(JSON.stringify({code:409, msg:'Synthetic permission conflict: kept previous preview', data:null})); return;
        }
        const send = () => {
          response.writeHead(200, {'Content-Type':'application/json', 'Cache-Control':'no-store'});
          const name = filePath.endsWith('/broken.png') ? 'broken' : filePath.endsWith('/latest.png') ? 'latest' : 'figure';
          response.end(JSON.stringify({code:200, data:{type:'image', imgResult:`/mock-assets/${name}.svg`, downloadUrl:`/mock-assets/${name}.svg`}}));
        };
        if (filePath.endsWith('/slow.png')) setTimeout(send, 1500);
        else send();
      });
    },
  }, react()],
});
await server.listen();
server.printUrls();
