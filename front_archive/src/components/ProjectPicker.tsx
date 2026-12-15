import React, { useMemo } from 'react';
import { Spin, TreeSelect } from 'antd';
import { FolderOpenOutlined, FolderOutlined } from '@ant-design/icons';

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
};

export default function ProjectPicker({ options, onChange, loading, ...props }: Props) {
  const tree = useMemo(() => projectTree(options), [options]);
  return <TreeSelect<string>
    {...props} aria-label="Project" loading={loading}
    showSearch treeNodeFilterProp="title" treeNodeLabelProp="title"
    treeData={tree} treeExpandAction="click"
    treeTitleRender={node => node.selectable === false
      ? <span><FolderOutlined /> {String(node.title)}</span> : String(node.title)}
    suffixIcon={<FolderOpenOutlined />}
    notFoundContent={loading ? <Spin size="small" /> : 'No projects found'}
    onChange={onChange}
  />;
}
