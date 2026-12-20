import React, { useEffect, useRef, useState } from 'react';
import { Button, Input, List, Modal, Select, Space, Tabs, Tag, message } from 'antd';
import { taskBundleChanged, taskBundleRequest } from './TaskRunToolbar';
import FileChangePanel from './FileChangePanel';
import { taskMergeUnavailableReason } from '../TaskLifecycleUtils';

export default function TaskBundleManager({ apiBaseUrl, projectPath }: { apiBaseUrl: string; projectPath: string }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [syncError, setSyncError] = useState('');
  const refreshRef = useRef<() => Promise<void>>(async () => {});
  const [data, setData] = useState<any>({ tasks: [], errors: [] });
  const [source, setSource] = useState('');
  const [sessionId, setSessionId] = useState<string>();
  const [mergeSource, setMergeSource] = useState<string>();
  const [mergeTarget, setMergeTarget] = useState<string>();
  const [mergeReason, setMergeReason] = useState("Merge continuation of an interrupted task");
  const [mergePreview, setMergePreview] = useState<any>(null);
  const req = (path: string, method = 'GET', body = {}) => taskBundleRequest(apiBaseUrl, projectPath, path, method, body);
  useEffect(() => {
    if (!open) return;
    let disposed = false;
    let inFlight = false;
    let pending = false;
    let signature = '';
    const load = async (initial = false) => {
      if (disposed || (!initial && document.visibilityState !== 'visible')) return;
      if (inFlight) { pending = true; return; }
      inFlight = true;
      if (initial) setLoading(true);
      try {
        const next = await taskBundleRequest(apiBaseUrl, projectPath, initial ? '?adopt_legacy=1' : '');
        while (next.next_offset !== undefined && next.next_offset !== null) {
          const more = await taskBundleRequest(apiBaseUrl, projectPath, `?offset=${next.next_offset}`);
          next.tasks.push(...more.tasks); next.next_offset = more.next_offset;
        }
        if (disposed) return;
        setSyncError('');
        const nextSignature = JSON.stringify(next);
        if (nextSignature !== signature) {
          signature = nextSignature;
          setData(next);
          // MapCore lists are read-only and already synchronized through the stream.
          if (next.authority !== 'mapcore') taskBundleChanged();
        }
      } catch (e) { if (!disposed) setSyncError(String(e)); }
      finally {
        inFlight = false;
        if (!disposed) setLoading(false);
        if (pending && !disposed) { pending = false; void load(); }
      }
    };
    const changed = () => { void load(); };
    refreshRef.current = load;
    setData({ tasks: [], errors: [] });
    setMergeSource(undefined); setMergeTarget(undefined); setMergePreview(null);
    void load(true);
    const timer = window.setInterval(changed, 10000);
    window.addEventListener('task-bundle-updated', changed);
    window.addEventListener('focus', changed);
    document.addEventListener('visibilitychange', changed);
    return () => {
      disposed = true; refreshRef.current = async () => {};
      window.clearInterval(timer);
      window.removeEventListener('task-bundle-updated', changed);
      window.removeEventListener('focus', changed);
      document.removeEventListener('visibilitychange', changed);
    };
  }, [open, apiBaseUrl, projectPath]);
  const refresh = () => refreshRef.current();
  const tasks: any[] = data.tasks || [];
  const sessionOptions = Array.from(new Map<string, any>(tasks.map((t) => [t.session_id, t])).values()).map((t) => ({
    value: t.session_id, label: `${t.worker_id} · ${t.session_id}`,
  }));
  const mergeOptions = tasks.filter((t) => !t.deleted && !t.merged_into_action_id).map((t) => {
    const reason = taskMergeUnavailableReason(t);
    return { value: t.action_id, label: `${t.task_no} · ${t.plan?.title}${reason ? `(${reason})` : ''}`, disabled: !!reason };
  });
  const mergeReady = [mergeTarget, mergeSource].every((id) => !!id && mergeOptions.some((o) => o.value === id && !o.disabled));
  const renderList = (deleted: boolean) => <List size="small" loading={busy || loading} dataSource={tasks.filter((t) => !!t.deleted === deleted && !t.merged_into_action_id)} renderItem={(t: any) => <List.Item actions={deleted ? [
    <Button data-bio-help="canvas.restoreTask" key="restore" size="small" onClick={async () => {
      try { const receipt = await req(`/${encodeURIComponent(t.action_id)}/restore`, 'POST'); await refresh(); message.success(receipt.authority === 'mapcore' ? "Restore queued. Track progress in File history." : "Task and folder restored"); }
      catch (e) { message.error(String(e)); }
    }}>Restore</Button>,
  ] : []}>
    <List.Item.Meta title={<>{t.task_no} · {t.plan?.title} {t.file_error && <Tag color="gold">Needs review</Tag>}</>}
      description={<><div>{t.root_dir}</div><div>v{t.delivery_version || 1}</div>{t.merged_sources?.length > 0 && <div>Merged {t.merged_sources.map((s: any) => s.task_no).join(", ")}  · Combined results need review</div>}{t.file_error && <div>{t.file_error}</div>}</>} />
  </List.Item>} />;
  return <>
    <Button data-bio-help="canvas.taskFiles" type="text" size="small" onClick={() => setOpen(true)}>Task files</Button>
    <Modal title="Task files" open={open} width={720} onCancel={() => setOpen(false)} footer={null}>
      <Tabs items={[
        { key: 'tasks', label: "Project tasks", children: renderList(false) },
        { key: 'recycle', label: "Trash", children: renderList(true) },
        { key: 'merge', label: "Merge tasks", children: <Space direction="vertical" style={{ width: '100%' }}>
          <p>Keep one primary task and combine both execution histories and output folders. Unavailable tasks show the reason. This does not run analysis or change acceptance status.</p>
          <Select loading={loading} style={{ width: '100%' }} showSearch optionFilterProp="label" placeholder="Primary task to keep" value={mergeTarget} onChange={setMergeTarget} options={mergeOptions.filter((o) => o.value !== mergeSource)} />
          <Select loading={loading} style={{ width: '100%' }} showSearch optionFilterProp="label" placeholder="Continuation task to merge" value={mergeSource} onChange={setMergeSource} options={mergeOptions.filter((o) => o.value !== mergeTarget)} />
          <Input aria-label="Reason for merging" value={mergeReason} onChange={(e) => setMergeReason(e.target.value)} />
          <Button data-bio-help="canvas.merge" loading={busy} disabled={!mergeReady || !mergeReason.trim()} onClick={async () => {
            setBusy(true);
            try {
              const target = tasks.find((t) => t.action_id === mergeTarget);
              const origin = tasks.find((t) => t.action_id === mergeSource);
              const preview = await req('/merge', 'POST', { target_action_id: mergeTarget, source_action_id: mergeSource,
                expected_target_version: target.action_version, expected_source_version: origin.action_version, reason: mergeReason });
              setMergePreview(preview);
            } catch (e) { message.error(String(e)); } finally { setBusy(false); }
          }}>Preview task and file merge</Button>
          <FileChangePanel api={apiBaseUrl} project={projectPath} scope="project" initialPreview={mergePreview} />
        </Space> },
        { key: 'merged', label: "Merge history", children: <List size="small" dataSource={tasks.filter((t) => t.merged_into_action_id)} renderItem={(t: any) => <List.Item>{t.task_no} · {t.plan?.title} → {tasks.find((main) => main.action_id === t.merged_into_action_id)?.task_no || t.merged_into_action_id}(original execution history retained)</List.Item>} /> },
        ...(data.authority === 'mapcore' ? [] : [{ key: 'import', label: "Import", children: <Space direction="vertical" style={{ width: '100%' }}>
          <div>Import a project folder containing task_card.json. A new identity is assigned; existing results become unverified historical material, not automatically completed work.</div>
          <Input placeholder="Folder path within the project" value={source} onChange={(e) => setSource(e.target.value)} />
          <Select style={{ width: '100%' }} placeholder="Select Specialist" options={sessionOptions} value={sessionId} onChange={setSessionId} />
          <Button disabled={!source || !sessionId} loading={busy} onClick={async () => {
            setBusy(true);
            try { await req('/import', 'POST', { source_dir: source, execution_session_id: sessionId }); await refresh(); message.success("Imported as a task awaiting approval"); }
            catch (e) { message.error(String(e)); } finally { setBusy(false); }
          }}>Import as new task</Button>
        </Space> }]),
      ]} />
      {syncError && <div role="status" style={{ color: '#b45309' }}>Unable to sync the task catalog. Retrying automatically:{syncError}</div>}
      {(data.errors || []).map((error: string) => <div key={error} style={{ color: '#b45309' }}>{error}</div>)}
    </Modal>
  </>;
}
