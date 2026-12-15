import React, { useEffect, useMemo, useState } from 'react';
import './index.scss';
import { Menu, MenuProps, Spin } from 'antd';
import { FolderOpenOutlined, MailOutlined, PlayCircleOutlined, ProjectOutlined, RobotOutlined, SettingOutlined } from '@ant-design/icons';
import { Outlet, useLocation, useNavigate } from 'react-router';

import ProjectWorkspace from './ProjectWorkspace';
import SystemUpdateBanner from '../components/SystemUpdateBanner';
import ContextHelp from '../components/ContextHelp';
import { OpenTour } from '../components/QuickTours/PageTour';
import { suggestedLesson, type LessonId } from '../components/QuickTours/lessons';
import { RESEARCH_WORKSPACE, TASK_STUDIO, SPECIALIST_HUB, canonicalPath, legacyPageRedirect, pageDocumentTitle } from '../routers/pageNavigation';

type MenuItem = Required<MenuProps>['items'][number] & { 'data-bio-help': string };

const QuickTours = React.lazy(() => import('../components/QuickTours'));

function TourButton({ initial, current, open }: { initial: LessonId; current: string; open: () => void }) {
  const [hover, setHover] = useState(false);
  const [show, setShow] = useState(false);
  useEffect(() => {
    if (!hover) return;
    const timer = window.setTimeout(() => setShow(true), 550);
    const dismiss = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setHover(false); setShow(false); }
    };
    window.addEventListener('keydown', dismiss);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('keydown', dismiss);
    };
  }, [hover]);
  const hide = () => { setHover(false); setShow(false); };
  const watch = () => { hide(); open(); };
  return (
    <div className="tour-access"
      onPointerEnter={e => { if (e.pointerType === 'mouse') setHover(true); }}
      onPointerLeave={hide}>
      <button type="button" className="tour-trigger" aria-haspopup="dialog" onClick={watch}>
        <PlayCircleOutlined /> Quick tours
      </button>
      {show && <React.Suspense fallback={null}>
        <QuickTours initial={initial} current={current} preview={watch} onClose={hide} />
      </React.Suspense>}
    </div>
  );
}

const items: MenuItem[] = [
  {
    label: RESEARCH_WORKSPACE.label,
    'data-bio-help': 'nav.workspace',
    key: RESEARCH_WORKSPACE.path,
    icon: <ProjectOutlined />,
  },
  {
    label: 'Files',
    'data-bio-help': 'nav.files',
    key: '/artifacts',
    icon: <FolderOpenOutlined />,
  },
  {
    label: TASK_STUDIO.label,
    'data-bio-help': 'nav.studio',
    key: TASK_STUDIO.path,
    icon: <MailOutlined />,
  },
  {
    label: SPECIALIST_HUB.label,
    'data-bio-help': 'nav.specialists',
    key: SPECIALIST_HUB.path,
    icon: <RobotOutlined />,
  },
];

const PageLayout: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const current = useMemo(() => canonicalPath(location.pathname), [location.pathname]);
  const [onCanvas, setOnCanvas] = useState(false);
  const [tour, setTour] = useState<LessonId | null>(null);
  const suggestion = suggestedLesson(current, onCanvas);
  // Keep an opened Research Workspace mounted while the user visits another
  // top-level tab.  Its realtime subscriptions and execution rehydration must
  // not be torn down merely because the page is temporarily hidden.
  const [projectWorkspaceMounted, setProjectWorkspaceMounted] = useState(
    () => current === RESEARCH_WORKSPACE.path,
  );

  useEffect(() => {
    if (current === RESEARCH_WORKSPACE.path) setProjectWorkspaceMounted(true);
  }, [current]);

  useEffect(() => {
    const target = legacyPageRedirect(location.pathname, location.search, location.hash);
    if (target) {
      navigate(target, { replace: true });
    }
  }, [location.pathname, location.search, location.hash, navigate]);

  useEffect(() => { document.title = pageDocumentTitle(current); }, [current]);

  const onClick: MenuProps['onClick'] = (e) => {
    navigate(e.key);
  };

  return (
    <div className="page-layout">
      <div className="header">
        <div className="product-brand">
          <div className="product-brand-title">BioGPT</div>
          <div className="product-brand-subtitle">PROJECTS WITH SPECIALISTS</div>
        </div>
        <Menu
          onClick={onClick}
          selectedKeys={[current]}
          mode="horizontal"
          items={items}
          style={{ minWidth: 0, flex: 1, background: 'transparent', borderBottom: 'none' }}
        />
        <TourButton key={current} current={current} initial={suggestion} open={() => setTour(suggestion)} />
        <ContextHelp page={current} onCanvas={onCanvas} lesson={suggestion} showTour={setTour} touring={Boolean(tour)} />
        <button
          type="button"
          className={`header-settings${current === '/settings' ? ' active' : ''}`}
          aria-label="Settings"
          data-bio-help="nav.settings"
          onClick={() => navigate('/settings')}
        >
          <SettingOutlined />
        </button>
      </div>

      <SystemUpdateBanner />

      <div className="content" style={{ position: 'relative', overflow: 'hidden' }}>
        <div style={{ height: '100%', width: '100%' }}>
          {projectWorkspaceMounted ? (
            <div
              style={{
                display: current === RESEARCH_WORKSPACE.path ? 'block' : 'none',
                height: '100%',
                width: '100%',
              }}
              aria-hidden={current !== RESEARCH_WORKSPACE.path}
            >
              <ProjectWorkspace visible={current === RESEARCH_WORKSPACE.path} advancedMode={onCanvas}
                setAdvancedMode={setOnCanvas} showTour={setTour} />
            </div>
          ) : null}
          <React.Suspense fallback={<div className="project-workspace-loading" role="status"><Spin size="large" /></div>}>
            <OpenTour.Provider value={setTour}><Outlet /></OpenTour.Provider>
          </React.Suspense>
        </div>
      </div>
      {tour && <React.Suspense fallback={<Spin fullscreen tip="Loading tour…" />}>
        <QuickTours initial={tour} current={current} onClose={() => setTour(null)} />
      </React.Suspense>}
    </div>
  );
};

export default PageLayout;
