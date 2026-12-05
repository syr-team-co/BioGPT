import React, { useMemo } from 'react';
import { Collapse } from 'antd';
import { FileOutlined, FolderOutlined } from '@ant-design/icons';
import TaskInputTree from './TaskInputTree';

const basename = (path: string): string => {
  const normalized = String(path || '').replace(/\\/g, '/').replace(/\/+$/, '');
  return normalized.split('/').pop() || normalized;
};

interface InputPathGroup {
  directory: string;
  items: string[];
}

const normalizeDisplayPath = (value: string): string => String(value || '')
  .trim()
  .replace(/\\/g, '/');

const looksLikePath = (value: string): boolean => {
  const normalized = normalizeDisplayPath(value);
  return normalized.startsWith('/')
    || normalized.startsWith('./')
    || normalized.startsWith('../')
    || /^[A-Za-z]:\//.test(normalized)
    || /^[^\s/]+\//.test(normalized);
};

const parentDirectory = (value: string): string => {
  const normalized = normalizeDisplayPath(value).replace(/\/+$/, '');
  if (normalized.startsWith('/workspace/project_data/')) return '/workspace/project_data';
  const taskOutputRoot = normalized.match(/^(outputs\/[^/]+)/)?.[1];
  if (taskOutputRoot) return taskOutputRoot;
  const splitAt = normalized.lastIndexOf('/');
  if (splitAt < 0) return '';
  if (splitAt === 0) return '/';
  return normalized.slice(0, splitAt);
};

const groupInputPaths = (inputs: string[]): { groups: InputPathGroup[]; plainItems: string[] } => {
  const grouped = new Map<string, string[]>();
  const plainItems: string[] = [];
  inputs.map(normalizeDisplayPath).filter(Boolean).forEach((input) => {
    if (!looksLikePath(input)) {
      plainItems.push(input);
      return;
    }
    const directory = parentDirectory(input) || '.';
    const items = grouped.get(directory) || [];
    if (!items.includes(input)) items.push(input);
    grouped.set(directory, items);
  });
  return {
    groups: Array.from(grouped.entries()).map(([directory, items]) => ({ directory, items })),
    plainItems,
  };
};

const inputLooksLikeFile = (value: string): boolean => {
  const name = basename(value);
  return /\.[A-Za-z0-9][A-Za-z0-9._-]{0,15}$/.test(name);
};

const relativeInputLabel = (item: string, directory: string): string => {
  const normalizedItem = normalizeDisplayPath(item);
  const normalizedDirectory = normalizeDisplayPath(directory).replace(/\/+$/, '');
  if (normalizedDirectory !== '.' && normalizedItem.startsWith(`${normalizedDirectory}/`)) {
    return normalizedItem.slice(normalizedDirectory.length + 1);
  }
  return basename(normalizedItem);
};

const CompactPathLeaf = ({ item, label, onOpenPath }: { item: string; label: string; onOpenPath?: (path: string) => void }) => (
  <div
    title={item}
    style={{
      display: 'grid',
      gridTemplateColumns: '18px minmax(0, 1fr)',
      gap: 7,
      alignItems: 'center',
      color: '#475569',
    }}
  >
    {inputLooksLikeFile(item)
      ? <FileOutlined style={{ color: '#64748b' }} />
      : <FolderOutlined style={{ color: '#64748b' }} />}
    <span style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
      {onOpenPath && inputLooksLikeFile(item) ? <button type="button" className="nodrag nopan"
        aria-label={`Preview ${label}`} onClick={event => { event.stopPropagation(); onOpenPath(item); }}
        style={{ border: 0, padding: 0, background: 'none', color: '#2563eb', cursor: 'pointer',
          font: 'inherit', textAlign: 'left', overflowWrap: 'anywhere', maxWidth: '100%' }}>{label}</button> : label}
    </span>
  </div>
);

