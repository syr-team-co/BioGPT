import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Input, Modal, Select, Space, Tag, message } from 'antd';
import { visibleFileChanges } from '../FileChangeVisibility';

export type Change = {
  operation_id: string; operation: string; path: string; destination?: string;
  status: string; expires_at?: number; error?: string; content_preview?: string;
  managed_change?: boolean; undone_by?: string; next_offset?: number;
  progress?: { completed: number; total: number; bytes: number }; result?: { recoverable?: boolean };
  items?: { source: string; destination: string; phase?: string }[]; item_count?: number; skipped_count?: number;
  merge_preview?: { target_task_no: string; source_task_no: string; reason: string; conflict_count: number; affected_task_count: number };
  task_recycle?: { task_no: string; action_id: string; title: string; version: number };
  remove_directory?: boolean;
  revision?: number; plan_hash?: string;
  authority?: string;
  requested_by?: { kind?: string } | null;
  origin?: string; backup?: string;
};
const labels: Record<string, string> = { merge_tasks: "Merge tasks and output folders", undo_task_merge: "Undo task merge", merge: "Merge folders", move: "Move / rename", trash: "Move to trash", undo: "Undo change", write: "Write file", copy: "Copy", mkdir: "New folder" };
const statuses: Record<string, string> = { pending: "Awaiting approval", queued: "Queued", running: "Running", succeeded: "Completed", partial: "Partially completed", stopped: "Stopped", failed: "Failed", stale: "Preview expired", cancelled: "Cancelled", restored: "Restored" };
Object.assign(labels, { external_create: 'External creation', external_modify: 'External edit', external_delete: 'External deletion', external_move: 'External move / rename' });
Object.assign(labels, { discard_run: 'Discard run', discard_version: 'Discard version', discard_plan: 'Discard plan', delete_run: 'Delete historical execution (task kept)' });

