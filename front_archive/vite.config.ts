import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      src: path.resolve(__dirname, 'src'),
      '@': path.resolve(__dirname, 'src'),
    },
  },
  define: {
    'process.env.NODE_ENV': JSON.stringify(process.env.NODE_ENV || 'production'),
    'process.env.REACT_APP_API_PROXY_TARGET': JSON.stringify(process.env.REACT_APP_API_PROXY_TARGET || ''),
    'process.env.REACT_APP_OS_PROXY_TARGET': JSON.stringify(process.env.REACT_APP_OS_PROXY_TARGET || ''),
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: process.env.REACT_APP_API_PROXY_TARGET || 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/socket.io': {
        target: process.env.REACT_APP_API_PROXY_TARGET || 'http://127.0.0.1:5000',
        changeOrigin: true,
        ws: true,
      },
      '/file': {
        target: process.env.REACT_APP_API_PROXY_TARGET || 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
    },
  },
});
