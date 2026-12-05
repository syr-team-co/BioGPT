import React, { Suspense, lazy } from 'react';
import { createBrowserRouter } from 'react-router-dom';
import { Spin } from 'antd';

const AuthRoute = lazy(() => import('../components/AuthRoute'));
const PageLayout = lazy(() => import('../pages'));
const Chat = lazy(() => import('../pages/Chat'));
const TaskStudio = lazy(() => import('../pages/TaskStudio'));
const File = lazy(() => import('../pages/File'));
const ProjectWorkspace = lazy(() => import('../pages/ProjectWorkspace'));
const Workflow = lazy(() => import('../pages/Workflow'));
const SpecialistStudio = lazy(() => import('../pages/SpecialistStudio'));
const RuntimeCenter = lazy(() => import('../pages/RuntimeCenter'));
const Settings = lazy(() => import('../pages/Settings'));
const Error = lazy(() => import('../pages/Error'));
const RedirectPageComponent = lazy(() => import('../components/RedirectPageComponent'));

const wrap = (node: React.ReactNode) => <Suspense fallback={<Spin size="large" />}>{node}</Suspense>;

const router = createBrowserRouter([
  {
    path: '/',
    element: wrap(
      <AuthRoute>
        <PageLayout />
      </AuthRoute>
    ),
    children: [
      { index: true, element: wrap(<ProjectWorkspace />) },
      { path: 'workerspace', element: wrap(<ProjectWorkspace />) },
      { path: 'studio', element: wrap(<TaskStudio />) },
      { path: 'specialists', element: wrap(<SpecialistStudio />) },
      { path: 'runtime', element: wrap(<RuntimeCenter />) },
      { path: 'automation', element: wrap(<Workflow />) },
      { path: 'artifacts', element: wrap(<File />) },
      { path: 'settings', element: wrap(<Settings />) },
      { path: 'error', element: wrap(<Error />) },
      // Compatibility paths are canonicalized by PageLayout while preserving query parameters.
      { path: 'projects', element: wrap(<ProjectWorkspace />) },
      { path: 'chat', element: wrap(<Chat />) },
      { path: 'biolab', element: wrap(<ProjectWorkspace />) },
      { path: 'worker-center', element: wrap(<SpecialistStudio />) },
      { path: 'workflow', element: wrap(<Workflow />) },
      { path: 'file', element: wrap(<File />) },
    ],
  },
  {
    path: '*',
    element: wrap(<RedirectPageComponent />),
  },
]);

export default router;
