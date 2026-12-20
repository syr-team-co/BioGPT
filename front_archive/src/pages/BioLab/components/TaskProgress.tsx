import React, { useEffect, useState } from 'react';
import type { ExecutionSessionAction } from '../BioLabTypes';
import { taskActivityCalls, taskCardState } from '../TaskCardPresentation';
import { taskPauseLabel } from '../TaskLifecycleUtils';

const names: Record<string, string> = {
  inspect_files: 'Reading files', read_file: 'Reading a file', list_dir: 'Inspecting files',
  query_project_map: 'Checking project data', figure_sources: 'Locating figure sources',
  write_and_run: 'Running a script', run_shell: 'Running a command', write_file: 'Writing a file',
  view_image: 'Opening images', check_outputs: 'Checking files', finish_task: 'Checking delivery',
};

export function progressLabel(action: ExecutionSessionAction) {
  if (['confirmed', 'queued_resources', 'queued'].includes(action.status)) return 'Waiting for a runtime slot';
  if (action.status === 'stopping') return 'Waiting for a safe stop';
  if (action.status === 'interrupted' || action.status === 'cancelled') return 'Inspect saved progress before resuming';
  if (taskPauseLabel(action) === 'Paused') return 'Progress saved';
  if (taskPauseLabel(action) === 'Pausing') return 'Waiting for a safe pause';
  if (action.status === 'reviewing') return 'Checking delivery';
  const { latest } = taskActivityCalls(action);
  if (!latest) return 'Waiting for first tool call';
  const stage = latest.status === 'running' ? names[latest.tool] || 'Running a tool'
    : latest.status === 'failed' || (latest.exit_code != null && latest.exit_code !== 0)
      ? 'Last tool failed' : 'Last tool completed';
  return stage + (latest.sequence > 0 ? ' · #' + latest.sequence : '');
}

/** Wall time since this Run started (includes pauses), never an ETA or % complete. */
function Elapsed({ start }: { start: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = () => { if (!document.hidden) setNow(Date.now()); };
    const timer = window.setInterval(tick, 1000);
    document.addEventListener('visibilitychange', tick);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick); };
  }, []);
  if (start > now) return null;
  const seconds = Math.floor((now - start) / 1000);
  return <span title="Elapsed since Run start, including pauses" style={{ fontVariantNumeric: 'tabular-nums' }}>
    {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}
  </span>;
}

export default function TaskProgress({ action, onTools, mini = false }: {
  action: ExecutionSessionAction; onTools?: () => void; mini?: boolean;
}) {
  if (taskCardState(action).phase !== 'during') return null;
  const start = Date.parse(action.started_at || '');
  const timed = Number.isFinite(start) && ['running', 'reviewing', 'stopping', 'paused'].includes(action.status);
  return <div className="task-progress" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'baseline',
    columnGap: 6, color: '#355775', fontSize: mini ? 11 : 12, lineHeight: 1.5 }}>
    <span role="status">{progressLabel(action)}</span>
    {timed && <Elapsed start={start} />}
    {!mini && onTools && <button type="button" className="nodrag nopan" data-bio-help="canvas.tools"
      style={{ padding: 0, background: 'none', border: 0, color: '#215cc0', cursor: 'pointer', font: 'inherit' }}
      onClick={event => { event.stopPropagation(); onTools(); }}>Tool Calls</button>}
  </div>;
}
