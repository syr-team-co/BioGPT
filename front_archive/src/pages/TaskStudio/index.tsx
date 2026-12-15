import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Select, Spin, Tag, Tooltip, message } from 'antd';
import { ArrowLeftOutlined, DownloadOutlined, FolderOpenOutlined, PlusOutlined, ReloadOutlined, SendOutlined, StopOutlined, UndoOutlined } from '@ant-design/icons';
import PageTour from '../../components/QuickTours/PageTour';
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

function Figure({ taskId, path, label, revision, onRegion }: {
  taskId: string; path: string; label: string; revision?: number; onRegion: (region: Region) => void;
}) {
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState(100);
  const [preview, setPreview] = useState<{ path: string; pages: number } | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [region, setRegion] = useState<Region | null>(null);
  const start = useRef<{ x: number; y: number } | null>(null);
  useEffect(() => { setPage(1); setRegion(null); }, [path, taskId]);
  useEffect(() => {
    const controller = new AbortController();
    setBusy(true); setError(''); setPreview(null);
    request(`/tasks/${taskId}/preview`, { path, page }, undefined, controller.signal).then(value => {
      if (!controller.signal.aborted) setPreview(value);
    }).catch(error => { if (!controller.signal.aborted) setError(error.message); }).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [taskId, path, page, revision]);
  const point = (event: React.PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    return { x: Math.max(0, Math.min(1, (event.clientX - box.left) / box.width)), y: Math.max(0, Math.min(1, (event.clientY - box.top) / box.height)) };
  };
  return <section className="studio-figure">
    <header><strong>{label}</strong><Tooltip title={path}><span className="studio-path">{path.split('/').pop()}</span></Tooltip>
      <a href={fileUrl(taskId, path, true)} data-bio-help="studio.download" aria-label={`Download ${label}`}><DownloadOutlined /></a></header>
    <div className="studio-figure-tools">
      <Button data-bio-help="studio.previous" aria-label="Previous page" size="small" disabled={page <= 1 || busy} onClick={() => setPage(p => p - 1)}>‹</Button>
      <span>Page {page} / {preview?.pages || '–'}</span>
      <Button data-bio-help="studio.next" aria-label="Next page" size="small" disabled={!preview || page >= preview.pages || busy} onClick={() => setPage(p => p + 1)}>›</Button>
      <Select data-bio-help="studio.zoom" aria-label="Preview zoom" size="small" value={zoom} onChange={setZoom} options={[75, 100, 150, 200].map(n => ({ value: n, label: `${n}%` }))} />
      <span data-bio-help="studio.region" className="studio-muted">Drag to mark an area</span>
    </div>
    <div className="studio-figure-scroll">
      {busy ? <Spin /> : error ? <Alert type="warning" message={error} /> : preview ?
        <div className="studio-image" style={{ width: `${zoom}%` }}
          onPointerDown={event => { start.current = point(event); setRegion(null); event.currentTarget.setPointerCapture(event.pointerId); }}
          onPointerMove={event => {
            if (!start.current) return;
            const end = point(event), first = start.current;
            setRegion({ path, page, x: Math.min(first.x, end.x), y: Math.min(first.y, end.y), width: Math.abs(first.x - end.x), height: Math.abs(first.y - end.y) });
          }} onPointerUp={event => {
            const first = start.current;
            if (first) {
              const end = point(event);
              const value = { path, page, x: Math.min(first.x, end.x), y: Math.min(first.y, end.y), width: Math.abs(first.x - end.x), height: Math.abs(first.y - end.y) };
              if (value.width > 0.01 && value.height > 0.01) { setRegion(value); onRegion(value); }
            }
            start.current = null;
          }} onPointerCancel={() => { start.current = null; }}>
          <img draggable={false} src={fileUrl(taskId, preview.path)} alt={`${label}, page ${page}`} />
          {region && <div className="studio-region" style={{ left: `${region.x * 100}%`, top: `${region.y * 100}%`, width: `${region.width * 100}%`, height: `${region.height * 100}%` }} />}
        </div> : null}
    </div>
  </section>;
}

export default function TaskStudio() {
  const [projects, setProjects] = useState<ProjectOption[]>([]);
  const [projectId, setProjectId] = useState(() => saved('project'));
  const [tasks, setTasks] = useState<Task[]>([]);
  const [taskId, setTaskId] = useState('');
  const [task, setTask] = useState<Task | null>(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [annotation, setAnnotation] = useState<Region | null>(null);
  const [mode, setMode] = useState('compare');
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
  }, [task?.messages.length, task?.activity]);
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
      if (!signal.aborted) setEntries(data);
    }).catch(e => { if (!signal.aborted) errorMessage(e); }).finally(() => { if (!signal.aborted) setLoading(false); });
    return abort;
  }, [projectId, directory, picker, refreshPicker]);
  const create = async () => {
    setLoading(true);
    try {
      const data = await request(`/projects/${projectId}/tasks`, { title, source, instance_id: instance });
      await loadTasks(projectId); selectTask(data.id); setPicker(false);
    } catch (error) { errorMessage(error); } finally { setLoading(false); }
  };
  const send = async () => {
    if (!task || active(task) || sending || !input.trim()) return;
    const id = task.id, text = input;
    setSending(true); followBottom.current = true;
    try {
      await request(`/tasks/${id}/messages`, { message: text, annotation });
      if (context.current.taskId === id) { setInput(''); setAnnotation(null); reloadTask(); }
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

  return <main className="task-studio">
    <header className="studio-header"><div><h2>Task Studio</h2><span>Fine-tune figures. Keep research results unchanged.</span></div>
      <ProjectPicker data-bio-help="studio.picker" placeholder="Select a project" value={projectId || undefined} onChange={setProjectId} options={projects} />
      <Tag data-bio-help="studio.readOnly" color="green">Workspace: read-only</Tag>
      <PageTour id="compare" />
    </header>
    <div className="studio-layout">
      <aside className="studio-sidebar">
        <Button data-bio-help="studio.new" block icon={<PlusOutlined />} disabled={!projectId} onClick={() => { setDirectory('outputs'); setSource(''); setTitle(''); setPicker(true); }}>New figure edit</Button>
        <div className="studio-task-list">{tasks.map(t => <button data-bio-help="studio.openTask" key={t.id} className={taskId === t.id ? 'selected' : ''} onClick={() => selectTask(t.id)}><strong>{t.display_id}</strong> {t.title}<small>{statusLabel(t.status)}</small></button>)}</div>
        {task && <>
          <h4 data-bio-help="studio.sources">Sources · read-only</h4><div className="studio-source-list">{task.sources.map(s => <Tooltip title={s.path} key={s.path}><div>{s.path}</div></Tooltip>)}</div>
          <h4 data-bio-help="studio.outputs">Studio files</h4><p className="studio-muted studio-path" title={task.folder}>{task.folder}</p>
          <div className="studio-source-list">{task.files.filter(f => !f.path.startsWith('previews/')).map(f => <div key={f.path}>
            <button onClick={() => { if (FIGURE.test(f.path)) setSelectedOutput(f.path); else window.open(fileUrl(task.id, f.path, true)); }} title={f.path}>{f.path}</button>
          </div>)}</div>
          <Button data-bio-help="studio.history" icon={<UndoOutlined />} onClick={() => setHistory(true)}>Edit history</Button>
          <Button data-bio-help="studio.env" style={{ marginTop: 8 }} onClick={() => setEnvironmentOpen(true)}>{task.environment?.modified ? 'Environment modified' : 'Environment'}</Button>
          {task.environment?.last_save && <small className="studio-muted">Snapshot saved · {new Date(task.environment.last_save.saved_at * 1000).toLocaleString()}</small>}
          <Button data-bio-help="studio.delete" danger type="text" style={{ marginTop: 8 }} disabled={active(task)} onClick={removeTask}>Delete edit task</Button>
        </>}
      </aside>
      <section className="studio-preview-panel">
        {!task ? <Empty description={projectId ? 'Select an edit task or choose a project figure to begin.' : 'Select a project to begin.'} /> : <>
          <div className="studio-preview-toolbar"><strong>{task.display_id} · {task.title}</strong>
            <Select data-bio-help="studio.mode" aria-label="Comparison view" value={mode} onChange={setMode} options={[{ value: 'original', label: 'Original' }, { value: 'edited', label: 'Edited' }, { value: 'compare', label: 'Compare' }]} />
            {figures.length > 0 && <Select data-bio-help="studio.output" aria-label="Edited figure" value={edited?.path} onChange={setSelectedOutput} options={figures.map(f => ({ label: f.path, value: f.path }))} />}
          </div>
          {!!task.source_changes.length && <Alert type="warning" showIcon message="Source files changed since they were last read" description={task.source_changes.join(', ')} />}
          {!!task.unsupported_files?.length && <Alert type="warning" showIcon message="Links or special files in this edit task are ignored" description={`Not backed up, not restorable and not usable as outputs: ${task.unsupported_files.join(', ')}. Ask the editor to replace them with ordinary files.`} />}
          <div className={`studio-figures ${mode === 'compare' ? 'compare' : ''}`}>
            {mode !== 'edited' && <Figure taskId={task.id} path={'/workspace/project_data/' + task.source} label="Original · read-only" onRegion={setAnnotation} />}
            {mode !== 'original' && (edited ? <Figure taskId={task.id} path={edited.path} revision={edited.mtime_ns} label="Studio edit" onRegion={setAnnotation} /> : <Empty description="The edited PDF will appear here." />)}
          </div>
        </>}
      </section>
      <section className="studio-chat-panel">
        <header><strong data-bio-help="studio.editor">Figure editor</strong>{task && <Tag>{statusLabel(task.status)}</Tag>}</header>
        {pollError && <Alert type="error" message={pollError} />}
        <div className="studio-chat-messages" ref={chat} onScroll={() => {
          const node = chat.current; if (node) followBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 90;
        }}>
          {!task?.messages.length && <p className="studio-muted">Describe changes to colors, legends, labels or layout. The editor inspects the original data and plotting code, then creates a separate Studio result.</p>}
          {task?.messages.map((m, i) => <article key={`${m.turn_id || m.time}-${i}`} className={m.role}><small>{m.role === 'user' ? 'You' : 'Studio'} · {new Date(m.time * 1000).toLocaleTimeString()}</small><div>{m.content}</div></article>)}
          {active(task) && <div className="studio-progress"><Spin size="small" /><span>{task?.activity || 'Working…'}</span></div>}
        </div>
        {recentTurn && <details className="studio-tool-calls"><summary data-bio-help="studio.calls">Tool Calls · {recentTurn.calls.length}</summary>
          {recentTurn.calls.map(call => <details key={call.call_id}><summary>{call.tool} · {call.status}</summary><p>{call.decision_summary}</p><pre>{JSON.stringify(call.args, null, 2)}</pre><pre>{call.result || 'Running…'}</pre></details>)}
          {recentTurn.log && <details><summary data-bio-help="studio.log">Runtime output</summary><pre>{recentTurn.log}</pre></details>}
        </details>}
        <div className="studio-compose">
          {annotation && <Tag data-bio-help="studio.clearArea" closable onClose={() => setAnnotation(null)}>Selected area · page {annotation.page}</Tag>}
          <Input.TextArea data-bio-help="studio.request" aria-label="Figure edit request" value={input} onChange={e => setInput(e.target.value)} disabled={!task} autoSize={{ minRows: 3, maxRows: 7 }} placeholder="Move the legend below, use a color-blind-friendly palette…" onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
          }} />
          <div><small>Edits are saved only in studio/</small>{active(task) ? <Button data-bio-help="studio.stop" danger icon={<StopOutlined />} onClick={stop} disabled={task?.status === 'saving_environment' || task?.status === 'restoring'} loading={task?.status === 'stopping'}>Stop</Button> : <Button data-bio-help="studio.send" type="primary" icon={<SendOutlined />} onClick={send} disabled={!task || !input.trim()} loading={sending}>Send</Button>}</div>
        </div>
      </section>
    </div>
    <Modal title="Choose an original project figure" open={picker} onCancel={() => setPicker(false)} onOk={create} okText="Open in Studio" okButtonProps={{ disabled: !source, loading }} width={740}>
      <Alert type="info" message="The original project stays read-only. All edits go into a new studio/Sxxx folder." />
      <div className="studio-picker-path">
        <Button data-bio-help="studio.up" aria-label="Parent folder" icon={<ArrowLeftOutlined />} disabled={!directory} onClick={() => setDirectory(directory.split('/').slice(0, -1).join('/'))} />
        <code data-bio-help="studio.path">{directory || '/'}</code>
        <Button data-bio-help="studio.refresh" icon={<ReloadOutlined />} aria-label="Refresh current folder" onClick={reloadPicker} />
      </div>
      <div className="studio-picker-files">{loading ? <Spin /> : entries.filter(e => e.path !== 'studio').map(e => <button data-bio-help={e.directory ? "studio.folder" : FIGURE.test(e.name) ? "studio.figure" : "studio.unsupported"} key={e.path} className={source === e.path ? 'selected' : ''} disabled={!e.directory && !/\.(pdf|png|jpe?g|tiff?)$/i.test(e.name)} onClick={() => {
        if (e.directory) setDirectory(e.path); else { setSource(e.path); setTitle(e.name.replace(/\.[^.]+$/, '')); }
      }}>{e.directory ? <FolderOpenOutlined /> : '▧'} {e.name}</button>)}</div>
      <p className="studio-path">{source || 'Select a PDF or figure'}</p>
      <label data-bio-help="studio.name">Edit task name<Input value={title} onChange={e => setTitle(e.target.value)} /></label>
      <label data-bio-help="studio.isolated">Isolated environment<Select value={instance} onChange={setInstance} style={{ width: '100%' }} options={[{ value: '', label: 'Base environment' }, ...environments.map(i => ({ value: i.id, label: i.name }))]} /></label>
      <p className="studio-muted">Uses an isolated copy of this environment. Missing packages can be installed through restricted public-web access. Workspace files remain read-only; image changes require an explicit save.</p>
    </Modal>
    <Modal title="Studio environment" open={environmentOpen} onCancel={() => setEnvironmentOpen(false)} footer={null} width={660}>
      <p>Source: <code>{task?.image || 'Base environment'}</code></p>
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
      {task?.environment?.last_save && <p>Saved: <code>{task.environment.last_save.image}</code>{task.environment.last_save.backup_image && <><br />Backup: <code>{task.environment.last_save.backup_image}</code></>}</p>}
    </Modal>
    <Modal title="Studio edit history" open={history} onCancel={() => setHistory(false)} footer={null} width={760}>
      <p>Tool history and file changes are independent of Workspace task versions.</p>
      {(fullTask && fullTask.id === task?.id ? fullTask : task)?.turns.slice().reverse().map((turn, i) => <details className="studio-history-turn" key={turn.id} open={i === 0}>
        <summary>{new Date(turn.started_at * 1000).toLocaleString()} · {statusLabel(turn.status)} · {turn.calls.length} calls</summary>
        <Button data-bio-help="studio.restore" size="small" disabled={active(task) || !turn.snapshot} onClick={() => restore(turn)}>Restore before this turn</Button>
        <ul>{turn.changes?.map(c => <li key={c.path}>{c.change}: {c.path}</li>)}</ul>
        {turn.calls.map(c => <details key={c.call_id}><summary>{c.tool} · {c.status}</summary><pre>{JSON.stringify(c.args, null, 2)}</pre><pre>{turn.trimmed ? 'Loading…' : c.result}</pre></details>)}
      </details>)}
    </Modal>
  </main>;
}
