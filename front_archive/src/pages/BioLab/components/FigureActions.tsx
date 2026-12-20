import React, { useEffect, useState } from 'react';
import { Button, Dropdown, Modal, Space, Spin } from 'antd';
import { BranchesOutlined, EditOutlined, MessageOutlined, SwapOutlined } from '@ant-design/icons';
import type { ArtifactPreviewData } from '../BioLabTypes';
import { loadArtifactPreview, pdfDocumentPreviewUrl } from '../ArtifactPreviewUtils';

type Match = { path: string; association: string; figure_lines?: number[]; plot_settings_lines?: number[] };
type Index = {
  path: string; studio_project_id: string; note: string; scripts: Match[]; data: Match[];
  publication?: { task_no: string; action_id: string; version?: number; model?: string;
    runtime_image_id?: string; previous?: string; inputs: string[] };
};
export type FigureActionsProps = {
  project: string; base: string;
  onAsk: (path: string, actionId?: string) => void;
  onEdit: (project: string, path: string) => void;
  onSource: (path: string) => void;
};

function Comparison({ title, data }: { title: string; data: ArtifactPreviewData }) {
  return <section style={{ minWidth: 0 }}>
    <h4>{title}</h4>
    {data.type === 'pdf' && data.downloadUrl
      ? <iframe title={title} src={pdfDocumentPreviewUrl(data.downloadUrl)}
          style={{ width: '100%', height: '64vh', border: '1px solid #e2e8f0' }} />
      : data.type === 'image' && data.imgResult
        ? <img alt={title} src={data.imgResult} style={{ width: '100%', height: '64vh', objectFit: 'contain' }} />
        : 'Preview not available.'}
  </section>;
}

export default function FigureActions({ project, base, onEdit, onAsk, onSource, resolvedPath, current }: FigureActionsProps & {
  resolvedPath: string; current: ArtifactPreviewData;
}) {
  const [index, setIndex] = useState<Index>();
  const [failed, setFailed] = useState(false);
  const [compare, setCompare] = useState(false);
  const [older, setOlder] = useState<ArtifactPreviewData>();
  const [error, setError] = useState('');
  const root = project.replace(/\\/g, '/').replace(/\/+$/, '') + '/';
  const path = resolvedPath.replace(/\\/g, '/');
  const relative = path.startsWith(root) ? path.slice(root.length) : '';
  useEffect(() => {
    if (!relative || relative.startsWith('studio/')) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ project_path: project, path: relative });
    setFailed(false);
    setIndex(undefined);
    setCompare(false);
    fetch(`${base}/api/files/figure-index?${params}`, { signal: controller.signal })
      .then(response => response.json()).then(payload => {
        if (controller.signal.aborted) return;
        if (payload.data?.path && payload.data.studio_project_id) setIndex(payload.data);
        else setFailed(true);
      }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [relative, project, base, current]);
  const published = index?.publication;
  const previous = published?.previous;
  const dataRoot = relative.startsWith('project_data/') ? root + 'project_data/' : root;
  useEffect(() => {
    if (!compare || !previous) return;
    const controller = new AbortController();
    setOlder(undefined);
    setError('');
    loadArtifactPreview(dataRoot + previous, base, controller.signal).then(value => {
      if (!controller.signal.aborted) setOlder(value);
    }).catch(() => { if (!controller.signal.aborted) setError('Previous version not available. Refresh to check again.'); });
    return () => controller.abort();
  }, [compare, previous, dataRoot, base]);

  if (!relative || relative.startsWith('studio/') || failed) return null;
  if (!index) return <div role="status" style={{ minHeight: 38, color: '#64748b' }}>Locating figure sources…</div>;
  const group = (label: string, entries: Match[]) => ({
    type: 'group' as const, key: label, label, children: entries.map(entry => {
      const lines = entry.figure_lines?.length ? entry.figure_lines : entry.plot_settings_lines;
      const lineHint = lines?.length ? ' · L' + lines.join(', ') : '';
      const scope = entry.association === 'same_run' ? 'Same Run' : entry.association === 'input' ? 'Input' : 'Nearby';
      return { key: label + ':' + entry.path, label: <div title={entry.path} style={{ maxWidth: 'min(70vw, 460px)', overflowWrap: 'anywhere' }}>
        {entry.path.split('/').pop()} <small style={{ color: '#64748b' }}>{scope}{lineHint}</small>
      </div>, onClick: () => onSource(dataRoot + entry.path) };
    }),
  });
  const groups = [group('Possible scripts · check indicated lines', index.scripts),
    group('Related data', index.data), group('Declared inputs', (published?.inputs || [])
      .map(path => ({ path, association: 'input' })))].filter(g => g.children.length);
  const edition = published?.version ? ' · v' + published.version : '';
  // Both the comparison portal and its trigger can have focus during the
  // transition. Escape closes the comparison, never the underlying preview.
  return <div onKeyDownCapture={event => {
    if (compare && event.key === 'Escape') {
      event.stopPropagation();
      setCompare(false);
    }
  }}><Space wrap size={[8, 6]} style={{ marginBottom: 10 }}>
    <Button type="primary" icon={<EditOutlined aria-hidden />} onClick={() => onEdit(index.studio_project_id, index.path)}>Edit in Studio</Button>
    <Button icon={<MessageOutlined aria-hidden />} onClick={() => onAsk(index.path, published?.action_id)}>Ask Specialist</Button>
    <Dropdown trigger={['click']} menu={{ items: groups, style: { maxHeight: '55vh', overflow: 'auto' } }} disabled={!groups.length}>
      <Button title={index.note} icon={<BranchesOutlined aria-hidden />}>Sources</Button>
    </Dropdown>
    {previous && <Button icon={<SwapOutlined aria-hidden />} onClick={() => setCompare(true)}>Compare versions</Button>}
    {published && <small title={'Base image: ' + (published.runtime_image_id || 'not recorded')}
      style={{ color: '#64748b' }}>{published.task_no}{edition}{published.model ? ' · ' + published.model : ''}</small>}
    <Modal open={compare} width="94vw" style={{ top: 30 }} title={'Compare · ' + relative.split('/').pop()}
      onCancel={() => setCompare(false)} footer={null} destroyOnClose>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(340px, 100%), 1fr))', gap: 16 }}>
        {error ? <div role="alert">{error}</div> : older ? <Comparison title="Previous version" data={older} /> : <Spin />}
        <Comparison title={'Current' + edition} data={current} />
      </div>
    </Modal>
  </Space></div>;
}
