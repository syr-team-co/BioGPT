import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Empty, Input, message, Modal, Popconfirm, Space, Spin, Tooltip, Tree, Typography } from 'antd';
import type { TreeDataNode } from 'antd';
import {
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  FileAddOutlined,
  FileOutlined,
  FileTextOutlined,
  FolderAddOutlined,
  FolderOpenOutlined,
  FolderOutlined,
  ReloadOutlined,
  SaveOutlined,
} from '@ant-design/icons';

type WorkspaceEntry = {
  name: string;
  relative_path: string;
  kind: 'directory' | 'file' | 'symlink';
  is_file: boolean;
  has_children?: boolean;
  size_bytes?: number | null;
  editable?: boolean;
};

type WorkspaceNode = TreeDataNode & {
  key: string;
  title: string;
  relativePath: string;
  kind: WorkspaceEntry['kind'];
  isFile: boolean;
  children?: WorkspaceNode[];
};

type SpecialistWorkspaceEditorProps = {
  apiBaseUrl: string;
  workerId: number;
};

const toRecord = (value: unknown): Record<string, any> => (
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, any> : {}
);

const fileIcon = (name: string) => (
  /\.(md|txt|jsonl?|ya?ml|toml|ini|csv|tsv|py|r|sh|js|ts|tsx|jsx|css|scss|html)$/i.test(name)
    ? <FileTextOutlined style={{ color: '#2563eb' }} />
    : <FileOutlined style={{ color: '#64748b' }} />
);

const toTreeNodes = (entries: WorkspaceEntry[]): WorkspaceNode[] => (
  (Array.isArray(entries) ? entries : []).map((entry) => ({
    key: entry.relative_path,
    title: entry.name,
    relativePath: entry.relative_path,
    kind: entry.kind,
    isFile: entry.is_file,
    isLeaf: entry.kind !== 'directory' || !entry.has_children,
    icon: entry.kind === 'directory'
      ? <FolderOutlined style={{ color: '#d97706' }} />
      : fileIcon(entry.name),
  }))
);

const replaceNodeChildren = (
  nodes: WorkspaceNode[],
  key: string,
  children: WorkspaceNode[],
): WorkspaceNode[] => nodes.map((node) => {
  if (node.key === key) {
    return { ...node, children, icon: <FolderOpenOutlined style={{ color: '#d97706' }} /> };
  }
  return node.children
    ? { ...node, children: replaceNodeChildren(node.children, key, children) }
    : node;
});

