import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FileOutlined, FolderOutlined, RightOutlined } from '@ant-design/icons';
import { Spin } from 'antd';
import { declaredInputTree, type DeclaredInputNode } from '../TaskInputPaths';
import { workspaceFilePath } from '../WorkspaceFilePath';
import CopyPathButton from './CopyPathButton';

type Entry = { relative_path: string; name: string; is_file: boolean; size_bytes?: number };
type Props = { apiBaseUrl?: string; projectPath: string; onOpenPath?: (path: string) => void };

function InputNode({ node, knownEntry, apiBaseUrl = '', projectPath, onOpenPath }: Props & {
  node: DeclaredInputNode; knownEntry?: Entry;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [visibleCount, setVisibleCount] = useState(100);
  const [truncated, setTruncated] = useState(false);
  const [isFile, setIsFile] = useState(knownEntry?.is_file);
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);
  const virtual = !node.declared;
  const activate = async () => {
    if (isFile === true) { onOpenPath?.(node.path); return; }
    if (open) { request.current?.abort(); setBusy(false); setOpen(false); return; }
    if (virtual) { setOpen(true); return; }
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setOpen(true); setBusy(true); setError('');
    setEntries([]); setVisibleCount(100); setTruncated(false);
    try {
      const params = new URLSearchParams({project_path: projectPath, relative_path: node.path, entry: '1', compact: '1'});
      const response = await fetch(`${apiBaseUrl}/api/files/project-tree?${params}`, {signal: controller.signal});
      const payload = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok || payload.code !== 200) throw new Error(payload.msg || 'Unable to read input path');
      const data = payload.data;
      setIsFile(data.is_file);
      if (data.is_file) { setOpen(false); onOpenPath?.(data.relative_path); }
      else { setEntries(data.entries || []); setTruncated(!!data.truncated); }
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Unable to read input path');
    } finally { if (!controller.signal.aborted) setBusy(false); }
  };
  return <div style={{ minWidth: 0 }}>
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', alignItems: 'center', gap: 4 }}>
    <button type="button" className="nodrag nopan" title={node.path || '/workspace/project_data'}
      aria-label={`${isFile === true ? 'Preview' : 'Open input'} ${node.label}`}
      aria-expanded={isFile === true ? undefined : open}
      disabled={isFile === true && !onOpenPath}
      onClick={event => { event.stopPropagation(); void activate(); }}
      style={{ display: 'flex', alignItems: 'center', gap: 6, width: '100%', border: 0, background: 'none',
        padding: '5px 2px', textAlign: 'left', font: 'inherit', color: '#475569', cursor: 'pointer' }}>
      <RightOutlined style={{ fontSize: 10, flexShrink: 0, visibility: isFile === true ? 'hidden' : undefined,
        transform: open ? 'rotate(90deg)' : undefined }} />
      {busy ? <Spin size="small" /> : isFile === true ? <FileOutlined /> : <FolderOutlined style={{ color: '#2563eb' }} />}
      <span style={{ minWidth: 0, overflowWrap: 'anywhere', color: isFile === true ? '#2563eb' : undefined }}>{node.label}</span>
    </button>
    <CopyPathButton path={workspaceFilePath(node.path, projectPath)} />
    </div>
    {open && <div className="nowheel" style={{ paddingLeft: 15, borderLeft: '1px solid #e2e8f0', marginLeft: 5 }}>
      {error ? <div role="alert" style={{ color: '#b45309', padding: 5 }}>{error}
        <button type="button" onClick={event => { event.stopPropagation(); setOpen(false); }}>Close and retry</button></div> : virtual
        ? node.children.map(child => <InputNode key={child.path} node={child} {...{apiBaseUrl, projectPath, onOpenPath}} />)
        : entries.slice(0, visibleCount).map(entry => <InputNode key={entry.relative_path} knownEntry={entry}
          node={{path: entry.relative_path, label: entry.name, declared: true, children: []}} {...{apiBaseUrl, projectPath, onOpenPath}} />)}
      {!virtual && !busy && !error && !entries.length && <div style={{ color: '#64748b', padding: 5 }}>Empty folder.</div>}
      {visibleCount < entries.length && <button type="button" className="nodrag nopan"
        onClick={event => { event.stopPropagation(); setVisibleCount(count => count + 100); }}>
        Show more ({visibleCount} of {entries.length})
      </button>}
      {truncated && <div style={{ color: '#b45309' }}>The server returned only the first {entries.length} entries.</div>}
    </div>}
  </div>;
}

export default function TaskInputTree({ paths, ...props }: Props & { paths: string[] }) {
  const signature = JSON.stringify(paths);
  const tree = useMemo(() => declaredInputTree(paths, props.projectPath), [signature, props.projectPath]);
  return <div data-testid="task-input-tree" className="nodrag nopan nowheel"
    style={{ minWidth: 0, marginTop: 5, border: '1px solid #e2e8f0', borderRadius: 7, padding: '3px 7px' }}
    onClick={event => event.stopPropagation()}>
    {tree.roots.map(node => <InputNode key={props.projectPath + ':' + node.path + ':' + signature} node={node} {...props} />)}
    {tree.unavailable.map(value => <div key={value} style={{ padding: '5px 0', overflowWrap: 'anywhere' }}>
      <div>{value}</div><small style={{ color: '#64748b' }}>No browsable project path recorded.</small>
    </div>)}
  </div>;
}
