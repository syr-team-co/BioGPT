import React from 'react';
import {
  CheckCircleOutlined,
  FolderOpenOutlined,
  LoadingOutlined,
  PlayCircleOutlined,
  SearchOutlined,
  SyncOutlined,
  ToolOutlined,
} from '@ant-design/icons';
import { Collapse, Descriptions, Space, Tag, Tooltip, Typography } from 'antd';
import ExecutionActionCard from './components/ExecutionActionCard';
import {
  deriveExecutionActionProjectionStatuses,
  normalizeExecutionSessionAction,
} from './BioLabRuntimeUtils';
import type {
  ExecutionSessionAction,
  SharePackFileRef,
  StrategyNode,
  ToolCallInfo,
  WorkflowArtifact,
} from './BioLabTypes';

const { Paragraph } = Typography;

const renderCompactList = (items?: string[] | null) => {
  const values = Array.isArray(items) ? items.map((item) => String(item || '').trim()).filter(Boolean) : [];
  if (values.length === 0) return <span style={{ color: '#ccc' }}>None</span>;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      {values.map((item, index) => (
        <div key={`${item}-${index}`} style={{ lineHeight: 1.35 }}>{item}</div>
      ))}
    </div>
  );
};

export const normalizeUiPath = (rawPath?: string | null): string => {
  const text = String(rawPath || '').trim();
  if (!text) return '';
  return text.replace(/\\/g, '/').replace(/\/{2,}/g, '/');
};

export const getPathBaseName = (rawPath?: string | null): string => {
  const normalized = normalizeUiPath(rawPath).replace(/\/$/, '');
  if (!normalized) return '';
  const parts = normalized.split('/');
  return parts[parts.length - 1] || normalized;
};

export const resolveProjectFilePath = (projectPath: string, rawPath?: string | null): string => {
  const project = normalizeUiPath(projectPath).replace(/\/$/, '');
  const value = normalizeUiPath(rawPath).trim();
  if (!value) return '';
  const filesRootMatch = project.match(/^(.*\/files)(?:\/.*)?$/i);
  const filesRoot = filesRootMatch ? filesRootMatch[1] : '';
  if (value === '/app/files' || value === '/workspace/files') {
    return filesRoot || value;
  }
  if (value.startsWith('/app/files/') || value.startsWith('/workspace/files/')) {
    if (filesRoot) {
      const suffix = value.replace(/^\/(?:app|workspace)\/files\/?/, '');
      return suffix ? `${filesRoot}/${suffix}` : filesRoot;
    }
    return value;
  }
  if (/^[a-zA-Z]:\//.test(value) || value.startsWith('/mnt/') || (value.startsWith('/') && !value.startsWith('./'))) {
    return value;
  }
  if (!project) return value;
  if (value.startsWith('./')) {
    return `${project}/${value.slice(2)}`;
  }
  return `${project}/${value.replace(/^\/+/, '')}`;
};

export const collectSharePackFileRefs = (
  nodes: any[],
  out: Record<string, SharePackFileRef> = {},
): Record<string, SharePackFileRef> => {
  const items = Array.isArray(nodes) ? nodes : [];
  items.forEach((node) => {
    const normalizedPath = normalizeUiPath(node?.path);
    if (normalizedPath && String(node?.metaSource || '').trim() === 'imported_biopack') {
      out[normalizedPath] = {
        metaSource: 'imported_biopack',
        importPackId: String(node?.importPackId || '').trim() || undefined,
        sourceSha256: String(node?.sourceSha256 || '').trim() || undefined,
      };
    }
    if (Array.isArray(node?.dirList) && node.dirList.length > 0) {
      collectSharePackFileRefs(node.dirList, out);
    }
  });
  return out;
};

const resolveTreeNodeTitle = (node: any): string => {
  const rawName = String(node?.name || '').trim();
  if (rawName && !/^[A-Za-z]:[\\/]/.test(rawName) && !rawName.includes('/') && !rawName.includes('\\')) {
    return rawName;
  }
  return getPathBaseName(node?.path) || rawName || 'Untitled';
};

