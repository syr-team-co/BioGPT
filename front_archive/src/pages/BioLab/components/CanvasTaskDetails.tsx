import React, { useEffect, useState } from 'react';
import { Button } from 'antd';
import type { PlanGraphNodeLike } from './PlanGraph';
import type { TaskCardCommand } from './TaskRunToolbar';

/** A canvas snapshot is never a plan to edit, approve or resume. */
export default function CanvasTaskDetails({ node, folder, base, pinned, command, render }: {
  node: PlanGraphNodeLike; folder?: string; base?: string; pinned: boolean;
  command?: TaskCardCommand; render: (node: any) => React.ReactNode;
}) {
  const load = node.card_revision != null && node.authority === 'mapcore';
  const [retry, setRetry] = useState(0);
  const [detail, setDetail] = useState<any>(null);
  const [error, setError] = useState('');
  const key = JSON.stringify([base, folder, node.project_id, node.id, node.card_revision, node.execution_run_id,
    node.action_status, node.action_version, node.control_version]);
  useEffect(() => {
    if (!load || !pinned || !folder) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    let active = true;
    setError('');
    const query = new URLSearchParams({ folder, view: 'card', action_id: node.id });
    fetch(`${base || ''}/api/biolab/project-flow/plan?${query}`, { signal: controller.signal })
      .then(response => response.json()).then(({ data }) => {
        if (!active) return;
        if (data?.id !== node.id || data.project_id !== node.project_id || data.card_revision !== node.card_revision
            || data.execution_run_id !== node.execution_run_id || data.action_status !== node.action_status
            || data.action_version !== node.action_version || data.control_version !== node.control_version) {
          setError('This task changed. Refresh the workspace before continuing.');
          return;
        }
        setDetail({ key, data });
      }).catch(() => { if (active) setError('Could not load task details. No action was sent.'); })
      .finally(() => window.clearTimeout(timer));
    return () => { active = false; window.clearTimeout(timer); controller.abort(); };
  }, [load, pinned, key, retry]);
  if (!pinned) return <div style={{ overflowWrap: 'anywhere', lineHeight: 1.55 }}>
    <strong>{node.task_no} · {node.label}</strong>
    <div>{node.selected_worker_name} · {node.inputs?.length || 0} inputs</div>
    <p style={{ whiteSpace: 'pre-wrap', margin: '6px 0 0' }}>{String(node.summary || node.instruction || node.objective || '').slice(0, 480)}</p>
  </div>;
  if (load && detail?.key !== key) return error
    ? <div role="alert">{error} <Button size="small" onClick={() => setRetry(n => n + 1)}>Retry</Button></div>
    : <div role="status">Loading task details…</div>;
  const full = load ? { ...detail.data, activity: node.activity } : node;
  return <>{render({ ...full, task_card_command: command, task_detail_panel: true })}</>;
}
