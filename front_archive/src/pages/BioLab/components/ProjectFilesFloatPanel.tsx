import { saveView, workspaceView } from '../WorkspaceView';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, Dropdown, Empty, Input, message, Modal, Spin, Tooltip, Tree } from 'antd';
import type { TreeDataNode } from 'antd';
import {
  CloseOutlined,
  CopyOutlined,
  EyeOutlined,
  FileExcelOutlined,
  FileImageOutlined,
  FileOutlined,
  FilePdfOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  FolderOutlined,
  ReloadOutlined,
  MoreOutlined,
  DeleteOutlined,
} from '@ant-design/icons';
import type { WorkflowArtifact } from '../BioLabTypes';
import TaskBundleManager from './TaskBundleManager';
import FileChangePanel, { type Change } from './FileChangePanel';
import { taskBundleRequest, taskBundleChanged } from './TaskRunToolbar';
import { loadedDirectoryKeys, refreshExpandedDirectories } from '../ProjectFileTreeUtils';

type ProjectTreeEntry = {
  name: string;
  relative_path: string;
  is_file: boolean;
  has_children?: boolean;
  size_bytes?: number | null;
  modified_at?: number;
};

type ProjectFileNode = TreeDataNode & {
  key: string;
  title: string;
  relativePath: string;
  isFile: boolean;
  sizeBytes?: number;
  children?: ProjectFileNode[];
};

export interface ProjectFilesFloatPanelProps {
  mapCore?: boolean;
  apiBaseUrl: string;
  projectPath: string;
  onOpenArtifactPreview: (artifact: WorkflowArtifact) => void | Promise<void>;
}

const fileIcon = (name: string) => {
  const lower = String(name || '').toLowerCase();
  if (/\.(png|jpe?g|gif|webp|svg|bmp)$/.test(lower)) return <FileImageOutlined style={{ color: '#0891b2' }} />;
  if (/\.(csv|tsv|xlsx?|parquet)$/.test(lower)) return <FileExcelOutlined style={{ color: '#16a34a' }} />;
  if (/\.pdf$/.test(lower)) return <FilePdfOutlined style={{ color: '#dc2626' }} />;
  if (/\.(md|txt|log|json|ya?ml|r|py|sh)$/.test(lower)) return <FileTextOutlined style={{ color: '#2563eb' }} />;
  return <FileOutlined style={{ color: '#64748b' }} />;
};

const toTreeNodes = (entries: ProjectTreeEntry[]): ProjectFileNode[] => (
  (Array.isArray(entries) ? entries : []).map((entry) => ({
    key: String(entry.relative_path || entry.name),
    title: String(entry.name || entry.relative_path),
    relativePath: String(entry.relative_path || ''),
    isFile: Boolean(entry.is_file),
    isLeaf: Boolean(entry.is_file) || !entry.has_children,
    sizeBytes: Number(entry.size_bytes || 0) || undefined,
    icon: entry.is_file ? fileIcon(entry.name) : <FolderOutlined style={{ color: '#d97706' }} />,
  }))
);

const replaceNodeChildren = (
  nodes: ProjectFileNode[],
  key: string,
  children: ProjectFileNode[],
): ProjectFileNode[] => nodes.map((node) => {
  if (node.key === key) {
    return { ...node, children, icon: <FolderOpenOutlined style={{ color: '#d97706' }} /> };
  }
  if (!node.children) return node;
  return { ...node, children: replaceNodeChildren(node.children, key, children) };
});