export default function FileChangePanel({ api, project, scope, busy = false, revision = '', onContinue, history = false, chatOnly = false, initialPreview, previewOnly = false, onPreviewClose }: {
  api: string; project: string; scope: string; busy?: boolean; revision?: string;
  onContinue?: (text: string) => void; history?: boolean;
  chatOnly?: boolean;
  initialPreview?: Change | null;
  previewOnly?: boolean; onPreviewClose?: () => void;
}) {
  const [items, setItems] = useState<Change[]>([]);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [preview, setPreview] = useState<Change | null>(null);
  const closePreview = () => { setPreview(null); onPreviewClose?.(); };
  useEffect(() => { if (initialPreview) setPreview(initialPreview); }, [initialPreview]);
  const [page, setPage] = useState(0);
  const [operation, setOperation] = useState('move');
  const [source, setSource] = useState('');
  const [destination, setDestination] = useState('');
  const known = useRef<Record<string, string>>({});
  const params = new URLSearchParams({ project_path: project, scope_key: scope, offset: String(page * 20) }).toString();
  const endpoint = `${api}/api/worker/chat/file-operations`;
  const load = useCallback(async (signal?: AbortSignal) => {
    const response = await fetch(`${endpoint}?${params}`, { signal });
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Unable to load file changes");
    const next: Change[] = payload.data || [];
    let changed = false;
    next.forEach((item) => {
      if (known.current[item.operation_id] && known.current[item.operation_id] !== item.status) changed = true;
      known.current[item.operation_id] = item.status;
    });
    setItems(next); setError('');
    if (changed) window.dispatchEvent(new CustomEvent('task-bundle-updated'));
  }, [endpoint, params]);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch((e) => { if (!controller.signal.aborted) setError(String(e.message || e)); });
    const timer = window.setInterval(() => { if (!document.hidden) void load(controller.signal).catch(() => {}); }, 2500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [load, revision]);
  const post = async (suffix: string, data: Record<string, unknown>) => {
    const response = await fetch(`${endpoint}${suffix}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_path: project, scope_key: scope, ...data }) });
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "File operation failed");
    return payload.data as Change & { ok?: boolean };
  };
  const perform = async (item: Change, command: string) => {
    setWorking(true);
    try {
      let result;
      if (command === 'undo') result = await post('', { operation: 'undo', operation_id: item.operation_id });
      else if (command === 'stop' || command === 'resume') result = await post(`/${item.operation_id}/control`, { operation: command });
      else result = await post(`/${item.operation_id}/${command === 'restore' ? 'restore' : 'decision'}`, {
        decision: command, expected_revision: item.revision, plan_hash: item.plan_hash });
      if (result.status === 'pending') setPreview(result);
      else if (result.ok === false) throw new Error(result.error || "The operation did not run. Refresh the preview.");
      else { closePreview(); message.success(result.status === 'queued' ? "Approved and running in the background. Track progress in File history." : command === 'stop' ? "Stop requested. Completed file changes will be retained." : item.operation === 'trash' && result.status === 'succeeded' ? "Moved to trash. Restore from File history." : "Operation status updated"); }
      await load(); window.dispatchEvent(new CustomEvent('task-bundle-updated'));
    } catch (e) { message.error(e instanceof Error ? e.message : String(e)); void load().catch(() => {}); }
    finally { setWorking(false); }
  };
  const propose = async () => {
    setWorking(true);
    try {
      const result = await post('', { operation, path: source.trim(), destination: destination.trim() });
      if (result.status === 'pending') setPreview(result);
      else if (!result.ok) throw new Error(result.error || "No file-change preview was generated");
      await load();
    } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
    finally { setWorking(false); }
  };
  const previewPage = async (offset: number) => {
    if (!preview) return;
    try {
      const response = await fetch(`${endpoint}/${preview.operation_id}?${new URLSearchParams({ project_path: project, scope_key: scope, offset: String(offset) })}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Unable to load preview");
      setPreview(payload.data);
    } catch (e) { message.error(String(e)); }
  };
  const visible = visibleFileChanges(items, history, chatOnly);
  if (previewOnly && !preview) return null;
  if (!history && !visible.length && !error && !preview) return null;
  const label = (item: Change) => `${labels[item.operation] || item.operation}: ${item.path}${item.destination && item.operation !== 'discard_run' ? ` → ${item.destination}` : ''}`;
  return <div style={{ fontSize: 12, paddingTop: 6 }}>
    {history && <><p>File Manager saves retain previous content; deletes go to trash. External changes are verified and recorded, but may have no recoverable backup.</p>
      <Space.Compact style={{ width: '100%', marginBottom: 8 }}>
        <Select value={operation} onChange={setOperation} style={{ width: 160 }} options={['move', 'trash'].map((value) => ({ value, label: labels[value] }))} />
        <Input value={source} onChange={(e) => setSource(e.target.value)} placeholder="Source path: outputs/T013_..." />
        {operation !== 'trash' && <Input value={destination} onChange={(e) => setDestination(e.target.value)} placeholder="Destination path: outputs/T012_..." />}
        <Button loading={working} onClick={() => void propose()} disabled={!source.trim() || (operation !== 'trash' && !destination.trim())}>Preview changes</Button>
      </Space.Compact></>}
    {!previewOnly && error && <p style={{ color: '#b91c1c' }}>{error}</p>}
    {!visible.length && history && <p>No file changes recorded</p>}
    {!previewOnly && visible.map((item) => <div key={item.operation_id} style={{ borderBottom: '1px solid #f1f5f9', padding: '7px 0' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <Tag>{statuses[item.status] || item.status}</Tag><span title={label(item)} style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{label(item)}</span>
        <Button size="small" onClick={() => setPreview(item)}>Details</Button>
        {item.status === 'pending' && <Button size="small" disabled={working || busy} onClick={() => void perform(item, 'reject')}>Cancel</Button>}
        {['queued', 'running'].includes(item.status) && <Button size="small" disabled={working} onClick={() => void perform(item, 'stop')}>Stop</Button>}
        {item.managed_change && ['partial', 'stopped', 'failed'].includes(item.status) && <Button size="small" disabled={working} onClick={() => void perform(item, 'resume')}>Continue</Button>}
        {!item.undone_by && item.result?.recoverable && !['queued', 'running', 'restored'].includes(item.status) && <Button data-bio-help="canvas.restore" size="small" disabled={working} onClick={() => item.managed_change ? void perform(item, 'undo') : Modal.confirm({ title: item.task_recycle ? "Restore this task and all results?" : "Restore the original files?", content: "New files at the destination will not be overwritten.", onOk: () => perform(item, 'restore') })}>{item.managed_change ? "Undo / restore" : "Restore"}</Button>}
        {onContinue && ['succeeded', 'partial', 'stopped'].includes(item.status) && <Button size="small" disabled={busy} onClick={() => onContinue(`Please read the receipt for file operation ${item.operation_id} and answer my previous request. Do not repeat the file operation.`)}>Review receipt</Button>}
      </div>
      {item.origin === 'external' && <div style={{ color: '#64748b' }}>Observed outside File Service · actor unknown · no automatic backup</div>}
      {item.backup && <div style={{ color: '#64748b' }}>Previous content retained · available through Undo / restore</div>}
      {item.progress && <div style={{ color: '#64748b', marginTop: 3 }}>{item.progress.completed} / {item.progress.total} entries recorded · {(item.progress.bytes / 1024 / 1024).toFixed(1)} MB</div>}
      {item.error && <div style={{ color: '#b45309', overflowWrap: 'anywhere' }}>{item.error}</div>}
    </div>)}
    {history && <Space style={{ marginTop: 8 }}><Button size="small" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button><span>{page + 1}</span><Button size="small" disabled={items.length < 20} onClick={() => setPage(page + 1)}>Next</Button></Space>}
    <Modal open={!!preview} width={860} title={preview?.task_recycle ? "Move task and all results to trash" : preview?.operation === 'trash' ? "Move to trash" : preview?.merge_preview ? "Task and result merge details" : "File change details"} onCancel={closePreview} footer={preview?.status === 'pending' ? <Space><Button onClick={() => void perform(preview, 'reject')}>Cancel operation</Button><Button danger data-bio-help="canvas.approveFiles" type="primary" loading={working} disabled={!!preview.expires_at && preview.expires_at * 1000 <= Date.now()} onClick={() => void perform(preview, 'approve')}>{preview.operation === 'trash' ? "Confirm move to trash" : preview.merge_preview ? "Confirm task and file changes" : "Confirm file changes"}</Button></Space> : null}>
      {preview && <><p style={{ overflowWrap: 'anywhere' }}>{label(preview)}</p><p>{statuses[preview.status] || preview.status} · {preview.operation_id}</p>
        {preview.task_recycle ? <p><b>{preview.task_recycle.task_no} · {preview.task_recycle.title}</b>: Approval moves the entire task, all results, and all versions in this folder to trash, not just the files. Restore from Task trash or File history.</p> : preview.operation === 'trash' ? <p>Approval moves the selected files{preview.remove_directory ? "and folder" : ''}to trash, without permanent deletion. Restore from File history without overwriting new files. Other tasks and execution records are retained.</p> : preview.merge_preview ? <>
          <p><b>{preview.merge_preview.source_task_no} → {preview.merge_preview.target_task_no}</b> · {preview.merge_preview.reason}</p>
          <p>Total: {preview.item_count}  files;{preview.merge_preview.conflict_count}  name conflicts will keep both copies;{preview.merge_preview.affected_task_count}  downstream tasks may need updated inputs.</p>
          <p>Approval merges output folders, moves source task history into the primary task, and removes the source folder. Analysis is not rerun. Execution and acceptance records are preserved; the combined objective still needs review. Undo will not overwrite later changes.</p>
          <p style={{ color: '#b45309' }}>Paths inside reports, scripts, RDS objects, and other files are not rewritten automatically. Renamed conflicts are listed below. Check references after merging.</p>
        </> : preview.authority === 'mapcore' ? <p>The selected path and its contents are moved together. Registered artifact locations are updated only after filesystem verification. Historical execution records are preserved. Restore never overwrites newer files.</p> : preview.managed_change && <p>Total: {preview.item_count}  files; preserve {preview.skipped_count || 0}  control files / hidden folders. Task identity, completion status, and user acceptance stay unchanged. Only listed files are moved; the source folder and task control files remain. Restore will not overwrite later changes.</p>}
        {preview.content_preview !== undefined && <pre style={{ whiteSpace: 'pre-wrap' }}>{preview.content_preview}</pre>}
        <div style={{ maxHeight: 320, overflow: 'auto' }}>{preview.items?.map((item) => <div key={item.source} style={{ borderBottom: '1px solid #eee', padding: 5, overflowWrap: 'anywhere' }}>{item.source}<br />→ {item.destination} {item.phase === 'done' ? '✓' : ''}</div>)}</div>
        {preview.items && <Space style={{ marginTop: 8 }}><Button size="small" onClick={() => void previewPage(0)}>First page</Button><Button size="small" disabled={preview.next_offset === undefined} onClick={() => void previewPage(preview.next_offset || 0)}>Next</Button></Space>}
        {preview.error && <p style={{ color: '#b91c1c' }}>{preview.error}</p>}</>}
    </Modal>
  </div>;
}
