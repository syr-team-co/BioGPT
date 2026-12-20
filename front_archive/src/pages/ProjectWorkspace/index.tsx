import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import ProjectPicker, { type ProjectOption } from '../../components/ProjectPicker';
import {
  Button,
  Card,
  Empty,
  Input,
  List,
  message,
  Modal,
  Space,
  Spin,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  DashboardOutlined,
  ArrowRightOutlined,
  DatabaseOutlined,
  EditOutlined,
  ExperimentOutlined,
  FolderOpenOutlined,
  NodeIndexOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import {
  readProjectWorkspaceFolder,
  writeProjectWorkspaceFolder,
} from '../../utils/projectWorkspaceStorage';
import './index.scss';
import type { LessonId } from '../../components/QuickTours/lessons';

const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
const BioLabPage = React.lazy(() => import('../BioLab'));

interface ProjectRecord {
  project_id: string;
  project_path: string;
  metadata_version: number;
  goal_version?: number;
  name: string;
  description?: string;
  objective?: string | null;
  objective_status?: string;
  constraints?: string[];
  status?: string;
  domain_pack?: string;
  progress?: {
    total?: number;
    completed?: number;
    failed?: number;
    blocked?: number;
    running?: number;
    percent?: number;
  };
  observer_revision?: number;
  last_observed_at?: string | null;
}

interface ProjectTask {
  task_id: string;
  title?: string;
  objective?: string;
  instruction?: string;
  status?: string;
  task_version?: number;
  expected_outputs?: string[];
  specialist_instance_id?: string;
  worker_name?: string;
  summary?: string;
  error?: string;
  updated_at?: string;
  artifacts?: ProjectArtifact[];
}

interface ProjectArtifact {
  artifact_id: string;
  name?: string;
  path?: string;
  task_id?: string;
  exists?: boolean;
  size_bytes?: number;
}

interface TimelineEvent {
  event_id: string;
  event_type: string;
  subject_type?: string;
  subject_id?: string;
  occurred_at?: string;
  severity?: string;
  payload?: Record<string, unknown>;
}

interface ProjectWorkspaceData {
  authority?: string;
  schema: string;
  project: ProjectRecord;
  needs_your_decision: ProjectTask[];
  in_progress: ProjectTask[];
  recent_outcomes: ProjectTask[];
  artifacts: ProjectArtifact[];
  decisions: Array<Record<string, unknown>>;
  timeline: TimelineEvent[];
  health?: {
    summary?: string;
    health?: {
      status?: string;
      risk_count?: number;
      blocker_count?: number;
    };
  };
  resources?: {
    counts?: {
      specialists?: number;
      sessions?: number;
      runtimes?: number;
      artifacts?: number;
    };
  };
}

interface SystemResourceSnapshot {
  available?: boolean;
  scope?: string;
  cpu?: {
    logical_cores?: number;
    used_percent?: number;
    available_percent?: number;
  };
  memory?: {
    total_bytes?: number;
    available_bytes?: number;
    used_percent?: number;
    available_percent?: number;
  };
}

const projectNameFromPath = (path: string) => {
  const parts = String(path || '').replace(/[\\/]+$/, '').split(/[\\/]/);
  return parts[parts.length - 1] || 'Project';
};

const parseResponse = async (response: Response) => {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || (payload?.code && Number(payload.code) >= 400)) {
    throw new Error(payload?.msg || `Request failed (${response.status})`);
  }
  return payload;
};

const statusColor = (value?: string) => {
  const status = String(value || '').toLowerCase();
  if (['succeeded', 'complete', 'completed', 'stable'].includes(status)) return 'green';
  if (['running', 'queued', 'ready', 'active'].includes(status)) return 'blue';
  if (['awaiting_confirmation', 'proposed', 'attention'].includes(status)) return 'gold';
  if (['blocked', 'failed', 'critical'].includes(status)) return 'red';
  if (status === 'cancelled') return 'default';
  return 'default';
};

const formatAvailableMemory = (bytes?: number) => {
  const value = Number(bytes || 0);
  if (!Number.isFinite(value) || value <= 0) return '—';
  return `${(value / 1024 ** 3).toFixed(value >= 10 * 1024 ** 3 ? 0 : 1)} GB`;
};

