const Proxy = require('http-proxy-middleware');
const apiProxyTarget = process.env.REACT_APP_API_PROXY_TARGET || 'http://127.0.0.1:5000';
const osProxyTarget = process.env.REACT_APP_OS_PROXY_TARGET || 'http://127.0.0.1:3000';

module.exports = function (app) {
  app.use(
    Proxy.createProxyMiddleware('/api', {
      target: apiProxyTarget,
      changeOrigin: true,
      pathRewrite: { '/api': '' },
    }),
    Proxy.createProxyMiddleware('/socket.io', {
      target: apiProxyTarget,
      changeOrigin: true,
      ws: true,
    }),
    Proxy.createProxyMiddleware('/file', {
      target: apiProxyTarget,
      changeOrigin: true,
    }),
    Proxy.createProxyMiddleware('/os', {
      target: osProxyTarget,
      changeOrigin: true,
      pathRewrite: { '': '' },
    })
  );
};
