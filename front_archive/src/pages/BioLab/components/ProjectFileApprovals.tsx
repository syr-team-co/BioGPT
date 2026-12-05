import React, { useCallback, useEffect, useState } from 'react';
import { Button, Modal, message } from 'antd';

type FileOperation = {
  operation_id: string; operation: string; path: string; destination?: string;
  status: string; expires_at?: number; backup_path?: string; error?: string;
  content_preview?: string;
  revision?: number; plan_hash?: string;
  result?: { recoverable?: boolean };
};

export default function ProjectFileApprovals({ api, project, scope, busy, revision, onContinue }: {
  api: string; project: string; scope: string; busy: boolean; revision: string;
  onContinue: (text: string) => void;
}) {
  const [items, setItems] = useState<FileOperation[]>([]);
  const [working, setWorking] = useState(false);
  const params = new URLSearchParams({ project_path: project, scope_key: scope }).toString();
  const load = useCallback(async (signal?: AbortSignal) => {
    const response = await fetch(`${api}/api/worker/chat/file-operations?${params}`, { signal });
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.msg || "Unable to load file operation status");
    setItems(payload.data || []);
  }, [api, params]);

  useEffect(() => {
    const controller = new AbortController();
    setItems([]);
    if (project && scope && !busy) void load(controller.signal).catch(() => {});
    return () => controller.abort();
  }, [load, project, scope, busy, revision]);

  const decide = async (item: FileOperation, decision: 'approve' | 'reject' | 'restore') => {
    setWorking(true);
    try {
      const response = await fetch(`${api}/api/worker/chat/file-operations/${encodeURIComponent(item.operation_id)}/${decision === 'restore' ? 'restore' : 'decision'}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_path: project, scope_key: scope, decision,
          expected_revision: item.revision, plan_hash: item.plan_hash }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200 || !payload.data?.ok) throw new Error(payload.msg || payload.data?.error || "Operation incomplete");
      await load();
      window.dispatchEvent(new CustomEvent('task-bundle-updated'));
      if (decision === 'approve') {
        message.success(payload.data.status === 'queued' ? 'File change approved and queued' : "File operation completed");
        onContinue(`File operation ${item.operation_id} has been approved. Read its actual receipt and continue the previous request; do not repeat this file operation.`);
      } else message.success(decision === 'restore' ? "Original files restored" : "File operation cancelled");
    } catch (e) { message.error(e instanceof Error ? e.message : String(e)); void load().catch(() => {}); }
    finally { setWorking(false); }
  };

  const pending = items.filter((item) => item.status === 'pending' && (!item.expires_at || item.expires_at * 1000 > Date.now()));
  const recoverable = items.filter((item) => item.status === 'succeeded' && item.result?.recoverable);
  if (!pending.length && !recoverable.length) return null;
  const label = (item: FileOperation) => `${({ write: "Overwrite file", copy: "Copy and overwrite", move: "Move", trash: "Move to trash" } as Record<string, string>)[item.operation] || item.operation}: ${item.path}${item.destination ? ` → ${item.destination}` : ''}`;
  return <div style={{ fontSize: 12, borderTop: '1px solid #e2e8f0', paddingTop: 6 }}>
    {pending.map((item) => <div key={item.operation_id} style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
      <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={label(item)}>{label(item)}</span>
      <Button size="small" disabled={busy || working} onClick={() => Modal.confirm({
        title: "Confirm file operation", content: <><p style={{ overflowWrap: 'anywhere' }}>{label(item)}</p><p>Only this operation will run. Overwritten files are backed up; deleted files go to trash. A task folder includes original results and historical versions.</p>
          {item.content_preview !== undefined ? <details open><summary>New content preview (first 1,200 characters)</summary><pre style={{ whiteSpace: 'pre-wrap', maxHeight: 180, overflow: 'auto' }}>{item.content_preview}</pre></details> : null}</>,
        okText: "Confirm operation", cancelText: "Not now", okButtonProps: { danger: true },
        onOk: () => decide(item, 'approve'),
      })}>Review and confirm</Button>
      <Button size="small" disabled={busy || working} onClick={() => void decide(item, 'reject')}>Cancel</Button>
    </div>)}
    {recoverable.length > 0 ? <details><summary>File operation backups ({recoverable.length})</summary>
      {recoverable.map((item) => <div key={item.operation_id} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <span style={{ flex: 1, overflowWrap: 'anywhere' }}>{item.path}</span>
        <Button size="small" disabled={busy || working} onClick={() => void decide(item, 'restore')}>Restore</Button>
      </div>)}
    </details> : null}
  </div>;
}