const SpecialistWorkspaceEditor: React.FC<SpecialistWorkspaceEditorProps> = ({ apiBaseUrl, workerId }) => {
  const [treeData, setTreeData] = useState<WorkspaceNode[]>([]);
  const [treeLoading, setTreeLoading] = useState(false);
  const [fileLoading, setFileLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [selectedPath, setSelectedPath] = useState('');
  const [selectedNode, setSelectedNode] = useState<WorkspaceNode | null>(null);
  const [content, setContent] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [error, setError] = useState('');
  const [operation, setOperation] = useState<'create-file' | 'create-directory' | 'rename' | null>(null);
  const [entryName, setEntryName] = useState('');
  const [operationSaving, setOperationSaving] = useState(false);

  const request = useCallback(async (url: string, init?: RequestInit) => {
    const response = await fetch(url, init);
    const payload = await response.json().catch(() => null);
    if (!response.ok || payload?.code !== 200) {
      throw new Error(String(payload?.msg || `Request failed (${response.status})`));
    }
    return toRecord(payload?.data);
  }, []);

  const fetchDirectory = useCallback(async (relativePath = '') => {
    const params = new URLSearchParams();
    if (relativePath) params.set('relative_path', relativePath);
    const data = await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/files?${params.toString()}`);
    return toTreeNodes(Array.isArray(data.entries) ? data.entries : []);
  }, [apiBaseUrl, request, workerId]);

  const refreshRoot = useCallback(async () => {
    setTreeLoading(true);
    setError('');
    try {
      setTreeData(await fetchDirectory());
    } catch (err) {
      setTreeData([]);
      setError(err instanceof Error ? err.message : 'Unable to load Specialist workspace.');
    } finally {
      setTreeLoading(false);
    }
  }, [fetchDirectory]);

  useEffect(() => {
    setSelectedPath('');
    setSelectedNode(null);
    setContent('');
    setSavedContent('');
    void refreshRoot();
  }, [refreshRoot, workerId]);

  const loadChildren = async (node: WorkspaceNode) => {
    if (node.kind !== 'directory' || node.children) return;
    const children = await fetchDirectory(node.relativePath);
    setTreeData((current) => replaceNodeChildren(current, node.key, children));
  };

  const openFile = async (node: WorkspaceNode) => {
    if (!node.isFile) return;
    setFileLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ relative_path: node.relativePath });
      const data = await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/file?${params.toString()}`);
      const nextContent = typeof data.content === 'string' ? data.content : '';
      setSelectedPath(node.relativePath);
      setContent(nextContent);
      setSavedContent(nextContent);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to open this file.');
    } finally {
      setFileLoading(false);
    }
  };

  const selectNode = async (node: WorkspaceNode) => {
    if (content !== savedContent && selectedPath && node.relativePath !== selectedPath) {
      message.warning('Save the current file before opening another workspace entry.');
      return;
    }
    setSelectedNode(node);
    if (node.isFile) await openFile(node);
  };

  const saveFile = async () => {
    if (!selectedPath) return;
    setSaving(true);
    setError('');
    try {
      const data = await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/file`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ relative_path: selectedPath, content }),
      });
      const nextContent = typeof data.content === 'string' ? data.content : content;
      setContent(nextContent);
      setSavedContent(nextContent);
      message.success(`${selectedPath} saved`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to save this file.');
    } finally {
      setSaving(false);
    }
  };

  const copyMountedPath = async () => {
    const relativePath = selectedNode?.relativePath || selectedPath;
    const mountedPath = relativePath ? `/workspace/${relativePath}` : '/workspace';
    await navigator.clipboard.writeText(mountedPath);
    message.success(`Copied ${mountedPath}`);
  };

  const operationParentPath = () => {
    if (!selectedNode) return '';
    if (selectedNode.kind === 'directory') return selectedNode.relativePath;
    const parts = selectedNode.relativePath.split('/');
    parts.pop();
    return parts.join('/');
  };

  const openCreate = (kind: 'create-file' | 'create-directory') => {
    setEntryName('');
    setOperation(kind);
  };

  const openRename = () => {
    if (!selectedNode) return;
    setEntryName(String(selectedNode.title || ''));
    setOperation('rename');
  };

  const submitOperation = async () => {
    const name = entryName.trim();
    if (!name) {
      message.warning('Enter a file or folder name.');
      return;
    }
    setOperationSaving(true);
    setError('');
    try {
      if (operation === 'rename' && selectedNode) {
        await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/entry`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ relative_path: selectedNode.relativePath, new_name: name }),
        });
        message.success(`${selectedNode.relativePath} renamed to ${name}`);
        setSelectedNode(null);
        setSelectedPath('');
        setContent('');
        setSavedContent('');
      } else if (operation === 'create-file' || operation === 'create-directory') {
        const data = await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/entries`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            parent_path: operationParentPath(),
            name,
            kind: operation === 'create-directory' ? 'directory' : 'file',
          }),
        });
        message.success(`${data.relative_path || name} created`);
        if (operation === 'create-file' && typeof data.relative_path === 'string') {
          const createdNode: WorkspaceNode = {
            key: data.relative_path,
            title: name,
            relativePath: data.relative_path,
            kind: 'file',
            isFile: true,
            isLeaf: true,
          };
          setSelectedNode(createdNode);
          await openFile(createdNode);
        }
      }
      setOperation(null);
      setEntryName('');
      await refreshRoot();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Workspace operation failed.');
    } finally {
      setOperationSaving(false);
    }
  };

  const deleteSelected = async () => {
    if (!selectedNode) return;
    const targetPath = selectedNode.relativePath;
    setOperationSaving(true);
    setError('');
    try {
      await request(`${apiBaseUrl}/api/worker/${workerId}/workspace/entry`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ relative_path: targetPath }),
      });
      if (selectedPath === targetPath || selectedPath.startsWith(`${targetPath}/`)) {
        setSelectedPath('');
        setContent('');
        setSavedContent('');
      }
      setSelectedNode(null);
      message.success(`${targetPath} deleted`);
      await refreshRoot();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to delete workspace entry.');
    } finally {
      setOperationSaving(false);
    }
  };

  const isDirty = content !== savedContent;

  return (
    <div className="specialist-workspace-editor">
      <div className="specialist-workspace-toolbar">
        <div>
          <Typography.Text strong>Specialist workspace</Typography.Text>
          <Typography.Text type="secondary" className="specialist-workspace-root">/workspace</Typography.Text>
        </div>
        <Space size={4}>
          <Tooltip title="Copy mounted path">
            <Button size="small" type="text" icon={<CopyOutlined />} onClick={() => void copyMountedPath()} />
          </Tooltip>
          <Tooltip title="Refresh workspace">
            <Button size="small" type="text" icon={<ReloadOutlined spin={treeLoading} />} onClick={() => void refreshRoot()} />
          </Tooltip>
        </Space>
      </div>
      {error ? <Alert type="warning" showIcon message={error} closable onClose={() => setError('')} /> : null}
      <div className="specialist-workspace-grid">
        <div className="specialist-workspace-tree">
          <div className="specialist-workspace-tree-actions">
            <Tooltip title={`New file in /workspace${operationParentPath() ? `/${operationParentPath()}` : ''}`}>
              <Button size="small" icon={<FileAddOutlined />} onClick={() => openCreate('create-file')} />
            </Tooltip>
            <Tooltip title={`New folder in /workspace${operationParentPath() ? `/${operationParentPath()}` : ''}`}>
              <Button size="small" icon={<FolderAddOutlined />} onClick={() => openCreate('create-directory')} />
            </Tooltip>
            <Tooltip title={selectedNode ? `Rename ${selectedNode.title}` : 'Select an entry to rename'}>
              <Button size="small" icon={<EditOutlined />} disabled={!selectedNode} onClick={openRename} />
            </Tooltip>
            <Popconfirm
              title={selectedNode?.kind === 'directory' ? 'Delete this folder and all its contents?' : 'Delete this file?'}
              description={selectedNode ? `/workspace/${selectedNode.relativePath}` : ''}
              okText="Delete"
              okButtonProps={{ danger: true }}
              disabled={!selectedNode}
              onConfirm={() => void deleteSelected()}
            >
              <Tooltip title={selectedNode ? `Delete ${selectedNode.title}` : 'Select an entry to delete'}>
                <Button size="small" danger icon={<DeleteOutlined />} disabled={!selectedNode} loading={operationSaving} />
              </Tooltip>
            </Popconfirm>
          </div>
          {treeLoading && treeData.length === 0 ? (
            <Spin size="small" />
          ) : treeData.length === 0 ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Workspace is empty" />
          ) : (
            <Tree.DirectoryTree
              showIcon
              blockNode
              expandAction="doubleClick"
              treeData={treeData}
              selectedKeys={selectedNode ? [selectedNode.key] : []}
              loadData={(node) => loadChildren(node as unknown as WorkspaceNode)}
              onSelect={(_keys, info) => void selectNode(info.node as unknown as WorkspaceNode)}
            />
          )}
        </div>
        <div className="specialist-workspace-file">
          <div className="specialist-workspace-file-header">
            <Typography.Text ellipsis title={selectedPath ? `/workspace/${selectedPath}` : ''}>
              {selectedPath ? `/workspace/${selectedPath}` : 'Select a file to edit'}
            </Typography.Text>
            <Button
              data-bio-help="hub.saveFile"
              type="primary"
              size="small"
              icon={<SaveOutlined />}
              disabled={!selectedPath || !isDirty}
              loading={saving}
              onClick={() => void saveFile()}
            >
              Save file
            </Button>
          </div>
          <Spin spinning={fileLoading}>
            <Input.TextArea
              data-bio-help="hub.fileEditor"
              className="specialist-workspace-textarea"
              value={content}
              disabled={!selectedPath || fileLoading}
              onChange={(event) => setContent(event.target.value)}
              placeholder="Choose a UTF-8 text file from the workspace tree."
              spellCheck={false}
            />
          </Spin>
          {isDirty ? <Typography.Text type="warning">Unsaved changes</Typography.Text> : null}
        </div>
      </div>
      <Modal
        open={operation !== null}
        title={operation === 'rename' ? 'Rename workspace entry' : (operation === 'create-directory' ? 'New folder' : 'New file')}
        okText={operation === 'rename' ? 'Rename' : 'Create'}
        confirmLoading={operationSaving}
        onOk={() => void submitOperation()}
        onCancel={() => { setOperation(null); setEntryName(''); }}
        destroyOnClose
      >
        <Typography.Text type="secondary">
          {operation === 'rename'
            ? (selectedNode ? `/workspace/${selectedNode.relativePath}` : '/workspace')
            : `/workspace${operationParentPath() ? `/${operationParentPath()}` : ''}`}
        </Typography.Text>
        <Input
          autoFocus
          value={entryName}
          placeholder={operation === 'create-directory' ? 'folder-name' : 'filename.md'}
          onChange={(event) => setEntryName(event.target.value)}
          onPressEnter={() => void submitOperation()}
          style={{ marginTop: 12 }}
        />
      </Modal>
    </div>
  );
};

export default SpecialistWorkspaceEditor;