export const formatProjectTreeNodes = (nodes: any[]): any[] => {
  const items = Array.isArray(nodes) ? nodes : [];
  return items
    .filter((node) => {
      const name = String(node?.name || '').trim();
      return !!name && !name.startsWith('.') && name !== '__pycache__';
    })
    .map((node) => {
      const isDirectory = !node?.isFile;
      const normalizedPath = normalizeUiPath(node?.path);
      return {
        title: resolveTreeNodeTitle(node),
        value: normalizedPath,
        key: normalizedPath,
        children: node?.dirList && node.dirList.length > 0 ? formatProjectTreeNodes(node.dirList) : [],
        isLeaf: !isDirectory,
        selectable: isDirectory,
        disabled: !isDirectory,
      };
    })
    .sort((a, b) => {
      const aDir = !a?.isLeaf;
      const bDir = !b?.isLeaf;
      if (aDir !== bDir) return aDir ? -1 : 1;
      return String(a?.title || '').localeCompare(String(b?.title || ''), undefined, { sensitivity: 'base' });
    });
};

export const getResponsiveOverlayWidth = (preferred: number, min = 360, horizontalPadding = 32): number => {
  if (typeof window === 'undefined') return preferred;
  const maxUsable = Math.max(min, window.innerWidth - horizontalPadding);
  return Math.max(min, Math.min(preferred, maxUsable));
};

const TOOL_ICON_MAP: Record<string, React.ReactNode> = {
  scan_project: <FolderOpenOutlined />,
  get_file_tree: <FolderOpenOutlined />,
  get_meta_text: <SearchOutlined />,
  update_meta: <SyncOutlined />,
  execute_next_task: <PlayCircleOutlined />,
};

const TOOL_LABEL_MAP: Record<string, string> = {
  scan_project: 'Scan Project',
  get_file_tree: 'File Tree',
  get_meta_text: 'View Notes',
  update_meta: 'Update Notes',
  execute_next_task: 'Execute Next Step',
};

export const ToolCallCard = ({ toolCall }: { toolCall: ToolCallInfo }) => {
  const icon = TOOL_ICON_MAP[toolCall.name] || <ToolOutlined />;
  const label = TOOL_LABEL_MAP[toolCall.name] || toolCall.name;
  const isCalling = toolCall.status === 'calling';
  const argsStr = Object.keys(toolCall.arguments).length > 0
    ? Object.entries(toolCall.arguments).map(([k, v]) => `${k}: ${v}`).join(', ')
    : '';

  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '6px 12px',
        margin: '4px 0',
        background: isCalling ? 'rgba(24, 144, 255, 0.1)' : 'rgba(82, 196, 26, 0.1)',
        border: `1px solid ${isCalling ? 'rgba(24, 144, 255, 0.3)' : 'rgba(82, 196, 26, 0.3)'}`,
        borderRadius: 8,
        fontSize: 12,
        transition: 'all 0.3s',
      }}
    >
      <span style={{ fontSize: 14, color: isCalling ? '#1890ff' : '#52c41a' }}>
        {isCalling ? <LoadingOutlined spin /> : <CheckCircleOutlined />}
      </span>
      <span style={{ color: '#666', fontSize: 14 }}>{icon}</span>
      <span style={{ fontWeight: 500, color: '#333' }}>{label}</span>
      {argsStr ? (
        <span style={{ color: '#999999', fontFamily: 'monospace', fontSize: 11 }}>
          ({argsStr})
        </span>
      ) : null}
      {toolCall.result && !isCalling ? (
        <Tooltip
          title={<pre style={{ maxHeight: 300, overflow: 'auto', fontSize: 11, whiteSpace: 'pre-wrap', margin: 0 }}>{toolCall.result}</pre>}
          placement="bottomLeft"
        >
          <Tag color="green" style={{ cursor: 'pointer', marginLeft: 'auto' }}>View Result</Tag>
        </Tooltip>
      ) : null}
    </div>
  );
};

