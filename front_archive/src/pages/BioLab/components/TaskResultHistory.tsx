import React, { useEffect, useRef, useState } from 'react';
import { Button, Spin } from 'antd';
import { TASK_FILES_API } from '../../../apis/taskFiles';
import TaskRunReferences from './TaskRunReferences';

// One bounded page per selected result; no full task history or model request.
export default function TaskResultHistory({ apiBaseUrl, projectPath, actionId, runId }: {
  apiBaseUrl: string; projectPath: string; actionId: string; runId: string;
}) {
  const [pages, setPages] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [references, setReferences] = useState<any[]>([]);
  const [skills, setSkills] = useState<any[]>([]);
  const inFlight = useRef(false);
  const generation = useRef(0);
  useEffect(() => { generation.current++; setPages([]); setReferences([]); setSkills([]); setError(''); setBusy(false); inFlight.current = false;
    if (runId && projectPath) void load();
    return () => { generation.current++; }; }, [projectPath, actionId, runId]);
  const load = async (offset = 0) => {
    if (inFlight.current) return;
    const token = generation.current;
    inFlight.current = true; setBusy(true); setError('');
    try {
      const query = new URLSearchParams({project_path: projectPath, run_id: runId, offset: String(offset), limit: '20'});
      const response = await fetch(`${apiBaseUrl}${TASK_FILES_API}/${encodeURIComponent(actionId)}/unit?${query}`);
      const result = await response.json();
      if (!response.ok || result.code !== 200) throw new Error(result.msg || 'Unable to read result history');
      const page = result.data?.results;
      const { references = [], skills = [] } = result.data?.run || {};
      if (!Array.isArray(page?.file_changes) || page.file_changes.some((change: any) =>
        !change || (change.file_changes != null && !Array.isArray(change.file_changes))) ||
        !Array.isArray(references) || !Array.isArray(skills)) {
        throw new Error('Incomplete result history. Your files are unchanged.');
      }
      if (token === generation.current) {
        setPages(old => offset ? [...old, page] : [page]);
        setReferences(references);
        setSkills(skills);
      }
    } catch (e) { if (token === generation.current) setError(String(e)); }
    finally { if (token === generation.current) { setBusy(false); inFlight.current = false; } }
  };
  const last = pages[pages.length - 1];
  const next = last?.next_changes_offset;
  const changes = pages.flatMap(p => p.file_changes || []);
  const pending = !!runId && !!projectPath && !pages.length && !error;
  const emptyText = (message: string) => error ? 'Unable to load records.' : pending ? 'Loading…' : message;
  return <>
    <div><strong>FileChanges</strong>
    {changes.length > 0 ? <details>
    <summary style={{ cursor: 'pointer', marginTop: 4 }}>View changes ({changes.length})</summary>
    <div style={{ display: 'grid', gap: 8, marginTop: 8 }}>
      {changes.map((change: any) => <div key={change.id} style={{ overflowWrap: 'anywhere' }}>
        <strong>{change.operation}</strong>{change.finished_at ? ' · ' + new Date(change.finished_at).toLocaleString() : ''}
        {(change.file_changes || []).map((f: any, i: number) => <div key={i}>{f.kind}: {f.path}</div>)}
        {!change.file_changes?.length && <div>{change.source}{change.destination ? ' → ' + change.destination : ''}</div>}
      </div>)}
      {next != null && <Button size="small" disabled={busy} onClick={() => void load(next)}>More history</Button>}
    </div>
    </details> : <div style={{ color: '#64748b', marginTop: 4 }}>{emptyText('No file changes recorded for this run.')}</div>}
    </div>
    <div><strong>Skills</strong>{skills.length > 0 ? <ul style={{ paddingLeft: 18, overflowWrap: 'anywhere' }}>
      {skills.map(skill => <li key={skill.path} title={`Read in Tool Call ${skill.call_id}`}>{skill.title || skill.path}
        {skill.title && <div style={{ color: '#64748b', fontSize: 12 }}>{skill.path}</div>}</li>)}
    </ul> : <div style={{ color: '#64748b', marginTop: 4 }}>{emptyText('No planned Skill usage recorded for this run.')}</div>}</div>
    <TaskRunReferences references={references} emptyText={emptyText('No references recorded for this run.')} />
    {busy && <Spin size="small" />}
    {error && <div role="alert">{error} <Button size="small" onClick={() => void load(next ?? 0)}>Retry</Button></div>}
  </>;
}
