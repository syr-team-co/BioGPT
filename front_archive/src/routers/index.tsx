import { lazy } from 'react';
import { createBrowserRouter, Navigate } from 'react-router-dom';
import PageLayout from '../pages';
import { LEGACY_PATHS, RESEARCH_WORKSPACE, SPECIALIST_HUB, TASK_STUDIO } from './pageNavigation';

const TaskStudio = lazy(() => import('../pages/TaskStudio'));
const File = lazy(() => import('../pages/File'));
const Workflow = lazy(() => import('../pages/Workflow'));
const SpecialistStudio = lazy(() => import('../pages/SpecialistStudio'));
const RuntimeCenter = lazy(() => import('../pages/RuntimeCenter'));
const Settings = lazy(() => import('../pages/Settings'));
const ErrorPage = lazy(() => import('../pages/Error'));

export default createBrowserRouter([
  {
    path: '/',
    element: <PageLayout />,
    children: [
      // The workspace lives alongside the outlet so its subscriptions survive tab switches.
      { path: RESEARCH_WORKSPACE.path, element: <></> },
      ...Object.keys(LEGACY_PATHS).map(path => ({ path, element: <></> })),
      { path: TASK_STUDIO.path, element: <TaskStudio /> },
      { path: SPECIALIST_HUB.path, element: <SpecialistStudio /> },
      { path: '/runtime', element: <RuntimeCenter /> },
      { path: '/automation', element: <Workflow /> },
      { path: '/artifacts', element: <File /> },
      { path: '/settings', element: <Settings /> },
      { path: '/error', element: <ErrorPage /> },
    ],
  },
  { path: '*', element: <Navigate to="/" replace /> },
]);