export const renderSharePackPathTag = (
  currentFolder: string,
  pathValue: string,
  sharePackFileMap: Record<string, SharePackFileRef>,
  color: string,
) => {
  const resolved = resolveProjectFilePath(currentFolder, pathValue);
  const info = sharePackFileMap[resolved];
  if (!info) return null;
  return (
    <Tooltip
      title={
        <div style={{ maxWidth: 320 }}>
          <div><strong>Imported via Share Pack</strong></div>
          {info.importPackId ? <div>Pack ID: {info.importPackId}</div> : null}
          {info.sourceSha256 ? <div>SHA256: {info.sourceSha256}</div> : null}
        </div>
      }
    >
      <Tag color={color} style={{ marginInlineEnd: 0 }}>
        Share Pack
      </Tag>
    </Tooltip>
  );
};

const getNodeSharePackRefs = (
  currentFolder: string,
  rawPaths: string[] | undefined,
  sharePackFileMap: Record<string, SharePackFileRef>,
): Array<{ path: string; info: SharePackFileRef }> => {
  const refs = new Map<string, { path: string; info: SharePackFileRef }>();
  (rawPaths || []).forEach((rawPath) => {
    const resolved = resolveProjectFilePath(currentFolder, rawPath);
    const info = sharePackFileMap[resolved];
    if (!resolved || !info || refs.has(resolved)) return;
    refs.set(resolved, { path: rawPath, info });
  });
  return Array.from(refs.values());
};

export const renderNodeSharePackSummaryTags = (
  currentFolder: string,
  step: StrategyNode,
  sharePackFileMap: Record<string, SharePackFileRef>,
) => {
  const inputRefs = getNodeSharePackRefs(currentFolder, step.inputs, sharePackFileMap);
  const outputRefs = getNodeSharePackRefs(currentFolder, step.outputs, sharePackFileMap);
  if (inputRefs.length === 0 && outputRefs.length === 0) return null;

  return (
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 8 }}>
      {inputRefs.length > 0 ? (
        <Tooltip
          title={
            <div style={{ maxWidth: 320 }}>
              <div><strong>Share Pack Inputs</strong></div>
              {inputRefs.map(({ path, info }) => (
                <div key={`input:${path}`}>
                  {path}
                  {info.importPackId ? ` | ${info.importPackId}` : ''}
                </div>
              ))}
            </div>
          }
        >
          <Tag color="purple" style={{ marginInlineEnd: 0, fontSize: 11, paddingInline: 6 }}>
            Share Pack Inputs {inputRefs.length}
          </Tag>
        </Tooltip>
      ) : null}
      {outputRefs.length > 0 ? (
        <Tooltip
          title={
            <div style={{ maxWidth: 320 }}>
              <div><strong>Share Pack Outputs</strong></div>
              {outputRefs.map(({ path, info }) => (
                <div key={`output:${path}`}>
                  {path}
                  {info.importPackId ? ` | ${info.importPackId}` : ''}
                </div>
              ))}
            </div>
          }
        >
          <Tag color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11, paddingInline: 6 }}>
            Share Pack Outputs {outputRefs.length}
          </Tag>
        </Tooltip>
      ) : null}
    </div>
  );
};