interface WorkspaceProps {
  visible: boolean;
  advancedMode: boolean;
  setAdvancedMode: (open: boolean) => void;
  showTour: (id: LessonId) => void;
}

const ProjectWorkspace: React.FC<WorkspaceProps> = ({ visible, advancedMode, setAdvancedMode, showTour }) => {
  const [projectPath, setProjectPath] = useState(() => readProjectWorkspaceFolder());
  const [projectOptions, setProjectOptions] = useState<ProjectOption[]>(() => {
    const current = readProjectWorkspaceFolder();
    return current ? [{ label: projectNameFromPath(current), value: current }] : [];
  });
  const [projectsLoading, setProjectsLoading] = useState(false);
  const [windowsPicker, setWindowsPicker] = useState(false);
  const [workspace, setWorkspace] = useState<ProjectWorkspaceData | null>(null);
  const [loading, setLoading] = useState(() => Boolean(projectPath));
  const [actionKey, setActionKey] = useState('');
  const [systemResources, setSystemResources] = useState<SystemResourceSnapshot | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editName, setEditName] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [editObjective, setEditObjective] = useState('');
  const [editConstraints, setEditConstraints] = useState('');
  const [editConfirmed, setEditConfirmed] = useState(true);
  const pickerRequest = useRef<AbortController>();
  const workspaceRequest = useRef<AbortController>();
  const selectedPath = useRef(projectPath);
  const openOnLoad = useRef('');
  const [settingsOpen, setSettingsOpen] = useState(false);

  const loadProjects = useCallback(async () => {
    pickerRequest.current?.abort();
    pickerRequest.current = new AbortController();
    const { signal } = pickerRequest.current;
    setProjectsLoading(true);
    try {
      const payload = await fetch(`${API_BASE_URL}/api/files?view=projects`, { signal }).then(parseResponse);
      if (signal.aborted) return;
      const folders = Array.isArray(payload?.data?.files) ? payload.data.files : [];
      const options = folders
        .filter((item: any) => {
          const name = String(item?.name || '').trim();
          return name && !item?.isFile && !name.startsWith('.') && !name.startsWith('__');
        })
        .map((item: any) => ({
          label: String(item.name).trim(),
          collection: item.collection,
          value: String(item.path || '').replace(/\\/g, '/').replace(/\/$/, ''),
        }))
        .filter((item: ProjectOption) => item.value)
        .sort((left: ProjectOption, right: ProjectOption) =>
          left.label.localeCompare(right.label, undefined, { sensitivity: 'base' }),
        );
      setWindowsPicker(payload?.data?.windows_folder_picker === true &&
        ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname));
      setProjectOptions(options);
    } catch (error) {
      if (!signal.aborted) message.error(error instanceof Error ? error.message : 'Failed to load projects.');
    } finally {
      if (!signal.aborted) setProjectsLoading(false);
    }
  }, []);

  const refresh = useCallback(async () => {
    // An edit or confirmation on the last project may finish after switching.
    if (selectedPath.current !== projectPath) return;
    workspaceRequest.current?.abort();
    const path = projectPath.trim();
    if (!path) {
      setWorkspace(null);
      setLoading(false);
      return;
    }
    workspaceRequest.current = new AbortController();
    const { signal } = workspaceRequest.current;
    setLoading(true);
    try {
      const payload = await fetch(
        `${API_BASE_URL}/api/projects/workspace?project_path=${encodeURIComponent(path)}&timeline_limit=30&view=overview`,
        { signal },
      ).then(parseResponse);
      if (signal.aborted) return;
      setWorkspace(payload?.data || null);
      if (payload?.data && openOnLoad.current === path) {
        openOnLoad.current = '';
        setAdvancedMode(true);
      }
      writeProjectWorkspaceFolder(path);
    } catch (error) {
      if (signal.aborted) return;
      setWorkspace(null);
      message.error(error instanceof Error ? error.message : 'Failed to load the project.');
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [projectPath, setAdvancedMode]);

  useEffect(() => {
    void loadProjects();
    return () => pickerRequest.current?.abort();
  }, [loadProjects]);

  useEffect(() => {
    void refresh();
    return () => workspaceRequest.current?.abort();
  }, [refresh]);

  useEffect(() => {
    if (!advancedMode || !visible || !settingsOpen) return;
    let timer: number | undefined;
    let pending: AbortController | undefined;
    const loadSystemResources = async () => {
      if (pending || document.hidden) return;
      pending = new AbortController();
      const { signal } = pending;
      try {
        const payload = await fetch(`${API_BASE_URL}/api/worker/runtime_status`, { signal }).then(parseResponse);
        if (!signal.aborted) setSystemResources(payload?.data?.system_resources || null);
      } catch {
        if (!signal.aborted) setSystemResources(null);
      } finally {
        if (!signal.aborted) {
          pending = undefined;
          timer = window.setTimeout(loadSystemResources, 5000);
        }
      }
    };
    const stop = () => {
      window.clearTimeout(timer);
      pending?.abort();
      pending = undefined;
    };
    const sync = () => {
      stop();
      if (!document.hidden) void loadSystemResources();
    };
    sync();
    document.addEventListener('visibilitychange', sync);
    return () => {
      document.removeEventListener('visibilitychange', sync);
      stop();
    };
  }, [advancedMode, visible, settingsOpen]);

  const chooseProject = (path: string) => {
    if (path === selectedPath.current) {
      if (workspace) setAdvancedMode(true);
      return;
    }
    openOnLoad.current = path;
    selectedPath.current = path;
    workspaceRequest.current?.abort();
    setWorkspace(null);
    setLoading(Boolean(path));
    setAdvancedMode(false);
    setProjectPath(path);
    writeProjectWorkspaceFolder(path);
  };

  const windowsRequest = useRef<AbortController>();
  const [openingFolder, setOpeningFolder] = useState(false);
  useEffect(() => {
    if (!visible || advancedMode) windowsRequest.current?.abort();
    return () => windowsRequest.current?.abort();
  }, [visible, advancedMode, projectPath]);

  const openWindowsFolder = async () => {
    if (windowsRequest.current || !windowsPicker) return;
    const start = selectedPath.current;
    const controller = new AbortController();
    windowsRequest.current = controller;
    const { signal } = controller;
    const timeout = window.setTimeout(() => controller.abort('expired'), 300000);
    const url = API_BASE_URL + '/api/files/windows-folder';
    setOpeningFolder(true);
    const close = message.loading('Choose a folder in the Windows dialog…', 0);
    try {
      const ticket = await fetch(url, {
        method: 'POST', headers: { 'X-BioGPT-Picker': 'native' }, signal,
      }).then(parseResponse);
      const id = ticket?.data?.id;
      if (!/^[0-9a-f]{48}$/.test(id || '')) throw new Error('Could not start the Windows picker.');
      while (!signal.aborted) {
        await new Promise(resolve => window.setTimeout(resolve, 750));
        const response = await fetch(url + '/' + id, { signal, cache: 'no-store' }).then(parseResponse);
        if (signal.aborted || selectedPath.current !== start) return;
        const { status, path, name } = response?.data || {};
        if (status === 'pending') continue;
        if (status === 'cancelled') return;
        if (status !== 'ready' || !name || !path) throw new Error('Folder connection not verified.');
        setProjectOptions(rows => rows.some(item => item.value === path) ? rows : [{ label: name, value: path }, ...rows]);
        message.success('Connected read-only as raw/. Results are saved separately.');
        if (path === start && !workspace) {
          openOnLoad.current = path;
          void refresh();
        } else chooseProject(path);
        return;
      }
    } catch (error) {
      if (signal.reason === 'expired') message.warning('Folder selection timed out. Try again.');
      else if (!signal.aborted) message.error(error instanceof Error ? error.message : 'Unable to connect this folder.');
    } finally {
      window.clearTimeout(timeout);
      close();
      windowsRequest.current = undefined;
      setOpeningFolder(false);
    }
  };

  const openEditor = () => {
    const project = workspace?.project;
    if (!project) return;
    setEditName(project.name || '');
    setEditDescription(project.description || '');
    setEditObjective(project.objective || '');
    setEditConstraints((project.constraints || []).join('\n'));
    setEditConfirmed(project.objective_status === 'confirmed');
    setEditOpen(true);
  };

  const saveProject = async () => {
    if (!workspace?.project || !editName.trim() || !editObjective.trim()) {
      message.warning('Project name and objective are required.');
      return;
    }
    setActionKey('save-project');
    try {
      await fetch(`${API_BASE_URL}/api/projects/current`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath.trim(),
          name: editName.trim(),
          description: editDescription.trim(),
          objective: editObjective.trim(),
          constraints: editConstraints.split('\n').map((item) => item.trim()).filter(Boolean),
          objective_confirmed: editConfirmed,
          expected_metadata_version: workspace.project.metadata_version,
          expected_goal_version: workspace.project.goal_version,
          actor_id: 'project-workspace',
          idempotency_key: `project-workspace:objective:${workspace.project.observer_revision || 0}:${editObjective.trim()}`,
        }),
      }).then(parseResponse);
      setEditOpen(false);
      message.success('Project definition updated.');
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to update the project.');
      await refresh();
    } finally {
      setActionKey('');
    }
  };

  const decideTask = async (task: ProjectTask, decision: 'confirm' | 'decline') => {
    const run = async () => {
      const key = `${task.task_id}:${decision}`;
      setActionKey(key);
      try {
        await fetch(
          `${API_BASE_URL}/api/projects/tasks/${encodeURIComponent(task.task_id)}/${decision}`,
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              project_path: projectPath.trim(),
              actor_id: 'project-workspace',
              reason: decision === 'confirm' ? 'Confirmed in Research Workspace' : 'Declined in Research Workspace',
              expected_task_version: task.task_version,
              idempotency_key: `project-workspace:${task.task_id}:${task.task_version || 0}:${decision}`,
            }),
          },
        ).then(parseResponse);
        message.success(decision === 'confirm' ? 'Task proposal confirmed.' : 'Task proposal declined.');
        await refresh();
      } catch (error) {
        message.error(error instanceof Error ? error.message : 'Task decision failed.');
        await refresh();
      } finally {
        setActionKey('');
      }
    };

    if (decision === 'decline') {
      Modal.confirm({
        title: 'Decline this task proposal?',
        content: 'The proposal will be retained in the project timeline as a cancelled execution record.',
        okText: 'Decline proposal',
        okButtonProps: { danger: true },
        onOk: run,
      });
      return;
    }
    await run();
  };

  const healthStatus = workspace?.health?.health?.status || workspace?.project.status || 'idle';

  if (advancedMode) {
    return (
      <div className="project-workspace-advanced">
        <div className="project-workspace-advanced-body">
          <React.Suspense fallback={<div className="project-workspace-loading"><Spin size="large" /></div>}>
            <BioLabPage authority={workspace?.authority}
              projectName={workspace?.project.name || projectNameFromPath(projectPath)}
              onOverview={() => { setSettingsOpen(false); setAdvancedMode(false); void refresh(); }}
              onSettingsOpen={setSettingsOpen}
              resources={<div className="project-resource-meters" aria-label="Available system resources">
                  <Tooltip
                    title={`CPU available · ${systemResources?.cpu?.logical_cores || 0} logical cores visible to the runtime`}
                  >
                    <span className="project-resource-meter" aria-label="CPU available">
                      <DashboardOutlined />
                      <span>{systemResources?.available ? `${Math.round(Number(systemResources.cpu?.available_percent || 0))}%` : '—'}</span>
                    </span>
                  </Tooltip>
                  <Tooltip title="Memory available to the Docker/WSL runtime">
                    <span className="project-resource-meter" aria-label="Memory available">
                      <DatabaseOutlined />
                      <span>{systemResources?.available ? formatAvailableMemory(systemResources.memory?.available_bytes) : '—'}</span>
                    </span>
                  </Tooltip>
                </div>} />
          </React.Suspense>
        </div>
      </div>
    );
  }

  return (
    <div className="project-workspace">
      <div className="project-workspace-topbar">
        <div>
          <Typography.Title level={2} style={{ margin: 0 }}>Research Workspace</Typography.Title>
          <Typography.Text type="secondary">{projectPath
            ? 'Choose a project to open its workspace, or review the overview below.'
            : 'Choose a project to continue, or start with the steps below.'}</Typography.Text>
        </div>
        <Space wrap>
          <ProjectPicker
            data-bio-help="workspace.picker"
            className="project-picker"
            value={projectPath || undefined}
            placeholder={windowsPicker ? 'Choose a project or open a folder' : 'Choose a project'}
            options={projectOptions}
            loading={projectsLoading || openingFolder}
            openWindowsFolder={windowsPicker ? openWindowsFolder : undefined}
            onChange={chooseProject}
          />
          <Button
            data-bio-help="workspace.refresh"
            icon={<ReloadOutlined />}
            loading={projectsLoading || loading}
            onClick={() => {
              void loadProjects();
              void refresh();
            }}
          >Refresh</Button>
          <Button data-bio-help={workspace ? 'workspace.open' : 'workspace.chooseFirst'} type="primary"
            icon={<ExperimentOutlined />} disabled={!workspace} onClick={() => setAdvancedMode(true)}>Open workspace</Button>
        </Space>
      </div>

      {!projectPath.trim() ? (
        <section className="project-welcome" aria-labelledby="first-project">
          <div className="welcome-eyebrow">Getting started</div>
          <h2 id="first-project">Your first project</h2>
          <p>Bring your data, choose a Specialist and review a plan before you run it.</p>
          <ol>
            <li>
              <SettingOutlined />
              <div><h3>Connect a model</h3>
                <p>In AI Models, verify a connection and set a default. Skip this if your team already has one.</p></div>
              <Link data-bio-help="workspace.model" to="/settings">Open Settings <ArrowRightOutlined /></Link>
            </li>
            <li>
              <FolderOpenOutlined />
              <div><h3>Add your data</h3>
                <p>{windowsPicker ? 'Use data in place, read-only. BioGPT saves results separately.'
                  : 'In Files, create a top-level folder and drop files onto it. Each project has its own folder.'}</p></div>
              {windowsPicker ? <button type="button" data-bio-help="workspace.windows"
                disabled={openingFolder} onClick={openWindowsFolder}>Open Windows folder <ArrowRightOutlined /></button>
                : <Link data-bio-help="workspace.files" to="/artifacts">Open Files <ArrowRightOutlined /></Link>}
            </li>
            <li>
              <NodeIndexOutlined />
              <div><h3>Meet your team</h3>
                <p>Select your folder above to open the canvas. Add a Specialist and ask for a task plan.</p></div>
              <button type="button" onClick={() => showTour('project')}><PlayCircleOutlined /> Project tour</button>
            </li>
          </ol>
          <p className="welcome-hint">Need a hand? Hover over a control, use Tab or open <b>Help</b> at the top of the page.</p>
        </section>
      ) : loading && !workspace ? (
        <div className="project-workspace-loading"><Spin size="large" /></div>
      ) : workspace ? (
        <>
          <Card className="project-hero-card">
            <div className="project-hero-main">
              <div>
                <Space wrap>
                  <Typography.Title level={3} style={{ margin: 0 }}>{workspace.project.name}</Typography.Title>
                  {['blocked', 'critical', 'attention'].includes(healthStatus) && <Tag color={statusColor(healthStatus)}>{healthStatus}</Tag>}
                </Space>
                <Typography.Paragraph className="project-description" type="secondary">
                  {workspace.project.description || 'No project description yet.'}
                </Typography.Paragraph>
              </div>
              <Button data-bio-help="workspace.edit" icon={<EditOutlined />} onClick={openEditor}>Edit project</Button>
            </div>
            <div className="project-objective">
              <Typography.Text data-bio-help="workspace.goal" type="secondary">PROJECT GOAL</Typography.Text>
              <Typography.Title level={4} style={{ margin: '6px 0 8px' }}>
                {workspace.project.objective || 'Use Edit project to describe your research question.'}
              </Typography.Title>
              <Space wrap>
                {(workspace.project.constraints || []).map((constraint) => <Tag key={constraint}>{constraint}</Tag>)}
              </Space>
            </div>
          </Card>

          <div className="project-dashboard-grid">
            <Card title={<span data-bio-help="workspace.next">Next</span>} className="project-section-card">
              {workspace.needs_your_decision.length ? (
                <List
                  dataSource={workspace.needs_your_decision}
                  renderItem={(task) => (
                    <List.Item className="project-task-proposal">
                      <div className="project-task-main">
                        <Space wrap><Typography.Text strong>{task.title || task.task_id}</Typography.Text><Tag color="gold">{task.status}</Tag></Space>
                        <Typography.Paragraph type="secondary" ellipsis={{ rows: 2 }}>{task.objective || task.instruction || 'No instruction recorded.'}</Typography.Paragraph>
                        {!!task.expected_outputs?.length && <Typography.Text type="secondary">Expected: {task.expected_outputs.join(', ')}</Typography.Text>}
                      </div>
                      <Space>
                        {workspace.authority === 'mapcore' ? <Button data-bio-help="workspace.review" size="small" type="primary" onClick={() => setAdvancedMode(true)}>Review task card</Button> : <>
                        <Button data-bio-help="workspace.decline" danger size="small" loading={actionKey === `${task.task_id}:decline`} disabled={Boolean(actionKey)} onClick={() => void decideTask(task, 'decline')}>Decline</Button>
                        <Button data-bio-help="workspace.confirm" type="primary" size="small" loading={actionKey === `${task.task_id}:confirm`} disabled={Boolean(actionKey)} onClick={() => void decideTask(task, 'confirm')}>Confirm</Button>
                        </>}
                      </Space>
                    </List.Item>
                  )}
                />
              ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Nothing needs your decision." />}
            </Card>

            <Card title={<span data-bio-help="workspace.running">In progress</span>} className="project-section-card">
              {workspace.in_progress.length ? (
                <List
                  dataSource={workspace.in_progress.slice(0, 10)}
                  renderItem={(task) => (
                    <List.Item>
                      <List.Item.Meta
                        title={<Space wrap><Typography.Text>{task.title || task.task_id}</Typography.Text><Tag color={statusColor(task.status)}>{task.status}</Tag></Space>}
                        description={task.specialist_instance_id || task.worker_name || task.objective || 'Specialist assignment pending'}
                      />
                    </List.Item>
                  )}
                />
              ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No active execution right now." />}
            </Card>

            <Card title={<span data-bio-help="workspace.results">Results</span>} className="project-section-card">
              {workspace.recent_outcomes.some((task) => !['cancelled', 'canceled'].includes(String(task.status || '').toLowerCase())) ? (
                <List
                  dataSource={workspace.recent_outcomes
                    .filter((task) => !['cancelled', 'canceled'].includes(String(task.status || '').toLowerCase()))
                    .slice(0, 10)}
                  renderItem={(task) => (
                    <List.Item>
                      <List.Item.Meta
                        title={<Space wrap><Typography.Text>{task.title || task.task_id}</Typography.Text><Tag color={statusColor(task.status)}>{task.status}</Tag></Space>}
                        description={task.summary || task.error || `${task.artifacts?.length || 0} artifact(s) recorded`}
                      />
                    </List.Item>
                  )}
                />
              ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Completed work will appear here." />}
            </Card>
          </div>
        </>
      ) : <Card className="project-empty-card">
        <Empty description="Could not open this project. Check its folder, or choose another project.">
          <Button onClick={() => void refresh()} icon={<ReloadOutlined />}>Try again</Button>
        </Empty>
      </Card>}

      <Modal
        title="Project definition"
        open={editOpen}
        okText="Save project"
        confirmLoading={actionKey === 'save-project'}
        onOk={() => void saveProject()}
        onCancel={() => setEditOpen(false)}
      >
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <div><Typography.Text strong>Project name</Typography.Text><Input data-bio-help="workspace.name" aria-label="Project name" value={editName} onChange={(event) => setEditName(event.target.value)} /></div>
          <div><Typography.Text strong>Description</Typography.Text><Input.TextArea data-bio-help="workspace.description" aria-label="Description" rows={2} value={editDescription} onChange={(event) => setEditDescription(event.target.value)} /></div>
          <div><Typography.Text strong>Objective</Typography.Text><Input.TextArea data-bio-help="workspace.objective" aria-label="Objective" rows={4} value={editObjective} onChange={(event) => setEditObjective(event.target.value)} /></div>
          <div><Typography.Text strong>Constraints</Typography.Text><Input.TextArea data-bio-help="workspace.constraints" aria-label="Constraints" rows={3} placeholder="One constraint per line" value={editConstraints} onChange={(event) => setEditConstraints(event.target.value)} /></div>
          <Button data-bio-help="workspace.toggle" aria-pressed={editConfirmed} type={editConfirmed ? 'primary' : 'default'} onClick={() => setEditConfirmed((current) => !current)}>
            {editConfirmed ? 'Objective will be confirmed' : 'Save as draft objective'}
          </Button>
        </Space>
      </Modal>
    </div>
  );
};

export default React.memo(ProjectWorkspace);
