import React, { useState } from 'react';
import { Button } from 'antd';
import type { ExecutionSessionAction } from '../BioLabTypes';
import { recoveryHint, taskCardState, taskFailureReason, taskPlanSteps, taskResultSummary } from '../TaskCardPresentation';
import TaskText from './TaskText';
import TaskPlanResources from './TaskPlanResources';
import CompactPathList from './CompactPathList';

/** A revision proposal is a pending Task Plan, not a result or a separate schema. */
export function TaskPlanPreview({ action }: { action: ExecutionSessionAction }) {
  return <div style={{ display: 'grid', gap: 12, minWidth: 0, overflowWrap: 'anywhere' }}>
    <div><strong>Task name</strong><div>{action.title}</div></div>
    <TaskPhaseContent action={action} />
  </div>;
}

/** Same evidence/state rules for the small canvas card and the full task detail. */
export default function TaskPhaseContent({ action, section, compact = false, onShowToolCalls, apiBaseUrl, projectPath, onOpenInput }: {
  action: ExecutionSessionAction; section?: 'plan' | 'summary'; compact?: boolean; onShowToolCalls?: () => void;
  apiBaseUrl?: string; projectPath?: string;
  onOpenInput?: (path: string) => void;
}) {
  const state = taskCardState(action);
  const showPlan = section === 'plan' || (!section && state.phase !== 'after');
  const showInputs = section === 'plan' || (!section && state.phase === 'before');
  const steps = taskPlanSteps(action);
  const next = !compact && recoveryHint(action);
  const inputs = Array.from(new Set((action.inputs || []).map(path => String(path || '').trim()).filter(Boolean)));
  const expectedOutputs = Array.from(new Set((action.expected_outputs || []).map(path => String(path || '').trim()).filter(Boolean)));
  const [expanded, setExpanded] = useState(false);
  const text = (value: string) => compact
    ? <div title={value} style={{ display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden', overflowWrap: 'anywhere' }}>{value}</div>
    : <TaskText text={value} limit={360} />;
  return <div data-task-content={state.phase} style={{ display: 'grid', gap: compact ? 6 : 10, minWidth: 0, color: '#334155', lineHeight: 1.5 }}>
    {!section && state.phase === 'during' && <div data-testid="task-current-status"><strong>Current status</strong><div>{state.label}</div></div>}
    {showPlan && <div>
      <span data-bio-help="canvas.plan"><strong>Task plan</strong></span>
      {compact ? text(steps[0] || '') : <>
        <ol style={{ paddingLeft: 20, margin: '6px 0 0', display: 'grid', gap: 6 }}>
          {(expanded ? steps : steps.slice(0, 3)).map((step, i) => <li key={i}><TaskText text={step} limit={220} /></li>)}
        </ol>
        {steps.length > 3 && <Button type="link" size="small" className="nodrag nopan"
          style={{ paddingInline: 0, marginTop: 6 }} aria-expanded={expanded}
          onClick={event => { event.stopPropagation(); setExpanded(value => !value); }}>
          {expanded ? 'Show fewer steps' : `Show all ${steps.length} steps`}
        </Button>}
      </>}
    </div>}
    {showInputs && <div data-testid="task-plan-inputs" className="nodrag nopan"
      style={{ minWidth: 0 }} onClick={event => event.stopPropagation()}>
      <span data-bio-help="canvas.inputs"><strong>Input</strong></span>
      {!inputs.length ? <div style={{ color: '#64748b' }}>No inputs specified.</div> : compact ? <details>
        <summary style={{ cursor: 'pointer' }}>{inputs.length} {inputs.length === 1 ? 'source' : 'sources'}</summary>
        <div className="nowheel" style={{ maxHeight: 180, overflowY: 'auto', overflowWrap: 'anywhere' }}>
          <CompactPathList paths={inputs} onOpenPath={onOpenInput} apiBaseUrl={apiBaseUrl} projectPath={projectPath} />
        </div>
      </details> : <div><CompactPathList paths={inputs} onOpenPath={onOpenInput} apiBaseUrl={apiBaseUrl} projectPath={projectPath} /></div>}
    </div>}
    {showInputs && <div data-testid="task-plan-expected-outputs" className="nodrag nopan"
      style={{ minWidth: 0 }} onClick={event => event.stopPropagation()}>
      <span data-bio-help="canvas.expected"><strong>Expected Output</strong></span>
      {!expectedOutputs.length ? <div style={{ color: '#64748b' }}>No expected outputs recorded.</div> : compact ? <details>
        <summary style={{ cursor: 'pointer' }}>{expectedOutputs.length} planned {expectedOutputs.length === 1 ? 'output' : 'outputs'}</summary>
        <div className="nowheel" style={{ maxHeight: 180, overflowY: 'auto', overflowWrap: 'anywhere' }}>
          <CompactPathList paths={expectedOutputs} />
        </div>
      </details> : <CompactPathList paths={expectedOutputs} />}
    </div>}
    {showPlan && <TaskPlanResources action={action} compact={compact}
      apiBaseUrl={apiBaseUrl} projectPath={projectPath} />}
    {section !== 'summary' && !compact && action.execution_semantics && <details data-testid="task-execution-semantics" className="nodrag nopan"
      onClick={event => event.stopPropagation()}>
      <summary data-bio-help="canvas.contract">Execution contract · requirements and assumptions</summary>
      <strong>Explicit requirements</strong>
      <ul>{action.execution_semantics.requirements.map((r, i) => <li key={i}>{r.text}
        {r.source_quote && <small style={{ display: 'block', color: '#64748b' }}>Source: {r.source_quote}</small>}</li>)}</ul>
      <strong>Unverified assumptions</strong>
      <ul>{action.execution_semantics.assumptions.map((r, i) => <li key={i}>{r.text}{r.check ? ` — ${r.check}` : ''}</li>)}</ul>
      <small>Implementation adjustments: {action.execution_semantics.allowed_adjustments.join(', ') || 'None specified'}.
        Scientific scope changes still require authorization.</small>
      {!!action.evidence_sources?.length && <div>{action.evidence_sources.length} evidence references; observed tool results are not independent scientific validation.</div>}
    </details>}
    {section !== 'plan' && state.phase === 'after' && <div>
      <strong>Summary</strong>
      {text(action.status === 'completed' ? taskResultSummary(action) : taskFailureReason(action))}
      {next && <div style={{ marginTop: 8, color: '#805018' }}><strong>Next step: </strong>{next}</div>}
    </div>}
    {!section && state.phase === 'after' && onShowToolCalls && <Button data-bio-help="canvas.tools" type="link" size="small" className="nodrag nopan"
      style={{ padding: 0, justifySelf: 'start', height: 'auto' }} onClick={event => { event.stopPropagation(); onShowToolCalls(); }}>View Tool Calls</Button>}
  </div>;
}
