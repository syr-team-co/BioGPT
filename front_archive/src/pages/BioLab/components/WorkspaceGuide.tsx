import React, { useEffect, useState } from 'react';
import { Button, Drawer, Switch } from 'antd';
import { CloseOutlined } from '@ant-design/icons';
import type { StrategyPlan } from '../BioLabTypes';

const preference = 'biogpt.workspace.guide.v1';
function guidedMode() {
  try { return localStorage.getItem(preference) !== 'compact'; } catch { return true; }
}

const steps = [
  { title: 'Review a plan', states: ['awaiting_confirmation'],
    help: 'Check the inputs, reference and expected files. Edit the plan if needed. Only Run starts the work.' },
  { title: 'Check progress', states: ['confirmed', 'queued', 'queued_resources', 'running', 'reviewing', 'stopping'],
    help: 'Open Tool Calls to see recorded activity. Pause keeps progress. Cancel run discards work from this attempt.' },
  { title: 'Continue a pause', states: ['paused'],
    help: 'Continue picks up the same Run. Use Cancel run only if you want to discard this attempt.' },
  { title: 'Inspect an interruption', states: ['interrupted'],
    help: 'Review files and the last Tool Call. Resume starts a new Run from the checkpoint immediately.' },
  { title: 'Resolve a problem', states: ['needs_attention', 'failed'],
    help: 'Read the reason and open Tool Calls. Check saved outputs before deciding whether to retry.' },
  { title: 'Explore results', states: ['completed'],
    help: 'Select View results to preview a file. Use Update to request changes or Studio to work on a separate copy.' },
];

export default function WorkspaceGuide({ project, plan, showTeam }: {
  project: string; plan?: StrategyPlan | null; showTeam: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [guided, setGuided] = useState(guidedMode);
  useEffect(() => {
    const show = () => setOpen(true);
    window.addEventListener('biogpt:workspace-guide', show);
    return () => window.removeEventListener('biogpt:workspace-guide', show);
  }, []);
  const toggleHints = (value: boolean) => {
    setGuided(value);
    try { localStorage.setItem(preference, value ? 'guided' : 'compact'); } catch { /* session only */ }
  };
  const groups = open ? steps.map(step => ({ ...step, node: plan?.nodes.slice().reverse()
    .find(item => step.states.includes(item.action_status || item.status || '')) })).filter(g => g.node) : [];
  return <>
    <Drawer title="Workspace guide" width="min(380px, 100vw)" open={open} onClose={() => setOpen(false)}>
      <div className="workspace-guide-steps">
        <p>Select a shortcut to inspect a task. Nothing will be started or changed.</p>
        <button type="button" onClick={() => { setOpen(false); showTeam(); }}>
          <strong>Plan with a Specialist</strong>
          <span>Choose a Specialist in Team or in the message bar, then ask for a plan using your data.</span>
        </button>
        {groups.map(({ node, title, help }) => node && <button key={title} type="button" onClick={() => {
          setOpen(false);
          window.dispatchEvent(new CustomEvent('biogpt:focus-task', { detail: { project, id: node.id, open: true } }));
        }}>
          <strong>{title} · {node.task_no || node.label}</strong><span>{help}</span>
        </button>)}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 10 }}>
          <label htmlFor="bio-guide-mode">Show canvas hints</label>
          <Switch id="bio-guide-mode" size="small" checked={guided} onChange={toggleHints} />
        </div>
      </div>
    </Drawer>
    {guided && <div className="workspace-guide">
      <small>{plan?.nodes.length ? 'Click to trace · Double-click for details · Drag to move'
        : 'Choose a Specialist, then ask for a plan'}</small>
      <Button type="text" size="small" aria-label="Dismiss canvas hints" icon={<CloseOutlined />}
        onClick={() => toggleHints(false)} />
    </div>}
  </>;
}
