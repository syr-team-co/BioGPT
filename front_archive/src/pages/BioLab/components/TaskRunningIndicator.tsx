import React from 'react';
import type { ExecutionSessionAction } from '../BioLabTypes';
import { taskPauseLabel } from '../TaskLifecycleUtils';

interface Props {
  action: Pick<ExecutionSessionAction, 'status' | 'pause_state' | 'pause_requested'>;
  compact?: boolean;
}

/** Visual feedback only: never blocks card inspection, Pause, or canvas gestures. */
export default function TaskRunningIndicator({ action, compact = false }: Props) {
  const status = String(action.status || '').trim().toLowerCase();
  const pause = taskPauseLabel({ ...action, status });
  if (!['running', 'reviewing'].includes(status) || pause === 'Paused') return null;
  const label = pause || 'Running';

  return (
    <div className={`task-card-running-indicator${compact ? ' is-compact' : ''}`}
      role="status" aria-label={label} style={{ pointerEvents: 'none' }}>
      <svg className="task-card-running-ring" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
        <circle className="task-card-running-track" cx="32" cy="32" r="27" />
        <g className="task-card-running-arc">
          <path d="M 32 5 A 27 27 0 0 1 59 32" />
          <circle cx="59" cy="32" r="3" className="task-card-running-tip" />
          {/* SVG owns the rotation, independently of canvas transforms and CSS animation overrides. */}
          <animateTransform attributeName="transform" type="rotate" from="0 32 32" to="360 32 32"
            dur="1s" repeatCount="indefinite" />
        </g>
      </svg>
      <span className="task-card-running-label" aria-hidden="true">{label}</span>
    </div>
  );
}
