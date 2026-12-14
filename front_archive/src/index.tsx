import React from 'react';
import ReactDOM from 'react-dom/client';
import './index.scss';
import App from './App';
import "./utils/rem"

// Suppress the benign ResizeObserver loop warning thrown by React Flow
// (and other resize-tracking libraries) in development mode.
const _resizeObserverErrHandler = (e: ErrorEvent) => {
  if (e.message === 'ResizeObserver loop completed with undelivered notifications.') {
    e.stopImmediatePropagation();
  }
};
window.addEventListener('error', _resizeObserverErrHandler);


const root = ReactDOM.createRoot(
  document.getElementById('root') as HTMLElement
);
root.render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
