import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Collapse, Spin, Tag } from 'antd';
import TaskRunToolbar, { TaskCardCommand } from './TaskRunToolbar';
import TaskText from './TaskText';
import TaskResultHistory from './TaskResultHistory';
import TaskPhaseContent from './TaskPhaseContent';
import CompactPathList from './CompactPathList';
import CopyPathButton from './CopyPathButton';
import { workspaceFilePath } from '../WorkspaceFilePath';
import { taskPlanVersion } from '../TaskUpdateUtils';
import { taskCardState, taskStartIssue } from '../TaskCardPresentation';
import {
  EyeOutlined,
  FileOutlined,
  FolderOutlined,
  FolderOpenOutlined,
} from '@ant-design/icons';
import type {
  ExecutionActionOutputFile,
  ExecutionSessionAction,
  WorkflowArtifact,
} from '../BioLabTypes';

export interface ExecutionActionCardProps {
  command?: TaskCardCommand;
  action: ExecutionSessionAction;
  executionSessionId?: string;
  confirming?: boolean;
  apiBaseUrl?: string;
  currentFolder?: string;
  onConfirm?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>;
  onCancel?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>;
  onStop?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>;
  onOpenArtifactPreview?: (artifact: WorkflowArtifact) => void | Promise<void>;
  onShowToolCalls?: () => void;
}

const cleanStatus = (value?: string | null): string => String(value || '').trim().toLowerCase();

const basename = (path: string): string => {
  const normalized = String(path || '').replace(/\\/g, '/').replace(/\/+$/, '');
  return normalized.split('/').pop() || normalized;
};

const normalizeDisplayPath = (value: string): string => String(value || '').trim().replace(/\\/g, '/');


