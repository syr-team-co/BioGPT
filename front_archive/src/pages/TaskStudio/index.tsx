import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Dropdown, Input, Modal, Select, Spin, Tag, message } from 'antd';
import {
  ArrowLeftOutlined, ArrowUpOutlined, CheckOutlined, DeleteOutlined, DownOutlined, DownloadOutlined,
  FolderOpenOutlined, HistoryOutlined, MoreOutlined, PictureOutlined, PlusOutlined, ReloadOutlined,
  SettingOutlined, StopOutlined,
} from '@ant-design/icons';
import { useLocation, useNavigate } from 'react-router';
import ProjectPicker, { type ProjectOption } from '../../components/ProjectPicker';
import './index.scss';

const BASE = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
const API = `${BASE}/api/studio`;
function newRequest() {
  const controller = new AbortController();
  return { signal: controller.signal, abort: () => controller.abort() };
}

async function request(path: string, body?: object, method?: string, signal?: AbortSignal) {
  const response = await fetch(API + path, body === undefined && !method ? { signal } : {
    signal,
    method: method || 'POST', headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  // A proxy or crashed handler may answer with HTML; show the status, not a JSON parse error.
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Studio request failed (${response.status})`);
  return data;
}
const basename = (path: string) => path.split('/').pop() || path;
const FIGURE = /\.(pdf|png|jpe?g|tiff?)$/i;
type Entry = { path: string; name: string; directory: boolean; bytes: number };
type Region = { path: string; page: number; x: number; y: number; width: number; height: number };
type Call = { call_id: string; tool: string; args: any; status: string; result?: string; decision_summary?: string };
type Turn = { id: string; status: string; calls: Call[]; started_at: number; snapshot?: string; changes?: { path: string; change: string }[]; log?: string; trimmed?: boolean };
type Task = { id: string; display_id: string; title: string; status: string; folder: string; source: string; specialist: string;
  image?: string; source_image_id?: string; environment?: { modified: boolean; verified: boolean; warning?: string; preparation?: string;
    changes?: { name: string; type: string; before: string | null; after: string | null }[];
    verification_failures?: string[]; last_save?: { image: string; backup_image?: string; saved_at: number } };
  activity?: string; files: { path: string; mtime_ns: number }[]; source_changes: string[]; unsupported_files?: string[]; sources: { path: string }[];
  messages: { role: string; content: string; time: number; turn_id?: string }[]; turns: Turn[] };
const active = (task?: Task | null) => ['running', 'stopping', 'saving_environment', 'restoring'].includes(task?.status || '');
const statusLabel = (status: string) => ({ completed: 'Edit completed', blocked: 'Blocked', answered: 'Reply finished', needs_attention: 'Edit not verified', saving_environment: 'Saving environment' }[status] || status);
const fileUrl = (id: string, path: string, download = false) => `${API}/tasks/${id}/file?path=${encodeURIComponent(path)}${download ? '&download=1' : ''}`;
const errorMessage = (error: unknown) => message.error(error instanceof Error ? error.message : 'Studio request failed');
const saved = (key: string) => { try { return localStorage.getItem(`studio_${key}`) || ''; } catch { return ''; } };
const remember = (key: string, value: string) => { try { localStorage.setItem(`studio_${key}`, value); } catch { /* Optional UI state. */ } };

function Figure({ taskId, path, label, revision, annotation, onRegion, selector }: {
  taskId: string; path: string; label: string; revision?: number; annotation: Region | null;
  onRegion: (region: Region | null) => void; selector?: React.ReactNode;
}) {
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState(0);
  const [preview, setPreview] = useState<{ path: string; pages: number } | null>(null);
  const [error, setError] = useState('');
  const [retry, reload] = React.useReducer(n => n + 1, 0);
  const [drag, setDrag] = useState<Region | null>(null);
  const start = useRef<{ x: number; y: number; pointer: number } | null>(null);
  const region = drag || (annotation?.path === path && annotation.page === page ? annotation : null);
  useEffect(() => {
    const { signal, abort } = newRequest();
    setError(''); setPreview(null); start.current = null; setDrag(null);
    request('/tasks/' + taskId + '/preview', { path, page }, undefined, signal).then(value => {
      if (!signal.aborted) setPreview(value);
    }).catch(e => { if (!signal.aborted) setError(e.message); });
    return abort;
  }, [taskId, path, page, revision, retry]);
  const point = (event: React.PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = (value: number) => Math.min(1, Math.max(0, value));
    return { x: ratio((event.clientX - box.left) / box.width), y: ratio((event.clientY - box.top) / box.height) };
  };
  const boxAt = (event: React.PointerEvent<HTMLDivElement>): Region | null => {
    const first = start.current;
    if (!first || first.pointer !== event.pointerId) return null;
    const end = point(event);
    return { path, page, x: Math.min(first.x, end.x), y: Math.min(first.y, end.y),
      width: Math.abs(first.x - end.x), height: Math.abs(first.y - end.y) };
  };
  const changePage = (next: number) => {
    if (annotation?.path === path) onRegion(null);
    setPage(next);
  };
  return <section className="studio-figure" aria-label={label}>
    <div className="studio-figure-tools">
      <span className="studio-version" data-bio-help="studio.region">{label}</span>
      {selector}
      <span className="studio-tool-spacer" />
      {preview && preview.pages > 1 && <>
        <Button data-bio-help="studio.previous" type="text" aria-label="Previous page" size="small"
          disabled={page <= 1} onClick={() => changePage(page - 1)}>‹</Button>
        <span>{page} / {preview.pages}</span>
        <Button data-bio-help="studio.next" type="text" aria-label="Next page" size="small"
          disabled={page >= preview.pages} onClick={() => changePage(page + 1)}>›</Button>
      </>}
      <Select data-bio-help="studio.zoom" aria-label="Preview zoom" size="small" variant="borderless"
        value={zoom} onChange={setZoom} popupMatchSelectWidth={106}
        options={[0, 75, 100, 150, 200].map(n => ({ value: n, label: n ? n + '%' : 'Fit' }))} />
      <a href={fileUrl(taskId, path, true)} data-bio-help="studio.download" aria-label={'Download ' + label}
        title={'Download ' + basename(path)}><DownloadOutlined /></a>
    </div>
    <div className="studio-figure-scroll">
      {error ? <Alert type="warning" message={error} action={<Button size="small" onClick={reload}>Retry</Button>} />
        : !preview ? <Spin /> : (
          <div className={zoom ? 'studio-image' : 'studio-image is-fit'} style={zoom ? { width: zoom + '%' } : undefined}
            onPointerDown={e => {
              if (!e.isPrimary || e.button !== 0) return;
              start.current = { ...point(e), pointer: e.pointerId };
              e.currentTarget.setPointerCapture(e.pointerId);
            }}
            onPointerMove={e => { if (start.current?.pointer === e.pointerId) setDrag(boxAt(e)); }}
            onPointerUp={e => {
              const value = boxAt(e);
              if (!value) return;
              start.current = null;
              setDrag(null);
              if (value.width > 0.01 && value.height > 0.01) onRegion(value);
            }}
            onLostPointerCapture={() => { start.current = null; setDrag(null); }}>
            <img draggable={false} src={fileUrl(taskId, preview.path)} alt={label + ', page ' + page}
              onError={() => setError('Could not display this preview.')} />
            {region && <div className="studio-region" style={{ left: region.x * 100 + '%', top: region.y * 100 + '%',
              width: region.width * 100 + '%', height: region.height * 100 + '%' }} />}
          </div>
        )}
    </div>
  </section>;
}

export default function TaskStudio() {
  const location = useLocation();
  const navigate = useNavigate();
  const pendingSource = useRef<{ project: string; path: string }>();
  const [projects, setProjects] = useState<ProjectOption[]>([]);
  const [projectId, setProjectId] = useState(() => saved('project'));
  const [tasks, setTasks] = useState<Task[]>([]);
  const [taskId, setTaskId] = useState('');
  const [task, setTask] = useState<Task | null>(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [annotation, setAnnotation] = useState<Region | null>(null);
  const [mode, setMode] = useState('edited');
  const [conversation, setConversation] = useState(false);
  const [downloads, setDownloads] = useState(false);
  const [selectedOutput, setSelectedOutput] = useState('');
  const [picker, setPicker] = useState(false);
  const [directory, setDirectory] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [source, setSource] = useState('');
  const [title, setTitle] = useState('');
  const [instance, setInstance] = useState('');
  const [environments, setEnvironments] = useState<{ id: string; name: string }[]>([]);
  const [history, setHistory] = useState(false);
  const [fullTask, setFullTask] = useState<Task | null>(null);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [pollError, setPollError] = useState('');
  const [environmentOpen, setEnvironmentOpen] = useState(false);
  const [savingEnvironment, setSavingEnvironment] = useState(false);
  const chat = useRef<HTMLDivElement>(null);
  const followBottom = useRef(true);
  const context = useRef({ projectId, taskId });
  context.current = { projectId, taskId };

  const [refreshTask, reloadTask] = React.useReducer(n => n + 1, 0);
  const [refreshPicker, reloadPicker] = React.useReducer(n => n + 1, 0);
  useEffect(() => {
    const next = location.state?.figure;
    if (!next || typeof next.path !== 'string' || !FIGURE.test(next.path) || !projects.length) return;
    navigate(location.pathname, { replace: true, state: null });
    if (!projects.some(p => p.value === next.project)) {
      message.warning('Project not available. Choose an original figure to continue.');
      return;
    }
    setSource(''); setTitle(''); setInstance('');
    pendingSource.current = next;
    setProjectId(next.project);
    setDirectory(next.path.split('/').slice(0, -1).join('/'));
    setPicker(true);
    reloadPicker();
  }, [location.state, projects]);
  useEffect(() => {
    const { signal, abort } = newRequest();
    request('/projects', undefined, undefined, signal).then(rows => {
      if (!signal.aborted) setProjects(rows.map(({ name, id, collection }) => ({ label: name, value: id, collection })));
    }).catch(e => { if (!signal.aborted) errorMessage(e); });
    return abort;
  }, []);
  const loadTasks = useCallback(async (id: string, signal?: AbortSignal) => {
    const data = await request('/projects/' + id + '/tasks', undefined, undefined, signal);
    if (!signal?.aborted && context.current.projectId === id) setTasks(data);
  }, []);
  useEffect(() => {
    setTaskId(saved('task_' + projectId)); setTask(null); setTasks([]); setInput(''); setAnnotation(null); setEnvironments([]); setInstance('');
    remember('project', projectId);
    const { signal, abort } = newRequest();
    if (projectId) loadTasks(projectId, signal).catch(e => { if (!signal.aborted) errorMessage(e); });
    return abort;
  }, [projectId, loadTasks]);
  const selectTask = (id: string) => { remember('task_' + projectId, id); setTaskId(id); };
  useEffect(() => {
    setMode('edited'); setConversation(false); setDownloads(false); setEnvironmentOpen(false); setHistory(false);
    setTask(null); setInput(''); setAnnotation(null); setSelectedOutput(''); setPollError(''); followBottom.current = true;
  }, [taskId]);
  useEffect(() => {
    if (!taskId) return;
    const { signal, abort } = newRequest();
    let timer: ReturnType<typeof setTimeout>;
    let pending = false;
    const poll = async () => {
      clearTimeout(timer);
      if (pending || document.hidden || signal.aborted) return;
      pending = true;
      try {
        const data = await request('/tasks/' + taskId + '?compact=1', undefined, undefined, signal);
        if (!signal.aborted && context.current.taskId === taskId) {
          setTask(data); setPollError('');
          setTasks(rows => rows.map(row => row.id === data.id ? { ...row, status: data.status } : row));
          if (active(data)) timer = setTimeout(poll, 2000);
        }
      } catch (error) {
        if (!signal.aborted) {
          setPollError((error as Error).message);
          timer = setTimeout(poll, 10000);
        }
      } finally { pending = false; }
    };
    void poll();
    document.addEventListener('visibilitychange', poll);
    window.addEventListener('focus', poll);
    return () => {
      abort(); clearTimeout(timer);
      document.removeEventListener('visibilitychange', poll);
      window.removeEventListener('focus', poll);
    };
  }, [taskId, refreshTask]);
  useEffect(() => {
    if (followBottom.current && chat.current) chat.current.scrollTop = chat.current.scrollHeight;
  }, [task?.messages.length, task?.activity, conversation]);
  useEffect(() => {
    // Polling omits older tool output; the history dialog loads the complete record once.
    setFullTask(null);
    if (!history || !taskId) return;
    const { signal, abort } = newRequest();
    request('/tasks/' + taskId, undefined, undefined, signal).then(data => {
      if (!signal.aborted) setFullTask(data);
    }).catch(e => { if (!signal.aborted) errorMessage(e); });
    return abort;
  }, [history, taskId]);
  useEffect(() => {
    if (!picker || !projectId) return;
    const { signal, abort } = newRequest();
    request('/projects/' + projectId + '/environments', undefined, undefined, signal).then(data => {
      if (!signal.aborted) setEnvironments(data);
    }).catch(e => { if (!signal.aborted) errorMessage(e); });
    return abort;
  }, [projectId, picker]);
  useEffect(() => {
    if (!picker || !projectId) return;
    const { signal, abort } = newRequest();
    setLoading(true); setEntries([]); setSource('');
    request('/projects/' + projectId + '/files?path=' + encodeURIComponent(directory), undefined, undefined, signal).then(data => {
      if (signal.aborted) return;
      setEntries(data);
      const origin = pendingSource.current;
      if (origin?.project === projectId) {
        pendingSource.current = undefined;
        const entry = data.find((e: Entry) => !e.directory && e.path === origin.path);
        if (!entry) message.warning('This figure is no longer available. Select another source.');
        else { setSource(entry.path); setTitle(entry.name.replace(/\.[^.]+$/, '')); }
      }
    }).catch(e => {
      if (signal.aborted) return;
      // New projects do not necessarily have an outputs/ folder yet.
      if (directory === 'outputs' && !pendingSource.current && e.message === 'Select a directory') setDirectory('');
      else errorMessage(e);
    }).finally(() => { if (!signal.aborted) setLoading(false); });
    return abort;
  }, [projectId, directory, picker, refreshPicker]);
  const closePicker = () => {
    if (creating) return;
    pendingSource.current = undefined;
    setPicker(false);
  };
  const create = async () => {
    if (!projectId || !source || loading || creating) return;
    setCreating(true);
    try {
      const data = await request('/projects/' + projectId + '/tasks', { title, source, instance_id: instance });
      if (context.current.projectId !== projectId) return;
      // Open the created edit even if refreshing the selector fails.
      setTasks(rows => [data, ...rows.filter(t => t.id !== data.id)]);
      selectTask(data.id); setPicker(false);
      void loadTasks(projectId).catch(errorMessage);
    } catch (error) { errorMessage(error); } finally { setCreating(false); }
  };
  const send = async () => {
    if (!task || active(task) || sending || !input.trim()) return;
    const id = task.id, text = input;
    setSending(true); followBottom.current = true;
    try {
      const started = await request(`/tasks/${id}/messages`, { message: text, annotation });
      if (context.current.taskId === id) {
        // Keep the preview stable and expose Stop while the first poll is in flight.
        setTask(prev => prev?.id === id ? { ...prev, status: started.status, activity: started.activity } : prev);
        setInput(''); setAnnotation(null); reloadTask();
      }
    } catch (error) { errorMessage(error); } finally { setSending(false); }
  };
  const stop = async () => {
    if (!task) return;
    const id = task.id;
    setTask({ ...task, status: 'stopping' });
    try { await request(`/tasks/${id}/stop`, {}); } catch (error) { errorMessage(error); }
    finally { if (context.current.taskId === id) reloadTask(); }
  };
  const restore = (turn: Turn) => Modal.confirm({ title: 'Restore Studio files?', content: 'Restore this edit task to before the selected turn. Current Studio files are backed up first. Original Workspace results never change.',
    okText: 'Restore', onOk: async () => {
      if (!task) return;
      const id = task.id;
      try {
        await request(`/tasks/${id}/restore`, { turn_id: turn.id });
        if (context.current.taskId === id) reloadTask();
      } catch (error) { errorMessage(error); }
    } });
  const removeTask = () => Modal.confirm({ title: 'Delete this edit task?',
    content: `Removes ${task?.display_id} from the list and frees its container. Files in ${task?.folder} stay on disk, and saved environment images are kept.`,
    okText: 'Delete', okButtonProps: { danger: true }, onOk: async () => {
      if (!task) return;
      const id = task.id;
      try {
        await request(`/tasks/${id}`, undefined, 'DELETE');
        remember(`task_${projectId}`, ''); setTaskId(''); setTask(null);
        await loadTasks(projectId);
      } catch (error) { errorMessage(error); }
    } });
  const saveEnvironment = async (saveMode: 'save_as' | 'overwrite') => {
    if (!task) return;
    const id = task.id;
    setSavingEnvironment(true);
    try {
      const receipt = await request(`/tasks/${id}/environment/save`, { mode: saveMode, confirmed: saveMode === 'overwrite', expected_source_id: task.source_image_id });
      message.success(`Environment saved: ${receipt.image}`);
      if (context.current.taskId === id) reloadTask();
    } catch (error) { errorMessage(error); } finally { setSavingEnvironment(false); }
  };
  const outputs = (task?.files || []).filter(f => f.path.startsWith('outputs/')).sort((a, b) => b.mtime_ns - a.mtime_ns);
  const figures = outputs.filter(f => FIGURE.test(f.path));
  const edited = figures.find(f => f.path === selectedOutput) || figures[0];
  const recentTurn = task?.turns[task.turns.length - 1];

  const available = entries.filter(e => e.path !== 'studio' && (e.directory || FIGURE.test(e.name)));
  const view = edited ? mode : 'original';
  const openPicker = () => {
    pendingSource.current = undefined;
    setDirectory('outputs'); setSource(''); setTitle(''); setInstance(''); setPicker(true);
  };
  const switchOutput = (path: string) => {
    if (annotation && annotation.path !== '/workspace/project_data/' + task?.source) setAnnotation(null);
    setSelectedOutput(path);
    setDownloads(false);
    if (mode === 'original') setMode('edited');
  };
  const pickProject = <ProjectPicker data-bio-help="studio.picker" placeholder="Select a project"
    value={projectId || undefined} onChange={setProjectId} options={projects} />;
  const chooseFigure = <Button data-bio-help="studio.new" aria-label="Open figure" type={task ? 'text' : 'primary'}
    icon={<PlusOutlined />} onClick={openPicker}>Open figure</Button>;
  const lastMessage = task?.messages[task.messages.length - 1];
  const problem = task && ['failed', 'blocked', 'needs_attention', 'interrupted'].includes(task.status);
  const outputSelector = figures.length > 1 && <Select data-bio-help="studio.output" aria-label="Edited figure"
    variant="borderless" size="small" className="studio-output" popupMatchSelectWidth={260}
    value={edited?.path} onChange={switchOutput} options={figures.map(f => ({
      value: f.path, label: f.path.slice('outputs/'.length),
    }))} />;
  return <main className="task-studio">
    {projectId && <header className="studio-header">
      {pickProject}
      {!!tasks.length && <>
        <span className="studio-separator">/</span>
        <Select showSearch variant="borderless" data-bio-help="studio.openTask" aria-label="Edit task"
          className="studio-edits" placeholder="Previous edits" optionFilterProp="label"
          value={taskId || undefined} onChange={selectTask} popupMatchSelectWidth={320}
          options={tasks.map(t => ({ value: t.id, label: t.display_id + ' · ' + t.title }))} />
      </>}
      <span className="studio-tool-spacer" />
      {task && <>
        {chooseFigure}
        <Dropdown trigger={['click']} menu={{ items: [
          { key: 'history', 'data-bio-help': 'studio.history', label: 'Edit history', icon: <HistoryOutlined />,
            onClick: () => setHistory(true) },
          { key: 'downloads', 'data-bio-help': 'studio.outputs', label: 'Downloads', icon: <DownloadOutlined />,
            onClick: () => setDownloads(true) },
          { key: 'env', 'data-bio-help': 'studio.env', label: task.environment?.modified ? 'Environment · modified' : 'Environment',
            icon: <SettingOutlined />, onClick: () => setEnvironmentOpen(true) },
          { type: 'divider' },
          { key: 'delete', 'data-bio-help': 'studio.delete', danger: true, disabled: active(task) || sending || savingEnvironment,
            label: 'Delete edit task', icon: <DeleteOutlined />, onClick: removeTask },
        ] }}>
          <Button type="text" aria-label="More options" icon={<MoreOutlined />} />
        </Dropdown>
      </>}
    </header>}
    {pollError && <Alert type="error" message={pollError} />}
    {!task ? <div className="studio-start">
      {taskId && !pollError ? <Spin /> : <>
        <PictureOutlined className="studio-start-icon" />
        {projectId ? chooseFigure : pickProject}
      </>}
    </div> : <>
      {task.source_changes.length > 0 && <Alert type="warning" showIcon
        message={<details><summary>Original files changed</summary>{task.source_changes.join(', ')}</details>} />}
      {!!task.unsupported_files?.length && <Alert type="warning" showIcon
        message={<details><summary>Some files cannot be saved or restored</summary>
          Links and special files are ignored: {task.unsupported_files.join(', ')}. Ask for regular files instead.
        </details>} />}
      <div className={'studio-figures ' + view}>
        {view !== 'edited' && <Figure key={task.id + ':source'} taskId={task.id}
          path={'/workspace/project_data/' + task.source} label="Original" annotation={annotation} onRegion={setAnnotation} />}
        {view !== 'original' && edited && <Figure key={task.id + ':' + edited.path} taskId={task.id}
          path={edited.path} revision={edited.mtime_ns} label="Edited" selector={outputSelector}
          annotation={annotation} onRegion={setAnnotation} />}
      </div>
      <section className="studio-bottom">
        {edited && <Select data-bio-help="studio.mode" aria-label="Comparison view" className="studio-mode"
          value={view} onChange={next => { setMode(next); setAnnotation(null); }}
          options={[{ value: 'original', label: 'Original' }, { value: 'edited', label: 'Edited' },
            { value: 'compare', label: 'Compare' }]} />}
        <div className="studio-chat">
          {(lastMessage || recentTurn || active(task) || problem) && <>
            <button type="button" data-bio-help="studio.editor" aria-label="Conversation" aria-expanded={conversation}
              className={'studio-latest' + (problem ? ' issue' : '')}
              onClick={() => setConversation(open => !open)}>
              {active(task) ? <Spin size="small" /> : task.status === 'completed' ? <CheckOutlined /> : null}
              <span>{active(task) ? task.activity || 'Working…'
                : (problem ? statusLabel(task.status) + ' · ' : '') + (lastMessage?.content || statusLabel(task.status))}</span>
              <DownOutlined rotate={conversation ? 0 : 180} />
            </button>
            {conversation && <div className="studio-chat-messages" ref={chat} onScroll={() => {
              const node = chat.current; if (node) followBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 90;
            }}>
              {task.messages.map((m, i) => <article key={i} className={m.role}>
                <small>{m.role === 'user' ? 'You' : 'Studio'} · {new Date(m.time * 1000).toLocaleTimeString()}</small>
                <div>{m.content}</div>
              </article>)}
              {recentTurn && <details className="studio-tool-calls" key={recentTurn.id}>
                <summary data-bio-help="studio.calls">Tool Calls · {recentTurn.calls.length}</summary>
                {recentTurn.calls.map(call => <details key={call.call_id}>
                  <summary>{call.tool} · {call.status}</summary><p>{call.decision_summary}</p>
                  <pre>{JSON.stringify(call.args, null, 2)}</pre><pre>{call.result || 'Running…'}</pre>
                </details>)}
                {recentTurn.log && <details><summary data-bio-help="studio.log">Runtime output</summary>
                  <pre>{recentTurn.log}</pre></details>}
              </details>}
            </div>}
          </>}
          {annotation && <Tag data-bio-help="studio.clearArea" closable onClose={() => setAnnotation(null)}>
            Selected area · page {annotation.page}
          </Tag>}
          <div className="studio-compose">
            <Input.TextArea data-bio-help="studio.request" aria-label="Figure edit request" variant="borderless"
              placeholder="What would you like to change?" autoSize={{ minRows: 1, maxRows: 5 }}
              value={input} onChange={e => setInput(e.target.value)} disabled={sending}
              onKeyDown={e => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) {
                  e.preventDefault();
                  if (!e.repeat) void send();
                }
              }} />
            {active(task)
              ? <Button data-bio-help="studio.stop" danger icon={<StopOutlined />} onClick={stop}
                disabled={task.status === 'saving_environment' || task.status === 'restoring'} loading={task.status === 'stopping'}>Stop</Button>
              : <Button data-bio-help="studio.send" type="primary" shape="circle" aria-label="Send" icon={<ArrowUpOutlined />}
                onClick={send} disabled={!input.trim()} loading={sending} />}
          </div>
        </div>
      </section>
    </>}
    <Modal title="Downloads" open={downloads} onCancel={() => setDownloads(false)} footer={null} width={590}>
      {task && <div className="studio-downloads">
        <a href={fileUrl(task.id, '/workspace/project_data/' + task.source, true)}>
          <span>Original · {basename(task.source)}</span><DownloadOutlined />
        </a>
        {task.files.filter(f => !f.path.startsWith('previews/')).map(f =>
          <a key={f.path} href={fileUrl(task.id, f.path, true)}><span>{f.path}</span><DownloadOutlined /></a>)}
      </div>}
    </Modal>
    <Modal title="Choose an original project figure" open={picker} onCancel={closePicker} onOk={create}
      okText="Open in Studio" okButtonProps={{ disabled: !source || loading, loading: creating }}
      cancelButtonProps={{ disabled: creating }} maskClosable={!creating} closable={!creating} width={680}>
      <div className="studio-picker-path">
        <Button data-bio-help="studio.up" aria-label="Parent folder" icon={<ArrowLeftOutlined />} type="text"
          disabled={!directory || creating} onClick={() => setDirectory(directory.split('/').slice(0, -1).join('/'))} />
        <span data-bio-help="studio.path" title={directory}>{directory || '/'}</span>
        <Button data-bio-help="studio.refresh" icon={<ReloadOutlined />} type="text"
          disabled={creating || loading} aria-label="Refresh current folder" onClick={reloadPicker} />
      </div>
      <div className="studio-picker-files">
        {loading ? <Spin /> : !available.length ? <p>No figures in this folder.</p> : available.map(e =>
          <button data-bio-help={e.directory ? 'studio.folder' : 'studio.figure'} key={e.path}
            aria-pressed={source === e.path} disabled={creating} title={e.name} onClick={() => {
              if (e.directory) setDirectory(e.path);
              else { setSource(e.path); setTitle(e.name.replace(/\.[^.]+$/, '')); }
            }}>
            {e.directory ? <FolderOpenOutlined /> : <PictureOutlined />}<span>{e.name}</span>
            {source === e.path && <CheckOutlined />}
          </button>)}
      </div>
      {source && <div className="studio-picker-selection">
        <span className="studio-path" title={source}>{source}</span>
        <details key={source}><summary>Options{instance && ` · ${environments.find(e => e.id === instance)?.name || instance}`}</summary>
          <label data-bio-help="studio.name">Edit name<Input value={title} disabled={creating} onChange={e => setTitle(e.target.value)} /></label>
          <label data-bio-help="studio.isolated">Environment<Select aria-label="Starting environment" value={instance} onChange={setInstance}
            disabled={creating} options={[{ value: '', label: 'Base environment' }, ...environments.map(i => ({ value: i.id, label: i.name }))]} /></label>
        </details>
      </div>}
      <small className="studio-note" data-bio-help="studio.readOnly">Edits are saved separately. The original stays unchanged.</small>
    </Modal>
    <Modal title="Studio environment" open={environmentOpen} onCancel={() => setEnvironmentOpen(false)} footer={null} width={660}>
      <p>Image: <code>{task?.image || 'Base environment'}</code></p>
      <Alert type="info" message="Packages are installed only in this Studio container." description="The container stops after each turn and keeps its disk changes. Saving an image excludes mounted Workspace results and Studio output folders; it does not update Specialist profile files or restart Workspace containers." />
      {task?.environment?.warning && <Alert type="warning" message={task.environment.warning} />}
      {task?.environment?.preparation && <p>{task.environment.preparation}</p>}
      <ul>{task?.environment?.changes?.map(c => <li key={`${c.type}:${c.name}`}>{c.type} · {c.name}: {c.before || 'Not installed'} → {c.after || 'Removed'}</li>)}</ul>
      {!!task?.environment?.verification_failures?.length && <Alert type="error" message={`Cannot load: ${task.environment.verification_failures.join(', ')}`} />}
      {!task?.environment?.modified && <p>No unsaved package changes recorded.</p>}
      <Button data-bio-help="studio.saveImage" type="primary" loading={savingEnvironment} disabled={active(task) || !task?.environment?.verified} onClick={() => saveEnvironment('save_as')}>Save as new image</Button>{' '}
      <Button data-bio-help="studio.overwrite" danger disabled={active(task) || savingEnvironment || !task?.environment?.verified || !task.image || task.image.startsWith('sha256:')} onClick={() => Modal.confirm({
        title: 'Back up and overwrite the source image?', content: `This replaces ${task?.image} for future containers. A recoverable backup image is kept. Existing Workspace containers and original result files are not changed.`,
        okText: 'Back up and overwrite', okButtonProps: { danger: true }, onOk: () => saveEnvironment('overwrite') })}>Overwrite source image</Button>
      {task?.environment?.last_save && <p>Saved {new Date(task.environment.last_save.saved_at * 1000).toLocaleString()}: <code>{task.environment.last_save.image}</code>{task.environment.last_save.backup_image && <><br />Backup: <code>{task.environment.last_save.backup_image}</code></>}</p>}
    </Modal>
    <Modal title="Studio edit history" open={history} onCancel={() => setHistory(false)} footer={null} width={760}>
      {task && <details className="studio-history-turn">
        <summary data-bio-help="studio.sources">File details</summary>
        <p>{task.folder}</p>
        {task.sources.map(s => <div key={s.path}>{s.path}</div>)}
      </details>}
      {(fullTask && fullTask.id === task?.id ? fullTask : task)?.turns.slice().reverse().map((turn, i) => <details className="studio-history-turn" key={turn.id} open={i === 0}>
        <summary>{new Date(turn.started_at * 1000).toLocaleString()} · {statusLabel(turn.status)} · {turn.calls.length} calls</summary>
        <Button data-bio-help="studio.restore" size="small" disabled={active(task) || !turn.snapshot} onClick={() => restore(turn)}>Restore before this turn</Button>
        <ul>{turn.changes?.map(c => <li key={c.path}>{c.change}: {c.path}</li>)}</ul>
        {turn.calls.map(c => <details key={c.call_id}><summary>{c.tool} · {c.status}</summary><pre>{JSON.stringify(c.args, null, 2)}</pre><pre>{turn.trimmed ? 'Loading…' : c.result}</pre></details>)}
      </details>)}
    </Modal>
  </main>;
}