const CompactPathGroupContents = ({ group, onOpenPath }: { group: InputPathGroup; onOpenPath?: (path: string) => void }) => {
  const nestedGroups = new Map<string, Array<{ item: string; label: string }>>();
  const directItems: Array<{ item: string; label: string }> = [];
  group.items.forEach((item) => {
    const relativeLabel = relativeInputLabel(item, group.directory);
    const splitAt = relativeLabel.indexOf('/');
    if (splitAt <= 0) {
      directItems.push({ item, label: relativeLabel });
      return;
    }
    const folder = relativeLabel.slice(0, splitAt);
    const children = nestedGroups.get(folder) || [];
    children.push({ item, label: relativeLabel.slice(splitAt + 1) });
    nestedGroups.set(folder, children);
  });

  return (
    <div style={{ display: 'grid', gap: 5 }}>
      {Array.from(nestedGroups.entries()).map(([folder, children]) => (
        <details key={folder} style={{ border: '1px solid #e2e8f0', borderRadius: 6, background: '#f8fafc' }}>
          <summary
            style={{
              display: 'grid',
              gridTemplateColumns: '18px minmax(0, 1fr) auto',
              gap: 7,
              alignItems: 'center',
              padding: '6px 7px',
              color: '#475569',
              cursor: 'pointer',
              listStyle: 'none',
            }}
          >
            <FolderOutlined style={{ color: '#2563eb' }} />
            <span>{folder}/</span>
            <span style={{ color: '#94a3b8', fontSize: 10 }}>{children.length}  items</span>
          </summary>
          <div style={{ display: 'grid', gap: 5, padding: '0 7px 7px 18px' }}>
            {children.map(({ item, label }) => (
              <CompactPathLeaf key={item} item={item} label={label} onOpenPath={onOpenPath} />
            ))}
          </div>
        </details>
      ))}
      {directItems.map(({ item, label }) => (
        <CompactPathLeaf key={item} item={item} label={label} onOpenPath={onOpenPath} />
      ))}
    </div>
  );
};

export default function CompactPathList({ paths, onOpenPath, apiBaseUrl, projectPath }: {
  paths: string[]; onOpenPath?: (path: string) => void; apiBaseUrl?: string; projectPath?: string;
}) {
  const normalizedInputs = useMemo(
    () => Array.from(new Set(paths.map(normalizeDisplayPath).filter(Boolean))),
    [paths],
  );
  const shouldCompact = normalizedInputs.some(looksLikePath) || normalizedInputs.length > 3
    || normalizedInputs.join("; ").length > 150;
  const grouped = useMemo(() => groupInputPaths(normalizedInputs), [normalizedInputs]);

  if (normalizedInputs.length === 0) return <span>None</span>;
  if (projectPath) return <TaskInputTree paths={normalizedInputs} projectPath={projectPath}
    apiBaseUrl={apiBaseUrl} onOpenPath={onOpenPath} />;
  if (!shouldCompact) {
    return (
      <span style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
        {normalizedInputs.join("; ")}
      </span>
    );
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 6, marginTop: 5, minWidth: 0 }}>
      {grouped.groups.length > 0 && <Collapse
        size="small"
        items={grouped.groups.map((group) => ({
          key: group.directory,
          label: (
            <span style={{ display: 'grid', gridTemplateColumns: '14px minmax(0, 1fr) auto', alignItems: 'center', gap: 6, minWidth: 0 }}>
              <FolderOutlined style={{ color: '#2563eb' }} />
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {group.directory}
              </span>
              <span style={{ color: '#94a3b8', fontSize: 11, whiteSpace: 'nowrap' }}>
                {group.items.length}  items
              </span>
            </span>
          ),
          children: (
            <CompactPathGroupContents group={group} onOpenPath={onOpenPath} />
          ),
        }))}
      />}
      {grouped.plainItems.length > 0 ? (
        <div style={{ display: 'grid', gap: 4 }}>
          {grouped.plainItems.map((item) => <div key={item}>{item}</div>)}
        </div>
      ) : null}
    </div>
  );
};
