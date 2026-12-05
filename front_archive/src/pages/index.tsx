import React, { useEffect, useMemo, useState } from 'react';
import './index.scss';
import { Menu, MenuProps } from 'antd';
import { FolderOpenOutlined, MailOutlined, ProjectOutlined, RobotOutlined, SettingOutlined } from '@ant-design/icons';
import { useLocation, useNavigate } from 'react-router';

import TaskStudio from './TaskStudio';
import File from './File';
import ProjectWorkspace from './ProjectWorkspace';
import RuntimeCenter from './RuntimeCenter';
import Settings from './Settings';
import SpecialistStudio from './SpecialistStudio';
import Workflow from './Workflow';
import Error from './Error';
import SystemUpdateBanner from '../components/SystemUpdateBanner';
import { RESEARCH_WORKSPACE, TASK_STUDIO, SPECIALIST_HUB, canonicalPath, legacyPageRedirect, pageDocumentTitle } from '../routers/pageNavigation';

type MenuItem = Required<MenuProps>['items'][number];

const items: MenuItem[] = [
  {
    label: RESEARCH_WORKSPACE.label,
    key: RESEARCH_WORKSPACE.path,
    icon: <ProjectOutlined />,
  },
  {
    label: 'Files',
    key: '/artifacts',
    icon: <FolderOpenOutlined />,
  },
  {
    label: TASK_STUDIO.label,
    key: TASK_STUDIO.path,
    icon: <MailOutlined />,
  },
  {
    label: SPECIALIST_HUB.label,
    key: SPECIALIST_HUB.path,
    icon: <RobotOutlined />,
  },
];

const PageLayout: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const current = useMemo(() => canonicalPath(location.pathname), [location.pathname]);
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
        <button
          type="button"
          className={`header-settings${current === '/settings' ? ' active' : ''}`}
          aria-label="Settings"
          title="Settings"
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
              <ProjectWorkspace />
            </div>
          ) : null}
          {current === TASK_STUDIO.path ? <TaskStudio /> : null}
          {current === '/specialists' ? <SpecialistStudio /> : null}
          {current === '/runtime' ? <RuntimeCenter /> : null}
          {current === '/automation' ? <Workflow /> : null}
          {current === '/artifacts' ? <File /> : null}
          {current === '/settings' ? <Settings /> : null}
          {current === '/error' ? <Error /> : null}
        </div>
      </div>
    </div>
  );
};

export default PageLayout;