export const renderPlanDetails = (
  step: any,
  currentFolder: string,
  sharePackFileMap: Record<string, SharePackFileRef>,
  apiBaseUrl = '',
  onOpenArtifactPreview?: (artifact: WorkflowArtifact) => void | Promise<void>,
  onConfirmExecutionAction?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>,
  onCancelExecutionAction?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>,
  onStopExecutionAction?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>,
  onShowToolCalls?: () => void,
) => {
  const taskResult = step.task_scientific_result && typeof step.task_scientific_result === 'object'
    ? step.task_scientific_result
    : {};
  const isPartial = taskResult.completion_state === 'partial';
  const completedWork = Array.isArray(taskResult.completed_work) ? taskResult.completed_work : [];
  const outputs = Array.isArray(step.outputs) ? step.outputs.filter(Boolean) : [];
  const inputItems = Array.isArray(step.resolved_input_manifest?.items)
    ? step.resolved_input_manifest.items
    : [];
  const artifactCount = Math.max(
    Number(taskResult.artifact_count || 0),
    outputs.length,
    completedWork.length,
  );
  const question = String(step.scientific_question || step.objective || '').trim();
  const statementEvidence = Array.isArray(taskResult.evidence)
    ? taskResult.evidence.filter((item: any) => item?.kind === 'statement' && item?.summary).slice(0, 3)
    : [];

  if (String(step?.type || '').trim().toLowerCase() === 'execution_action') {
    const projectedStatuses = deriveExecutionActionProjectionStatuses(step);
    const rawDigest = step.result_digest && typeof step.result_digest === 'object'
      ? step.result_digest
      : {};
    const legacyCompletionState = String(taskResult.completion_state || '').trim().toLowerCase();
    const legacyGoalStatus = String(
      rawDigest.goal_status
      || taskResult.task_aim_status
      || (legacyCompletionState === 'complete'
        ? 'met'
        : legacyCompletionState === 'partial'
          ? 'partially_met'
          : ''),
    ).trim().toLowerCase();
    const effectiveDigest = {
      ...rawDigest,
      direct_answer: String(
        rawDigest.direct_answer
        || taskResult.direct_answer
        || taskResult.answer
        || '',
      ).trim(),
      key_observations: Array.isArray(rawDigest.key_observations)
        ? rawDigest.key_observations
        : (Array.isArray(taskResult.key_observations) ? taskResult.key_observations : []),
      limitations: Array.isArray(rawDigest.limitations)
        ? rawDigest.limitations
        : (Array.isArray(taskResult.limitations) ? taskResult.limitations : []),
      goal_status: legacyGoalStatus || undefined,
      next_step: String(rawDigest.next_step || taskResult.next_action || '').trim(),
      artifacts: Array.isArray(rawDigest.artifacts)
        ? rawDigest.artifacts
        : (Array.isArray(taskResult.artifacts) ? taskResult.artifacts : outputs),
    };
    const executionAction = normalizeExecutionSessionAction({
      ...step,
      action_id: step.action_id || step.id,
      version: step.action_version || step.version || 1,
      status: projectedStatuses.lifecycleStatus,
      execution_status: projectedStatuses.executionStatus,
      result_status: projectedStatuses.resultStatus,
      result_digest: effectiveDigest,
      title: step.title || step.task_title || step.label || 'Execution action',
      instruction: step.instruction || step.objective || step.label || 'Execute this action.',
      inputs: Array.isArray(step.inputs) ? step.inputs : [],
      expected_outputs: Array.isArray(step.expected_outputs) ? step.expected_outputs : [],
      completion_criteria: Array.isArray(step.completion_criteria) ? step.completion_criteria : [],
      output_files: Array.isArray(step.output_files)
        ? step.output_files
        : (Array.isArray(step.outputs) ? step.outputs : []),
      output_bundle: step.output_bundle || (
        step.output_dir
          ? {
              root_path: step.output_dir,
              files: (Array.isArray(step.outputs) ? step.outputs : []).map((path: string) => ({ path })),
            }
          : null
      ),
      notebook_path: step.notebook_path || null,
      summary: step.summary || step.execution_summary || '',
      error: step.error || step.error_log || '',
    });
    if (executionAction) {
      return (
        <div style={{ width: '100%', maxHeight: 560, overflowY: 'auto' }}>
          <ExecutionActionCard
            command={step.task_card_command}
            action={executionAction}
            executionSessionId={String(step.execution_session_id || '')}
            apiBaseUrl={apiBaseUrl}
            currentFolder={currentFolder}
            onOpenArtifactPreview={onOpenArtifactPreview}
            onConfirm={onConfirmExecutionAction}
            onCancel={onCancelExecutionAction}
            onStop={onStopExecutionAction}
            onShowToolCalls={onShowToolCalls}
          />
        </div>
      );
    }
  }

  const detailLabelStyle = {
    width: 82,
    minWidth: 82,
    whiteSpace: 'nowrap' as const,
    padding: '6px 7px',
    color: '#64748b',
  };
  const detailContentStyle = {
    padding: '6px 8px',
    wordBreak: 'break-word' as const,
    minWidth: 0,
  };

  const technicalDetails = (
    <Descriptions
      column={1}
      size="small"
      bordered
      labelStyle={detailLabelStyle}
      contentStyle={detailContentStyle}
    >
      <Descriptions.Item label="Specialist">
        {step.selected_worker_name || step.worker_type || 'Unassigned'}
        {Number(step.selected_worker_id || 0) > 0 ? <Tag style={{ marginLeft: 6 }}>#{step.selected_worker_id}</Tag> : null}
      </Descriptions.Item>
      <Descriptions.Item label="Tool">{step.tool || 'Unspecified'}</Descriptions.Item>
      {step.objective ? (
        <Descriptions.Item label="Task Aim">
          <Paragraph ellipsis={{ rows: 3, expandable: true, symbol: "Show more" }} style={{ margin: 0 }}>
            {step.objective}
          </Paragraph>
        </Descriptions.Item>
      ) : null}
      <Descriptions.Item label="Inputs">
        <Space size={4} wrap>
          <Tag color={step.resolved_input_manifest?.status === 'missing' ? 'red' : step.resolved_input_manifest?.status === 'partial' ? 'gold' : 'green'}>
            {inputItems.length || (Array.isArray(step.inputs) ? step.inputs.length : 0)}  items
          </Tag>
          {step.resolved_input_manifest?.status ? <Tag>{step.resolved_input_manifest.status}</Tag> : null}
        </Space>
        {inputItems.length > 0 ? (
          <details style={{ marginTop: 5 }}>
            <summary style={{ cursor: 'pointer', color: '#64748b' }}>View inputs</summary>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 5 }}>
              {inputItems.map((item: any, index: number) => (
                <div key={item.id || `${item.label}-${index}`}>
                  {item.label || item.path || `Input ${index + 1}`}
                  <Tag color={item.status === 'missing' ? 'red' : item.status === 'found' ? 'green' : 'default'} style={{ marginLeft: 5 }}>
                    {item.status || 'declared'}
                  </Tag>
                </div>
              ))}
            </div>
          </details>
        ) : null}
      </Descriptions.Item>
      <Descriptions.Item label="Outputs">
        {outputs.length > 0 ? (
          <details>
            <summary style={{ cursor: 'pointer', color: '#64748b' }}>View all outputs ({outputs.length})</summary>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginTop: 5 }}>
              {outputs.map((path: string) => (
                <div key={path}>
                  {path}
                  {renderSharePackPathTag(currentFolder, path, sharePackFileMap, 'purple')}
                </div>
              ))}
            </div>
          </details>
        ) : <span style={{ color: '#94a3b8' }}>No outputs yet</span>}
      </Descriptions.Item>
      {step.instruction ? (
        <Descriptions.Item label="Instructions">
          <Paragraph ellipsis={{ rows: 4, expandable: true, symbol: "Show more" }} copyable={{ text: step.instruction }} style={{ margin: 0 }}>
            {step.instruction}
          </Paragraph>
        </Descriptions.Item>
      ) : null}
      {step.method_hint ? (
        <Descriptions.Item label="Method">{step.method_hint}</Descriptions.Item>
      ) : null}
      {Array.isArray(step.completion_criteria) && step.completion_criteria.length > 0 ? (
        <Descriptions.Item label="Completion criteria">{renderCompactList(step.completion_criteria)}</Descriptions.Item>
      ) : null}
      {Array.isArray(step.block_conditions) && step.block_conditions.length > 0 ? (
        <Descriptions.Item label="Stop conditions">{renderCompactList(step.block_conditions)}</Descriptions.Item>
      ) : null}
      {step.start_condition ? (
        <Descriptions.Item label="Start conditions">{step.start_condition}</Descriptions.Item>
      ) : null}
      {step.skip_condition ? (
        <Descriptions.Item label="Cancel / redirect">{step.skip_condition}</Descriptions.Item>
      ) : null}
      {Array.isArray(step.reference_links) && step.reference_links.length > 0 ? (
        <Descriptions.Item label="References">
          {step.reference_links.slice(0, 8).map((link: any, index: number) => (
            <div key={`${link.reference_id || 'reference'}-${index}`}>
              {link.reference_id || link.workflow_id || link.workflow_step_id}
            </div>
          ))}
        </Descriptions.Item>
      ) : null}
      {taskResult.verdict_label ? (
        <Descriptions.Item label="Assessment">{taskResult.verdict_label}</Descriptions.Item>
      ) : null}
      {taskResult.finding_impact?.summary ? (
        <Descriptions.Item label="Findings">{taskResult.finding_impact.summary}</Descriptions.Item>
      ) : null}
      {Array.isArray(taskResult.limitations) && taskResult.limitations.length > 0 ? (
        <Descriptions.Item label="Limitations">{renderCompactList(taskResult.limitations)}</Descriptions.Item>
      ) : null}
      {step.reasoning ? (
        <Descriptions.Item label="Planning rationale">{step.reasoning}</Descriptions.Item>
      ) : null}
      {step.execution_summary ? (
        <Descriptions.Item label="Execution summary">{step.execution_summary}</Descriptions.Item>
      ) : null}
      {step.error_log ? (
        <Descriptions.Item label="Error log">
          <div style={{ color: '#ef4444', maxHeight: 120, overflowY: 'auto', fontFamily: 'monospace' }}>
            {step.error_log}
          </div>
        </Descriptions.Item>
      ) : null}
    </Descriptions>
  );

  return (
    <div style={{ width: 430, maxWidth: '100%', maxHeight: 560, overflowY: 'auto', overflowWrap: 'anywhere', fontSize: 11 }}>
      <Descriptions
        column={1}
        size="small"
        bordered
        labelStyle={detailLabelStyle}
        contentStyle={detailContentStyle}
      >
        <Descriptions.Item label="Task">
          <span style={{ fontWeight: 700 }}>{step.step_name || step.label}</span>
        </Descriptions.Item>
        {question ? (
          <Descriptions.Item label="Question to answer">
            <Paragraph ellipsis={{ rows: 3, expandable: true, symbol: "Show more" }} style={{ margin: 0, color: '#334155' }}>
              {question}
            </Paragraph>
          </Descriptions.Item>
        ) : null}
        {taskResult.completed_work_summary ? (
          <Descriptions.Item label="Work completed">
            <div style={{ color: '#334155', lineHeight: 1.5 }}>{taskResult.completed_work_summary}</div>
          </Descriptions.Item>
        ) : null}
        {step.resume_required && step.interruption_message ? (
          <Descriptions.Item label="Run status">
            <div style={{ color: '#92400e', lineHeight: 1.5 }}>{step.interruption_message}</div>
          </Descriptions.Item>
        ) : null}
        {isPartial && (taskResult.remaining_work_summary || taskResult.next_action) ? (
          <Descriptions.Item label="Remaining work">
            <div style={{ color: '#92400e', lineHeight: 1.5 }}>
              {taskResult.remaining_work_summary || taskResult.next_action}
            </div>
          </Descriptions.Item>
        ) : null}
        {taskResult.answer ? (
          <Descriptions.Item label="Task answer">
            <div style={{ color: '#334155', lineHeight: 1.5 }}>{taskResult.answer}</div>
            {statementEvidence.map((item: any, index: number) => (
              <div key={`${item.summary}-${index}`} style={{ color: '#64748b', marginTop: 4 }}>
                {item.summary}
              </div>
            ))}
          </Descriptions.Item>
        ) : null}
        {artifactCount > 0 ? (
          <Descriptions.Item label="Artifacts">
            <Collapse
              ghost
              size="small"
              items={[{
                key: 'artifacts',
                label: `View selected artifacts (total: ${artifactCount} items)`,
                children: (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                    {completedWork.length > 0
                      ? completedWork.map((item: any, index: number) => (
                        <div key={`${item.path || item.label}-${index}`} style={{ color: '#475569' }}>
                          {item.label || item.path}
                        </div>
                      ))
                      : <span style={{ color: '#64748b' }}>See technical details for the full list.</span>}
                  </div>
                ),
              }]}
            />
          </Descriptions.Item>
        ) : null}
      </Descriptions>
      <Collapse
        ghost
        size="small"
        style={{ marginTop: 6 }}
        items={[{
          key: 'technical',
          label: "Technical details and audit",
          children: technicalDetails,
        }]}
      />
    </div>
  );
};
