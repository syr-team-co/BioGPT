import React, { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Input, Modal, Spin } from 'antd';

const lines = (text: string) => text.split('\n').map(s => s.trim()).filter(Boolean);

export default function TaskPlanEditor({ open, load, save, close }: {
  open: boolean; load: () => Promise<any>; save: (value: any) => Promise<void>; close: () => void;
}) {
  const [context, setContext] = useState<any>(null);
  const [title, setTitle] = useState('');
  const [steps, setSteps] = useState('');
  const [inputs, setInputs] = useState('');
  const [expectedOutputs, setExpectedOutputs] = useState('');
  const [skills, setSkills] = useState('');
  const [directory, setDirectory] = useState('');
  const [replace, setReplace] = useState('');
  const [remove, setRemove] = useState('');
  const [requirements, setRequirements] = useState('');
  const [assumptions, setAssumptions] = useState('');
  const [adjustments, setAdjustments] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open) return;
    let disposed = false;
    setContext(null); setError('');
    void load().then(value => {
      if (disposed) return;
      const plan = value.pending_proposal?.plan || value.plan;
      const publication = value.pending_proposal?.publication || value.publication || {};
      setContext(value); setTitle(plan.title); setSteps((plan.specialist_plan || []).join('\n'));
      setInputs((plan.inputs || []).join('\n'));
      setExpectedOutputs((plan.expected_outputs || []).join('\n'));
      setSkills((plan.planned_skills || []).map((s: any) => s.location || s.skill_id || '').filter(Boolean).join('\n'));
      setDirectory(publication.directory || ''); setReplace((publication.replace || []).join('\n'));
      setRemove((publication.remove || []).join('\n'));
      setRequirements((plan.execution_semantics?.requirements || []).map((r: any) => r.text).join('\n'));
      setAssumptions((plan.execution_semantics?.assumptions || []).map((r: any) => r.text).join('\n'));
      setAdjustments(plan.execution_semantics?.allowed_adjustments || []);
    }).catch(e => { if (!disposed) setError(String(e)); });
    return () => { disposed = true; };
  }, [open]);
  const submit = async () => {
    setBusy(true); setError('');
    try {
      const previous = context.pending_proposal?.plan || context.plan;
      const plannedSkills = lines(skills).map(location => ({location,
        reason: (previous.planned_skills || []).find((s: any) => s.location === location)?.reason || ''}));
      const semantics = previous.execution_semantics ? {
        ...previous.execution_semantics,
        // Saving an unrelated edit must not strip a planner's quote or split
        // its multiline paraphrase into falsely human-authored requirements.
        requirements: requirements === (previous.execution_semantics.requirements || []).map((r: any) => r.text).join('\n')
          ? previous.execution_semantics.requirements || [] : lines(requirements).map(text =>
          (previous.execution_semantics.requirements || []).find((r: any) => r.text === text) || { text }),
        advisory_steps: lines(steps),
        assumptions: lines(assumptions).map(text =>
          (previous.execution_semantics.assumptions || []).find((r: any) => r.text === text) || { text }),
        allowed_adjustments: adjustments,
      } : null;
      await save({ expected_action_version: context.expected_action_version, expected_proposal_id: context.proposal_id,
        proposal: { plan: { title: title.trim(), specialist_plan: lines(steps), inputs: lines(inputs),
          expected_outputs: lines(expectedOutputs),
          planned_skills: plannedSkills, code_provenance: previous.code_provenance || {mode: 'self_written', references: []},
          ...(semantics ? { execution_semantics: semantics } : {}),
          ...(Array.isArray(previous.evidence_sources) ? { evidence_sources: previous.evidence_sources } : {}) },
          publication: { directory: directory.trim(), replace: lines(replace), remove: lines(remove) } } });
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  };
  const currentPlan = context?.pending_proposal?.plan || context?.plan;
  return <Modal title="Edit task plan" open={open} onCancel={close} maskClosable={!busy} footer={[
    <Button key="cancel" onClick={close} disabled={busy}>Cancel</Button>,
    <Button data-bio-help="canvas.savePlan" key="save" type="primary" loading={busy} disabled={!context || !title.trim() || !lines(steps).length}
      onClick={() => void submit()}>Save plan</Button>,
  ]}>
    <p>Edit this round's work only. Saving does not start execution or change existing results.</p>
    {!context && !error && <Spin />}
    {error && <Alert type="error" message={error} showIcon />}
    {context && <div style={{ display: 'grid', gap: 12 }}>
      <label>Task name<Input data-bio-help="canvas.name" value={title} onChange={e => setTitle(e.target.value)} /></label>
      <label>This round's plan<Input.TextArea data-bio-help="canvas.steps" rows={6} value={steps} onChange={e => setSteps(e.target.value)} placeholder="One step per line" /></label>
      <label>Skills<Input.TextArea data-bio-help="canvas.skills" rows={2} value={skills} onChange={e => setSkills(e.target.value)} placeholder="Skill locations, one per line (optional)" /></label>
      <label>Input paths<Input.TextArea data-bio-help="canvas.inputPaths" rows={3} value={inputs} onChange={e => setInputs(e.target.value)}
        placeholder="One exact file/folder path per line, e.g. outputs/T024_.../objects/result.rds" />
        <small>Use project paths, not task descriptions. These paths determine dependency links.</small></label>
      <label>Expected output paths<Input.TextArea data-bio-help="canvas.expected" rows={3} value={expectedOutputs} onChange={e => setExpectedOutputs(e.target.value)}
        placeholder="Main files/folders relative to the task results folder, e.g. report.md or tables/summary.csv" />
        <small>Planned deliverables, not files already generated. Leave empty if not recorded.</small></label>
      {currentPlan?.execution_semantics && <details>
        <summary data-bio-help="canvas.contract">Execution contract · explicit requirements and assumptions</summary>
        <p>Requirements are instructions, not verified scientific facts. Saving changes the Plan only; Run approval is still required.</p>
        <label>Explicit requirements<Input.TextArea data-bio-help="canvas.requirements" rows={3} value={requirements}
          onChange={e => setRequirements(e.target.value)} placeholder="One explicit requirement per line" /></label>
        <label>Assumptions to check<Input.TextArea data-bio-help="canvas.assumptions" rows={3} value={assumptions}
          onChange={e => setAssumptions(e.target.value)} placeholder="Unverified until supported by evidence" /></label>
        <label>Permitted implementation adjustments<Checkbox.Group value={adjustments}
          onChange={values => setAdjustments(values.map(String))}
          options={[{ label: 'Equivalent implementation', value: 'implementation' },
            { label: 'Environment setup', value: 'environment_setup' }, { label: 'Presentation', value: 'presentation' }]} /></label>
        <p>Sample populations, endpoints, units and scientific models are not silently changeable under these permissions.</p>
        {!!currentPlan?.evidence_sources?.length && <small>{currentPlan.evidence_sources.length} evidence references preserved. Sources are checked by the server.</small>}
      </details>}
      <details><summary data-bio-help="canvas.placement">Result placement and file changes (optional)</summary>
        <label>Subfolder<Input data-bio-help="canvas.folder" value={directory} onChange={e => setDirectory(e.target.value)} placeholder="Empty means the task folder" /></label>
        <label>Replace files<Input.TextArea data-bio-help="canvas.replace" value={replace} onChange={e => setReplace(e.target.value)} placeholder="Exact paths relative to the task folder, one per line" /></label>
        <label>Remove files<Input.TextArea data-bio-help="canvas.removeFiles" value={remove} onChange={e => setRemove(e.target.value)} placeholder="Exact paths relative to the task folder, one per line" /></label>
        <p>Existing files are backed up. Removing text from the plan does not delete files.</p>
      </details>
    </div>}
  </Modal>;
}
