import React, { useMemo } from 'react';
import { Spin, TreeSelect } from 'antd';
import { FolderOpenOutlined, FolderOutlined, WindowsOutlined } from '@ant-design/icons';

export type ProjectOption = { label: string; value: string; collection?: string };
type ProjectLeaf = { title: string; value: string; isLeaf: true };
type ProjectFolder = { title: string; value: string; selectable: false; children: ProjectLeaf[] };

// Collections are navigation only. Values returned to callers stay real paths or Studio IDs.
export function projectTree(options: ProjectOption[]) {
  const projects: ProjectLeaf[] = [];
  const groups = new Map<string, ProjectLeaf[]>();
  for (const { label, value, collection } of options) {
    const leaf: ProjectLeaf = { title: label, value, isLeaf: true };
    if (!collection) {
      projects.push(leaf);
      continue;
    }
    if (!groups.has(collection)) groups.set(collection, []);
    groups.get(collection)!.push(leaf);
  }
  const folders: ProjectFolder[] = Array.from(groups, ([name, children]) => ({
    title: name + ' (' + children.length + ')', value: 'collection:' + name, selectable: false, children,
  }));
  return [...projects, ...folders];
}

type Props = {
  options: ProjectOption[];
  value?: string;
  loading?: boolean;
  className?: string;
  'data-bio-help'?: string;
  placeholder: string;
  onChange: (value: string) => void;
  openWindowsFolder?: () => void;
};

const WINDOWS_COMMAND = 'action:open-windows-folder';

export default function ProjectPicker({ options, onChange, openWindowsFolder, loading, ...props }: Props) {
  const windowsEnabled = Boolean(openWindowsFolder);
  const tree = useMemo(() => {
    const rows = projectTree(options);
    if (windowsEnabled) rows.unshift({ title: 'Open Windows folder…', value: WINDOWS_COMMAND, isLeaf: true });
    return rows;
  }, [options, windowsEnabled]);
  return <TreeSelect<string>
    {...props} aria-label="Project" loading={loading}
    showSearch treeNodeFilterProp="title" treeNodeLabelProp="title"
    treeData={tree} treeExpandAction="click"
    treeTitleRender={node => node.value === WINDOWS_COMMAND
      ? <span data-bio-help="workspace.windows" style={{ color: '#2053a6', fontWeight: 600 }}><WindowsOutlined /> {String(node.title)}</span>
      : node.selectable === false ? <span><FolderOutlined /> {String(node.title)}</span> : String(node.title)}
    suffixIcon={<FolderOpenOutlined />}
    notFoundContent={loading ? <Spin size="small" /> : 'No projects found'}
    onChange={value => value === WINDOWS_COMMAND ? openWindowsFolder?.() : onChange(value)}
  />;
}