const formatBytes = (raw?: number): string => {
  const bytes = Number(raw || 0);
  if (!Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
};

const uniqueFiles = (files: ExecutionActionOutputFile[]): ExecutionActionOutputFile[] => {
  const seen = new Set<string>();
  return files.filter((item) => {
    const path = String(item?.path || '').trim();
    if (!path || seen.has(path)) return false;
    seen.add(path);
    return true;
  });
};

const legacyOutputFiles = (action: ExecutionSessionAction): ExecutionActionOutputFile[] => {
  const paths = [
    ...(Array.isArray(action.output_files) ? action.output_files : []),
    ...(Array.isArray(action.result_digest?.artifacts) ? action.result_digest?.artifacts || [] : []),
    action.notebook_path || '',
  ];
  return uniqueFiles(paths.map((path) => ({ path: String(path || '').trim() })));
};

interface OutputDirectoryNode {
  name: string;
  path: string;
  directories: OutputDirectoryNode[];
  files: ExecutionActionOutputFile[];
}

interface MutableOutputDirectoryNode {
  name: string;
  path: string;
  directories: Map<string, MutableOutputDirectoryNode>;
  files: ExecutionActionOutputFile[];
}

const bundleRelativePath = (value: string, rootPath: string): string => {
  const normalized = normalizeDisplayPath(value).replace(/^\.\//, '').replace(/\/+$/, '');
  const normalizedRoot = normalizeDisplayPath(rootPath).replace(/^\.\//, '').replace(/\/+$/, '');
  if (normalizedRoot && normalized.startsWith(`${normalizedRoot}/`)) {
    return normalized.slice(normalizedRoot.length + 1);
  }
  return normalized;
};

export const buildOutputTree = (
  directories: string[],
  files: ExecutionActionOutputFile[],
  rootPath: string,
): OutputDirectoryNode => {
  const root: MutableOutputDirectoryNode = {
    name: basename(rootPath) || "Output files",
    path: normalizeDisplayPath(rootPath),
    directories: new Map(),
    files: [],
  };

  const ensureDirectory = (rawPath: string): MutableOutputDirectoryNode => {
    const relativePath = bundleRelativePath(rawPath, rootPath);
    const parts = relativePath.split('/').map((part) => part.trim()).filter(Boolean);
    let current = root;
    const pathParts: string[] = [];
    parts.forEach((part) => {
      pathParts.push(part);
      let child = current.directories.get(part);
      if (!child) {
        child = {
          name: part,
          path: pathParts.join('/'),
          directories: new Map(),
          files: [],
        };
        current.directories.set(part, child);
      }
      current = child;
    });
    return current;
  };

  directories.forEach((directory) => {
    if (String(directory || '').trim()) ensureDirectory(directory);
  });
  files.forEach((file) => {
    const relativePath = bundleRelativePath(
      String(file.relative_path || file.path || '').trim(),
      rootPath,
    );
    const parts = relativePath.split('/').map((part) => part.trim()).filter(Boolean);
    const fileName = parts.pop() || file.name || basename(file.path);
    const directory = parts.length > 0 ? ensureDirectory(parts.join('/')) : root;
    directory.files.push({ ...file, name: file.name || fileName, relative_path: relativePath });
  });

  const freeze = (node: MutableOutputDirectoryNode): OutputDirectoryNode => ({
    name: node.name,
    path: node.path,
    directories: Array.from(node.directories.values())
      .sort((left, right) => left.name.localeCompare(right.name, 'en'))
      .map(freeze),
    files: [...node.files].sort((left, right) => (
      String(left.name || basename(left.path)).localeCompare(
        String(right.name || basename(right.path)),
        'en',
      )
    )),
  });
  return freeze(root);
};

const outputNodeItemCount = (node: OutputDirectoryNode): number => (
  node.files.length
  + node.directories.reduce((total, child) => total + outputNodeItemCount(child), 0)
);

export const OutputFileRow = ({
  file,
  onOpen,
  previewEnabled,
  projectPath,
}: {
  file: ExecutionActionOutputFile;
  onOpen: (file: ExecutionActionOutputFile) => void;
  previewEnabled: boolean;
  projectPath: string;
}) => (
  <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', alignItems: 'center',
    border: '1px solid #e2e8f0', borderRadius: 7, background: '#fff', paddingRight: 4, minWidth: 0 }}>
  <button
    type="button"
    className="nodrag nopan"
    onClick={() => onOpen(file)}
    disabled={!previewEnabled}
    title={file.path}
    style={{
      display: 'grid',
      gridTemplateColumns: '18px minmax(0, 1fr) auto',
      gap: 7,
      alignItems: 'center',
      width: '100%',
      border: 0,
      borderRadius: 7,
      background: '#fff',
      padding: '7px 8px',
      color: '#334155',
      cursor: previewEnabled ? 'pointer' : 'default',
      textAlign: 'left',
    }}
  >
    <FileOutlined style={{ color: '#64748b' }} />
    <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
      {file.name || basename(file.path)}
    </span>
    <span style={{ color: '#64748b', fontSize: 10, whiteSpace: 'nowrap' }}>
      {formatBytes(file.size_bytes)} {previewEnabled ? <EyeOutlined /> : null}
    </span>
  </button>
  <CopyPathButton path={workspaceFilePath(file.path, projectPath)} />
  </div>
);

export const OutputDirectoryBranch = ({
  node,
  onOpen,
  previewEnabled,
  rootPath,
  projectPath,
}: {
  node: OutputDirectoryNode;
  onOpen: (file: ExecutionActionOutputFile) => void;
  previewEnabled: boolean;
  rootPath: string;
  projectPath: string;
}) => (
  <details style={{ border: '1px solid #e2e8f0', borderRadius: 7, background: '#f8fafc' }}>
    <summary
      title={node.path}
      style={{
        display: 'grid',
        gridTemplateColumns: '18px minmax(0, 1fr) auto auto',
        gap: 7,
        alignItems: 'center',
        padding: '7px 8px',
        color: '#475569',
        cursor: 'pointer',
        listStyle: 'none',
      }}
    >
      <FolderOutlined style={{ color: '#2563eb' }} />
      <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
        {node.name}/
      </span>
      <span style={{ color: '#94a3b8', fontSize: 10, whiteSpace: 'nowrap' }}>
        {outputNodeItemCount(node)}  items
      </span>
      <CopyPathButton path={`${workspaceFilePath(rootPath, projectPath)}/${node.path}`} />
    </summary>
    <div style={{ display: 'grid', gap: 6, padding: '0 7px 7px 18px' }}>
      {node.directories.map((directory) => (
        <OutputDirectoryBranch
          key={directory.path}
          node={directory}
          onOpen={onOpen}
          previewEnabled={previewEnabled}
          rootPath={rootPath}
          projectPath={projectPath}
        />
      ))}
      {node.files.map((file) => (
        <OutputFileRow
          key={file.path}
          file={file}
          onOpen={onOpen}
          previewEnabled={previewEnabled}
          projectPath={projectPath}
        />
      ))}
      {node.directories.length === 0 && node.files.length === 0 ? (
        <div style={{ color: '#94a3b8', fontSize: 11, padding: '2px 1px' }}>Empty folder</div>
      ) : null}
    </div>
  </details>
);

const ExecutionActionCard = ({
  action: latestAction,
  executionSessionId = '',
  confirming = false,
  apiBaseUrl = '',
  currentFolder = '',
  onConfirm,
  onOpenArtifactPreview,
  onShowToolCalls,
  command,
}: ExecutionActionCardProps) => {
  const [historicalAction, setHistoricalAction] = useState<ExecutionSessionAction | null>(null);
  const action = historicalAction || latestAction;
  const lifecycle = cleanStatus(action.status);
  const view = taskCardState(action);
  const isPostRun = view.phase === 'after';
  const startIssue = taskStartIssue(action);
  const bundle = action.output_bundle || null;
  const scopedOutput = action.authority === 'mapcore' && !!action.execution_run_id && !historicalAction;
  const recordedRootPath = String(bundle?.root_path || action.output_dir || '').trim();
  // Polling returns new arrays even when nothing changed. Keep the expanded
  // file tree and in-flight request stable until actual content/run changes.
  const fileSignature = JSON.stringify(bundle?.files || []);
  const directorySignature = JSON.stringify(bundle?.directories || []);
  const fallbackSignature = JSON.stringify([action.output_files, action.result_digest?.artifacts, action.notebook_path]);
  const standardBundleDirectories = useMemo(
    () => !scopedOutput && Number(action.output_layout_version || 0) >= 1
      ? ['plots', 'tables', 'scripts', 'objects']
      : [],
    [action.output_layout_version, scopedOutput],
  );
  const providedBundleFiles = useMemo(
    () => scopedOutput ? [] : uniqueFiles(Array.isArray(bundle?.files) ? bundle?.files || [] : []),
    [fileSignature, scopedOutput],
  );
  const providedBundleDirectories = useMemo(
    () => Array.from(new Set([
      ...standardBundleDirectories,
      ...(!scopedOutput && Array.isArray(bundle?.directories) ? bundle?.directories || [] : []),
    ].map((item) => String(item || '').trim()).filter(Boolean))),
    [directorySignature, standardBundleDirectories, scopedOutput],
  );
  const fallbackFiles = useMemo(() => scopedOutput ? [] : legacyOutputFiles(action), [fallbackSignature, scopedOutput]);
  const bundleRequest = useRef(0);
  const [bundleFiles, setBundleFiles] = useState<ExecutionActionOutputFile[]>(
    providedBundleFiles.length > 0 ? providedBundleFiles : fallbackFiles,
  );
  const [bundleDirectories, setBundleDirectories] = useState<string[]>(providedBundleDirectories);
  const [bundleLoading, setBundleLoading] = useState(false);
  const [bundleLoaded, setBundleLoaded] = useState(!recordedRootPath);
  const [bundleError, setBundleError] = useState('');
  const [localConfirming, setLocalConfirming] = useState(false);

  useEffect(() => {
    bundleRequest.current += 1;
    setBundleFiles(providedBundleFiles.length > 0 ? providedBundleFiles : fallbackFiles);
    setBundleDirectories(providedBundleDirectories);
    // A task action may only carry representative files. When a root is present,
    // expand it through the guarded API so chat and canvas show the real directory.
    // Historical files are pinned evidence, not a fresh browse of a directory
    // which may now contain another Run's results.
    setBundleLoaded(!!historicalAction || !recordedRootPath);
    setBundleLoading(false);
    setBundleError('');
    return () => { bundleRequest.current += 1; };
  }, [action.action_id, action.execution_run_id, action.version, !!historicalAction, recordedRootPath, bundle?.file_count, fallbackFiles, providedBundleDirectories, providedBundleFiles]);

  const loadOutputBundle = useCallback(async () => {
    const rootPath = recordedRootPath;
    if (historicalAction || bundleLoaded || bundleLoading || !rootPath || !currentFolder) return;
    const request = ++bundleRequest.current;
    setBundleLoading(true);
    setBundleError('');
    try {
      const query = new URLSearchParams({ project_path: currentFolder, root_path: rootPath, action_id: action.task_root_dir ? action.action_id : '',
        ...(action.authority === 'mapcore' && action.execution_run_id ? { run_id: action.execution_run_id } : {}) });
      const response = await fetch(`${apiBaseUrl}/api/files/output-bundle?${query.toString()}`);
      const payload = await response.json().catch(() => null);
      if (request !== bundleRequest.current) return;
      if (!response.ok || (payload?.code != null && Number(payload.code) !== 200)) {
        throw new Error(String(payload?.msg || payload?.message || `Request failed (${response.status})`));
      }
      const data = payload?.data || payload || {};
      const files = Array.isArray(data.files)
        ? data.files
          .map((item: any) => ({
            name: String(item?.name || '').trim() || undefined,
            path: String(item?.path || '').trim(),
            relative_path: String(item?.relative_path || '').trim() || undefined,
            directory: String(item?.directory || '').trim() || undefined,
            media_type: String(item?.media_type || '').trim() || undefined,
            size_bytes: Number(item?.size_bytes || 0),
            previewable: typeof item?.previewable === 'boolean' ? item.previewable : undefined,
          }))
          .filter((item: ExecutionActionOutputFile) => !!item.path)
        : [];
      setBundleFiles(uniqueFiles(files));
      setBundleDirectories(Array.from(new Set([
        ...standardBundleDirectories,
        ...(Array.isArray(data.directories) ? data.directories : []),
      ].map((item) => String(item || '').trim()).filter(Boolean))));
      setBundleLoaded(true);
    } catch (error) {
      if (request === bundleRequest.current) setBundleError(error instanceof Error ? error.message : "Unable to read the output directory");
    } finally {
      if (request === bundleRequest.current) setBundleLoading(false);
    }
  }, [apiBaseUrl, action.action_id, action.task_root_dir, action.execution_run_id, action.authority, !!historicalAction, recordedRootPath, bundleLoaded, bundleLoading, currentFolder, standardBundleDirectories]);

  const openArtifact = (file: ExecutionActionOutputFile) => {
    if (!onOpenArtifactPreview || !file.path) return;
    void onOpenArtifactPreview({
      id: 0,
      run_id: 0,
      node_id: action.action_id,
      path: file.path,
      media_type: file.media_type,
      size_bytes: file.size_bytes,
    });
  };
  const openInput = onOpenArtifactPreview ? (path: string) => {
    const relative = path.replace(/^\/workspace\/project_data\//, '');
    openArtifact({path: currentFolder && !relative.startsWith('/') && !/^[A-Za-z]:/.test(relative)
      ? currentFolder.replace(/\/+$/, '') + '/' + relative : relative});
  } : undefined;

  const hasRelocatedFiles = bundleFiles.some((file) => !normalizeDisplayPath(file.path).startsWith(normalizeDisplayPath(recordedRootPath).replace(/\/+$/, '') + '/'));
  const rootPath = hasRelocatedFiles ? 'outputs' : recordedRootPath;
  const outputTree = useMemo(
    () => buildOutputTree(hasRelocatedFiles ? [] : bundleDirectories, bundleFiles, rootPath),
    [bundleDirectories, bundleFiles, rootPath],
  );

  return (
    <section className="execution-action-card" data-execution-action-id={action.action_id} data-task-phase={view.phase}
      style={{ border: '1px solid #e2e8f0', borderRadius: 10, background: '#fff', padding: 12, display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 12, minWidth: 0, overflowWrap: 'anywhere' }}>
      <header style={{ display: 'grid', gap: 6 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span style={{ color: '#64748b', fontSize: 12 }}>{action.task_no || 'Task'} · v{taskPlanVersion(action)}</span>
          {view.phase === 'before' && <Tag color={view.color} style={{ marginInlineEnd: 0 }}>{view.label}</Tag>}
          <span style={{ color: '#64748b', fontSize: 12 }}>{action.specialist_name || 'Specialist'}</span>
          {historicalAction && <span style={{ color: '#64748b', fontSize: 12 }}>Historical result</span>}
        </div>
        <div style={{ fontWeight: 600, color: '#0f172a' }}>{action.title}</div>
        {isPostRun && <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
          <span><strong>Status</strong> · <Tag color={view.color} style={{ marginInlineEnd: 0 }}>{action.status === 'completed' ? 'Succeeded' : view.label}</Tag></span>
        </div>}
      </header>

      <TaskPhaseContent key={action.action_id + ':' + action.execution_run_id + ':' + action.version}
        action={action} onShowToolCalls={onShowToolCalls} apiBaseUrl={apiBaseUrl} projectPath={currentFolder}
        onOpenInput={openInput} />

      {isPostRun && <div style={{ display: 'grid', gap: 12, fontSize: 13, color: '#334155' }}>
        <div><span data-bio-help="canvas.inputs"><strong>Input</strong></span>{action.inputs.length > 0 ? <CompactPathList paths={action.inputs}
          apiBaseUrl={apiBaseUrl} projectPath={currentFolder} onOpenPath={openInput} /> : <div>No inputs recorded for this run.</div>}</div>
        <div style={{ display: 'grid', gap: 6 }}>
          <span data-bio-help="canvas.outputs"><strong>Output</strong></span>
          {!rootPath && bundleFiles.length === 0 ? <span>No output files recorded.</span> : (
            <Collapse size="small" onChange={activeKeys => {
              const keys = Array.isArray(activeKeys) ? activeKeys : [activeKeys];
              if (keys.includes('outputs')) void loadOutputBundle();
            }} items={[{
              key: 'outputs',
              extra: rootPath ? <CopyPathButton path={workspaceFilePath(rootPath, currentFolder)} /> : undefined,
              label: <span style={{ display: 'inline-flex', alignItems: 'flex-start', gap: 6, minWidth: 0 }}>
                <FolderOpenOutlined style={{ marginTop: 3 }} />
                <span style={{ overflowWrap: 'anywhere' }}>{rootPath || `${bundleFiles.length} files`}</span>
              </span>,
              children: <div style={{ display: 'grid', gap: 6 }}>
                {bundleLoading && <Spin size="small" />}
                {bundleError && <div role="alert" style={{ color: '#b91c1c' }}>{bundleError}</div>}
                {!bundleLoading && bundleFiles.length === 0 && <div>No files found in the output directory.</div>}
                {outputTree.directories.map(directory => <OutputDirectoryBranch key={directory.path} node={directory}
                  onOpen={openArtifact} previewEnabled={!!onOpenArtifactPreview} rootPath={rootPath} projectPath={currentFolder} />)}
                {outputTree.files.map(file => <OutputFileRow key={file.path} file={file}
                  onOpen={openArtifact} previewEnabled={!!onOpenArtifactPreview} projectPath={currentFolder} />)}
                {bundle?.truncated && <div style={{ color: '#b45309' }}>The file list has been truncated.</div>}
              </div>,
            }]} />
          )}
        </div>
        <TaskResultHistory key={action.action_id + ':' + action.execution_run_id}
          apiBaseUrl={apiBaseUrl} projectPath={currentFolder} actionId={action.action_id}
          runId={action.authority === 'mapcore' ? action.execution_run_id || '' : ''} />
      </div>}

      {lifecycle === 'awaiting_confirmation' && startIssue && <div role="status" style={{ color: '#b45309', fontSize: 12 }}>{startIssue}</div>}
      <TaskRunToolbar action={latestAction} apiBaseUrl={apiBaseUrl} projectPath={currentFolder}
        executionSessionId={executionSessionId} onSelect={setHistoricalAction} command={command}
        startDisabled={!!taskStartIssue(latestAction) || confirming || localConfirming}
        startLoading={confirming || localConfirming}
        onRun={onConfirm && executionSessionId ? async next => {
          const issue = taskStartIssue(next);
          if (issue) throw new Error(issue);
          setLocalConfirming(true);
          try { await onConfirm(next, executionSessionId); }
          finally { setLocalConfirming(false); }
        } : undefined} />
    </section>
  );
};

export default ExecutionActionCard;
