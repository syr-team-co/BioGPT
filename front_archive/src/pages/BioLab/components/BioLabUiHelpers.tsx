import React from 'react';
import { Descriptions, Progress, Space, Tag, Tooltip, Typography } from 'antd';
import type { ContextTokenStats, WorkerProfile } from '../BioLabTypes';

const { Paragraph } = Typography;

export type { ContextTokenStats } from '../BioLabTypes';

const BINDING_SOURCE_META: Record<string, { label: string; color: string; hint: string }> = {
  override: { label: 'User Selected', color: 'volcano', hint: 'Specialist manually selected by the user' },
  roster: { label: 'Reuse Team', color: 'geekblue', hint: 'Reuse a Specialist from the current project team' },
  global_match: { label: 'Registry Match', color: 'gold', hint: 'Specialist matched from Specialist Hub' },
  new: { label: 'New', color: 'default', hint: 'New Specialist profile created from template' },
};

const WORKER_STATUS_META: Record<string, { label: string; color: string }> = {
  busy: { label: 'Busy', color: 'red' },
  working: { label: 'Working', color: 'red' },
  idle: { label: 'Idle', color: 'green' },
  standby: { label: 'Standby', color: 'green' },
  success: { label: 'Success', color: 'green' },
  done: { label: 'Completed', color: 'green' },
  alert: { label: 'Alert', color: 'orange' },
  error: { label: 'Error', color: 'orange' },
  unknown: { label: 'Unknown', color: 'default' },
};

const normalizeBindingSource = (value?: string) => {
  const key = String(value || '').trim().toLowerCase();
  return BINDING_SOURCE_META[key] ? key : '';
};

export const renderBindingSourceTag = (value?: string) => {
  const key = normalizeBindingSource(value);
  if (!key) return null;
  const meta = BINDING_SOURCE_META[key];
  return (
    <Tooltip title={meta.hint}>
      <Tag color={meta.color}>{meta.label}</Tag>
    </Tooltip>
  );
};

export const renderWorkerStatusTag = (value?: string) => {
  const key = String(value || '').trim().toLowerCase();
  const meta = WORKER_STATUS_META[key] || { label: value || 'Unknown', color: 'default' };
  return <Tag color={meta.color}>{meta.label}</Tag>;
};

export const renderContextTokenSummary = (
  stats?: ContextTokenStats | null,
  opts?: {
    title?: string;
    accent?: string;
    compactedLabel?: string;
    historyLabel?: string;
    messagesLabel?: string;
    remainingLabel?: string;
  },
) => {
  if (!stats) return null;
  const accent = opts?.accent || '#475569';
  const title = opts?.title || 'Context Tokens';
  const ratioRaw = stats.budget > 0 ? stats.current / stats.budget : 0;
  const percent = `${Math.round(ratioRaw * 100)}%`;
  const remaining = Math.max(0, stats.budget - stats.current);
  const overflow = Math.max(0, stats.current - stats.budget);
  const tone =
    ratioRaw >= 1 ? 'red' :
      ratioRaw >= 0.9 ? 'volcano' :
        ratioRaw >= 0.75 ? 'orange' :
          ratioRaw >= 0.5 ? 'gold' :
            'green';
  const statusText =
    ratioRaw >= 1 ? 'Over Budget' :
      ratioRaw >= 0.9 ? 'Severe' :
        ratioRaw >= 0.75 ? 'High' :
          ratioRaw >= 0.5 ? 'Moderate' :
            'Healthy';
  const progressColor =
    ratioRaw >= 1 ? '#ef4444' :
      ratioRaw >= 0.9 ? '#f97316' :
        ratioRaw >= 0.75 ? '#f59e0b' :
          ratioRaw >= 0.5 ? '#eab308' :
            '#22c55e';

  return (
    <div
      style={{
        border: '1px solid #e2e8f0',
        borderRadius: 8,
        background: '#f8fafc',
        padding: '10px 12px',
        display: 'flex',
        flexDirection: 'column',
        gap: 10,
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: accent }}>{title}</div>
        <Space size={6} wrap>
          <Tag color={tone}>
            {stats.current} / {stats.budget}
          </Tag>
          <Tag color="default">{percent}</Tag>
          <Tag color={tone}>{statusText}</Tag>
          {stats.compacted ? <Tag color="cyan">{opts?.compactedLabel || 'Compacted'}</Tag> : null}
        </Space>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 220px', minWidth: 180 }}>
          <Progress
            percent={Math.min(100, Math.round(ratioRaw * 100))}
            size="small"
            showInfo={false}
            strokeColor={progressColor}
            trailColor="#e2e8f0"
            status={ratioRaw >= 1 ? 'exception' : 'active'}
          />
        </div>
        <div style={{ fontSize: 12, color: '#475569', fontWeight: 600 }}>
          {overflow > 0 ? `Over by ${overflow} tokens` : `${opts?.remainingLabel || 'Remaining'} ${remaining}`}
        </div>
      </div>
    </div>
  );
};

export const renderWorkerDetails = (worker: WorkerProfile & { execution_session_details?: any }) => (
  <div style={{ maxWidth: 380 }}>
    <Descriptions column={1} size="small" bordered>
      <Descriptions.Item label="Role">{worker.worker_type}</Descriptions.Item>
      <Descriptions.Item label="Name">{worker.worker_name || 'Untitled'}</Descriptions.Item>
      <Descriptions.Item label="Model">
        {worker.model ? <span>{worker.model}</span> : <span style={{ color: '#94a3b8' }}>Use Settings Specialist model</span>}
      </Descriptions.Item>
      <Descriptions.Item label="Persona">
        <Paragraph ellipsis={{ rows: 4, expandable: true, symbol: 'Expand' }} style={{ margin: 0, fontSize: 12, color: '#666' }}>
          {worker.persona_prompt || 'Persona not defined.'}
        </Paragraph>
      </Descriptions.Item>
      <Descriptions.Item label="Status">{renderWorkerStatusTag(worker.status)}</Descriptions.Item>
    </Descriptions>
  </div>
);

export const getRoleAvatar = (role: string) => {
  if (role === 'boss') return '🧑‍💼';
  if (role === 'worker') return '🧪';
  return '⚙️';
};