const ProjectFilesFloatPanel = ({
  mapCore,
  apiBaseUrl,
  projectPath,
  onOpenArtifactPreview,
}: ProjectFilesFloatPanelProps) => {
  const [open, setOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [deletePreview, setDeletePreview] = useState<Change | null>(null);
  const [deletingPath, setDeletingPath] = useState('');
  const [moveNode, setMoveNode] = useState<ProjectFileNode | null>(null);
  const [moveDestination, setMoveDestination] = useState('');
  const [moving, setMoving] = useState(false);
  const projectRef = useRef(projectPath);
  projectRef.current = projectPath;
  const [loading, setLoading] = useState(false);
  const [treeData, setTreeData] = useState<ProjectFileNode[]>([]);
  const [error, setError] = useState('');
  const [expandedKeys, setExpandedKeys] = useState<string[]>([]);
  const expanded = useRef<string[]>([]);
  const generation = useRef(0);
  const directoryRequest = useRef<AbortController>();
  const body = useRef<HTMLDivElement>(null);
  const [treeHeight, setTreeHeight] = useState(400);
  useEffect(() => {
    if (!open || !body.current) return;
    const observer = new ResizeObserver(([entry]) => setTreeHeight(Math.max(1, Math.floor(entry.contentRect.height))));
    observer.observe(body.current);
    return () => observer.disconnect();
  }, [open]);
  const loadedKeys = useMemo(() => loadedDirectoryKeys(treeData), [treeData]);
  const mountedRoot = '/workspace/project_data';
  const projectName = useMemo(() => (
    String(projectPath || '').replace(/\\/g, '/').split('/').filter(Boolean).pop() || 'Project'
  ), [projectPath]);

  const fetchDirectory = useCallback(async (relativePath = '', verify = false, signal = directoryRequest.current?.signal): Promise<ProjectFileNode[]> => {
    const params = new URLSearchParams({ project_path: projectPath, compact: '1' });
    if (relativePath) params.set('relative_path', relativePath);
    if (verify) params.set('verify', '1');
    const response = await fetch(`${apiBaseUrl}/api/files/project-tree?${params.toString()}`, {signal});
    const payload = await response.json().catch(() => null);
    if (!response.ok || payload?.code !== 200) {
      throw new Error(String(payload?.msg || `Failed to load directory (${response.status})`));
    }
    return toTreeNodes(payload?.data?.entries || []);
  }, [apiBaseUrl, projectPath]);

  const refreshRoot = useCallback(async (quiet = false, verify = false) => {
    if (!projectPath) return;
    const request = ++generation.current;
    directoryRequest.current?.abort();
    const controller = new AbortController();
    directoryRequest.current = controller;
    if (!quiet) setLoading(true);
    try {
      const roots = await fetchDirectory('', verify);
      if (controller.signal.aborted) return;
      const tree = await refreshExpandedDirectories(roots, new Set(expanded.current),
        path => fetchDirectory(path, false, controller.signal));
      if (request === generation.current) { setTreeData(tree); setError(''); }
    } catch (err) {
      if (request === generation.current) setError(err instanceof Error ? err.message : 'Failed to load project files.');
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [fetchDirectory, projectPath]);

  useEffect(() => {
    // Only legacy projects need adoption and filesystem reconciliation. MapCore
    // already has a live subscription; opening its canvas must not list every bundle.
    if (!projectPath || mapCore) return;
    let disposed = false;
    const watch = async (initial = false) => {
      try {
        const result = await taskBundleRequest(apiBaseUrl, projectPath, initial ? '?adopt_legacy=1' : '');
        if (initial && !disposed && result?.authority !== 'mapcore') taskBundleChanged();
      } catch (err) { if (!disposed) setError(String(err)); }
    };
    void watch(true);
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void watch(); }, 60000);
    return () => { disposed = true; window.clearInterval(timer); };
  }, [apiBaseUrl, projectPath, mapCore]);

  useEffect(() => {
    const changed = () => { if (open) void refreshRoot(); };
    window.addEventListener('task-bundle-updated', changed);
    return () => window.removeEventListener('task-bundle-updated', changed);
  }, [open, refreshRoot]);

  useEffect(() => {
    ++generation.current;
    setDeletePreview(null); setDeletingPath('');
    setMoveNode(null); setMoveDestination(''); setMoving(false);
    expanded.current = workspaceView(projectPath).folders || [];
    setExpandedKeys(expanded.current);
    setTreeData([]);
    setError('');
  }, [projectPath]);

  useEffect(() => {
    if (open) void refreshRoot(false, true);
    return () => {
      ++generation.current;
      directoryRequest.current?.abort();
    };
  }, [open, refreshRoot]);

  useEffect(() => {
    if (!open) return;
    let disposed = false;
    let inFlight = false;
    const controller = new AbortController();
    let lastRevision: number | null = null;
    const sync = async () => {
      if (disposed || inFlight || document.visibilityState !== 'visible') return;
      inFlight = true;
      try {
        const response = await fetch(`${apiBaseUrl}/api/files/project-tree-revision?${new URLSearchParams({ project_path: projectPath })}`, {signal: controller.signal});
        const payload = await response.json();
        if (disposed || !response.ok || payload.code !== 200) return;
        const revision = payload.data?.revision;
        if (typeof revision === 'number' && revision !== lastRevision) {
          const changed = lastRevision !== null;
          lastRevision = revision;
          if (changed) await refreshRoot(true);
        }
      } catch { /* Keep the visible tree when disconnected; explicit refresh can retry. */ }
      finally { inFlight = false; }
    };
    // Take the revision baseline while opening, not after three seconds
    // (when a second full refresh would otherwise be triggered).
    void sync();
    const timer = window.setInterval(() => { void sync(); }, 3000);
    const visible = () => { void sync(); };
    window.addEventListener('focus', visible);
    document.addEventListener('visibilitychange', visible);
    return () => {
      disposed = true; controller.abort(); window.clearInterval(timer);
      window.removeEventListener('focus', visible);
      document.removeEventListener('visibilitychange', visible);
    };
  }, [open, refreshRoot, apiBaseUrl, projectPath]);

  const loadChildren = async (node: ProjectFileNode) => {
    if (node.isFile || node.children) return;
    const request = generation.current;
    try {
      const children = await fetchDirectory(node.relativePath, true);
      if (request === generation.current) {
        setTreeData((current) => replaceNodeChildren(current, node.key, children));
        setError('');
      }
    } catch (err) {
      if (request !== generation.current) return;
      setError(String(err));
      throw err;
    }
  };

  const openFile = (node: ProjectFileNode) => {
    if (!node.isFile || !node.relativePath) return;
    void onOpenArtifactPreview({
      id: 0,
      run_id: 0,
      node_id: 'project-workdir',
      path: node.relativePath,
      size_bytes: node.sizeBytes,
    });
  };

  const mountedPathFor = (relativePath = '') => {
    const suffix = String(relativePath || '').replace(/\\/g, '/').replace(/^\/+/, '');
    return suffix ? `${mountedRoot}/${suffix}` : mountedRoot;
  };

  const copyMountedPath = async (relativePath = '') => {
    const mountedPath = mountedPathFor(relativePath);
    try {
      await navigator.clipboard.writeText(mountedPath);
    } catch {
      const textarea = document.createElement('textarea');
      textarea.value = mountedPath;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      document.execCommand('copy');
      textarea.remove();
    }
    message.success(`Copied:${mountedPath}`);
  };

  const proposeDelete = async (node: ProjectFileNode) => {
    if (deletingPath || !node.relativePath) return;
    const requestedProject = projectPath;
    setDeletingPath(node.relativePath);
    try {
      const response = await fetch(`${apiBaseUrl}/api/worker/chat/file-operations`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_path: requestedProject, scope_key: 'project',
          operation: 'trash', path: node.relativePath, entrypoint: 'project_tree' }),
      });
      const payload = await response.json();
      if (!response.ok || payload?.code !== 200) throw new Error(payload?.msg || "Unable to prepare deletion preview");
      const result = payload.data as Change;
      if (result?.status !== 'pending' || !result.operation_id) throw new Error(result?.error || "No deletion preview was generated");
      if (projectRef.current === requestedProject) setDeletePreview(result);
    } catch (err) {
      if (projectRef.current === requestedProject) message.error(err instanceof Error ? err.message : String(err));
    } finally {
      if (projectRef.current === requestedProject) setDeletingPath('');
    }
  };

  const moveFolder = async () => {
    if (!moveNode || moving) return;
    const requestedProject = projectPath;
    const source = moveNode.relativePath;
    const destination = moveDestination.trim();
    if (!destination || destination === source) { message.warning("Enter a new name or location"); return; }
    setMoving(true);
    try {
      // Whole task roots must move with their identity/history, not through the
      // ordinary-file mover (which deliberately excludes task control files).
      const data = await taskBundleRequest(apiBaseUrl, requestedProject, '');
      const tasks: Array<{ action_id: string; root_dir: string; deleted?: boolean; action_version?: number }> = data.tasks || [];
      const task = tasks.find((item) => !item.deleted && item.root_dir === source);
      if (task) {
        const result = await taskBundleRequest(apiBaseUrl, requestedProject, `/${encodeURIComponent(task.action_id)}/move`, 'POST', {
          destination, expected_action_version: task.action_version });
        if (projectRef.current === requestedProject) { message.success(result.file_operation ? "Move queued. File history shows progress." : "Folder moved and task links updated"); taskBundleChanged(); }
      } else {
        if (tasks.some((item) => !item.deleted && item.root_dir.startsWith(source + '/'))) {
          throw new Error("This directory contains task folders. Move each task folder individually.");
        }
        const response = await fetch(`${apiBaseUrl}/api/worker/chat/file-operations`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_path: requestedProject, scope_key: 'project', operation: 'move', path: source, destination }),
        });
        const payload = await response.json();
        if (!response.ok || payload?.code !== 200 || payload.data?.status !== 'pending') {
          throw new Error(payload?.msg || "Unable to prepare move preview");
        }
        if (projectRef.current === requestedProject) setDeletePreview(payload.data);
      }
      if (projectRef.current === requestedProject) setMoveNode(null);
    } catch (err) {
      if (projectRef.current === requestedProject) message.error(err instanceof Error ? err.message : String(err));
    } finally {
      if (projectRef.current === requestedProject) setMoving(false);
    }
  };

  const renderTreeTitle = (rawNode: TreeDataNode) => {
    const node = rawNode as ProjectFileNode;
    const mountedPath = mountedPathFor(node.relativePath);
    return (
      <div className="project-files-tree-title" title={mountedPath}>
        <span className="project-files-tree-name">{node.title}</span>
        <span className="project-files-tree-actions">
          {node.isFile ? (
            <Tooltip title="View file">
              <Button
                type="text"
                size="small"
                icon={<EyeOutlined />}
                aria-label={`View ${node.title}`}
                onClick={(event) => {
                  event.stopPropagation();
                  openFile(node);
                }}
              />
            </Tooltip>
          ) : null}
          <Tooltip title={`Copy mounted path:${mountedPath}`}>
            <Button
              type="text"
              size="small"
              icon={<CopyOutlined />}
              aria-label={`Copy ${node.title} mounted path`}
              onClick={(event) => {
                event.stopPropagation();
                void copyMountedPath(node.relativePath);
              }}
            />
          </Tooltip>
          <Dropdown trigger={['click']} menu={{ items: [
            { key: 'move', label: "Move / rename", disabled: moving || !!deletingPath,
              onClick: ({ domEvent }: { domEvent: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement> }) => {
                domEvent.stopPropagation(); setMoveNode(node); setMoveDestination(node.relativePath);
              } },
            { key: 'trash', label: "Delete", danger: true,
            icon: <DeleteOutlined />, disabled: !!deletingPath, onClick: ({ domEvent }) => {
              domEvent.stopPropagation(); void proposeDelete(node);
            } }] }}>
            <Button type="text" size="small" icon={<MoreOutlined />} loading={deletingPath === node.relativePath}
              data-bio-help="canvas.fileActions"
              aria-label={`${node.title} more actions`} onClick={(event) => event.stopPropagation()}
              onDoubleClick={(event) => event.stopPropagation()} />
          </Dropdown>
        </span>
      </div>
    );
  };

  if (!projectPath) return null;

  return (
    <div className={`project-files-float${open ? ' open' : ''}`}>
      <Modal open={!!moveNode} title="Move / rename" okText="Confirm" cancelText="Cancel"
        confirmLoading={moving} onOk={() => void moveFolder()} onCancel={() => { if (!moving) setMoveNode(null); }}>
        <p>Current location: {moveNode?.relativePath}</p>
        <Input aria-label="New location" value={moveDestination} onChange={(event) => setMoveDestination(event.target.value)} />
        <p>Enter a new path within the project. The entire task folder moves while retaining its task number, history, and result links.</p>
      </Modal>
      {deletePreview && <FileChangePanel api={apiBaseUrl} project={projectPath} scope="project"
        previewOnly initialPreview={deletePreview} onPreviewClose={() => setDeletePreview(null)} />}
      <Modal open={historyOpen} width={1000} title="File history" footer={null} onCancel={() => setHistoryOpen(false)} destroyOnClose>
        {historyOpen && <FileChangePanel api={apiBaseUrl} project={projectPath} scope="project" history />}
      </Modal>
      {open ? (
        <div className="project-files-float-panel">
          <div className="project-files-float-header">
            <div className="project-files-float-title">
              <FolderOpenOutlined />
              <span title={projectPath}>{projectName}</span>
            </div>
            <div className="project-files-float-actions">
              <TaskBundleManager apiBaseUrl={apiBaseUrl} projectPath={projectPath} />
              <Button data-bio-help="canvas.fileHistory" type="text" size="small" onClick={() => setHistoryOpen(true)}>File history</Button>
              <Button data-bio-help="canvas.refreshFiles" aria-label="Refresh directory" type="text" size="small"
                icon={<ReloadOutlined spin={loading} />} onClick={() => void refreshRoot(false, true)} />
              <Tooltip title="Close">
                <Button type="text" size="small" icon={<CloseOutlined />} onClick={() => setOpen(false)} />
              </Tooltip>
            </div>
          </div>
          <div className="project-files-float-path" title={mountedRoot}>
            <span>{mountedRoot}</span>
            <Tooltip title="Copy project mount path">
              <Button
                type="text"
                size="small"
                icon={<CopyOutlined />}
                aria-label="Copy project mount path"
                onClick={() => void copyMountedPath()}
              />
            </Tooltip>
          </div>
          <div className="project-files-float-body" ref={body}>
            {error && <div className="project-files-float-error">{error} <Button size="small" onClick={() => void refreshRoot()}>Retry</Button></div>}
            {loading && treeData.length === 0 ? (
              <div className="project-files-float-empty"><Spin size="small" /></div>
            ) : treeData.length === 0 ? (
              !error && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="This project folder is empty" />
            ) : (
              <Tree.DirectoryTree
                height={treeHeight}
                virtual
                showIcon
                blockNode
                expandAction="doubleClick"
                treeData={treeData}
                loadedKeys={loadedKeys}
                expandedKeys={expandedKeys}
                onExpand={(keys) => {
                  expanded.current = keys.map(String);
                  setExpandedKeys(expanded.current);
                  saveView(projectPath, { folders: expanded.current.slice(0, 36) });
                }}
                titleRender={renderTreeTitle}
                loadData={(treeNode) => loadChildren(treeNode as unknown as ProjectFileNode)}
                onSelect={(_keys, info) => openFile(info.node as unknown as ProjectFileNode)}
              />
            )}
          </div>
        </div>
      ) : (
        <Button
          data-bio-help="canvas.files"
          className="project-files-float-trigger"
          type="primary"
          shape="circle"
          icon={<FolderOpenOutlined />}
          aria-label="Open project files"
          onClick={() => setOpen(true)}
        />
      )}
    </div>
  );
};

export default ProjectFilesFloatPanel;
