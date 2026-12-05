import React from 'react';
import { taskChangeView, planDiffFieldLabel, type TaskChangeAssessment } from '../TaskRevisionUtils';
import TaskText from './TaskText';

const display = (value: unknown) => value == null ? "None" : typeof value === 'string' ? value : JSON.stringify(value, null, 2);

export default function TaskChangeSummary({ assessment, diff }: { assessment: TaskChangeAssessment; diff?: any }) {
  const view = taskChangeView(assessment);
  const scoped = assessment.scope_kind === 'current_work' || diff?.kind === 'current_work_scope';
  return <div style={{ display: 'grid', gap: 8, fontSize: 13, color: '#475569' }}>
    <div><strong>Change summary</strong><TaskText text={view.summary} limit={300} /></div>
    {scoped ? <div>This plan covers this round only. Existing results remain unless an explicit file change is approved.</div>
      : view.strategy === 'Rebuild from scratch' ? <div style={{ color: '#b45309' }}><strong>Execution strategy:</strong> {view.strategy}</div>
      : <details><summary style={{ cursor: 'pointer' }}>Execution strategy</summary>{view.strategy}</details>}
    {!scoped && diff && <details><summary style={{ cursor: 'pointer' }}>View plan changes ({diff.fields?.length || 0}  items)</summary>
      <p style={{ fontSize: 12 }}>Computed plan differences, not evidence of execution. Removing expected outputs does not delete historical files.</p>
      {diff.unavailable ? <p>{diff.note}</p> : (diff.fields || []).map((row: any) => <details key={row.field} style={{ margin: '6px 0' }}>
        <summary>{planDiffFieldLabel(row.field)}{Array.isArray(row.added) ? ` · Added ${row.added.length}; removed ${row.removed?.length || 0}` : " · Modified"}</summary>
        <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 260, overflow: 'auto' }}>
          <strong>Previous plan</strong><div>{display(row.before)}</div>
          <strong>New plan</strong><div>{display(row.after)}</div>
        </div>
      </details>)}
    </details>}
  </div>;
}
