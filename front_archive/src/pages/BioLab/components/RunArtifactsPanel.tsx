import React, { useMemo } from 'react';
import { Button, Collapse, List, Space, Tag, Tooltip } from 'antd';
import { CaretRightOutlined, FileTextOutlined, SyncOutlined } from '@ant-design/icons';

export interface RunArtifactItem {
  id: number;
  run_id: number;
  node_id: string;
  path: string;
  media_type?: string;
  size_bytes?: number;
  checksum?: string;
  created_at?: string;
}

export interface RunArtifactsPanelProps {
  runId: number | null;
  runState?: string | null;
  artifacts: RunArtifactItem[];
  loading: boolean;
  onRefresh: () => void;
  onPreviewArtifact: (item: RunArtifactItem) => void;
  isSharePackArtifact: (path: string) => boolean;
  renderSharePackTag?: (path: string) => React.ReactNode;
  collapsed: boolean;
  onToggleCollapse: () => void;
}

const getPathBaseNameLocal = (rawPath?: string | null): string => {
  const normalized = String(rawPath || '').replace(/\\/g, '/').replace(/\/$/, '').trim();
  if (!normalized) return '';
  const parts = normalized.split('/');
  return parts[parts.length - 1] || normalized;
};

const RunArtifactsPanel = ({
  runId,
  runState,
  artifacts,
  loading,
  onRefresh,
  onPreviewArtifact,
  isSharePackArtifact,
  renderSharePackTag,
  collapsed,
  onToggleCollapse,
}: RunArtifactsPanelProps) => {
  const grouped = useMemo(() => {
    const map = new Map<string, RunArtifactItem[]>();
    artifacts.forEach((item) => {
      const key = item.node_id || 'unknown';
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(item);
    });
    return Array.from(map.entries()).map(([nodeId, rows]) => ({
      nodeId,
      rows,
    }));
  }, [artifacts]);

  const artifactStats = useMemo(() => {
    const rows = Array.isArray(artifacts) ? artifacts : [];
    const mediaCounts = rows.reduce((acc: Record<string, number>, item) => {
      const media = String(item?.media_type || 'unknown').trim().toLowerCase();
      acc[media] = Number(acc[media] || 0) + 1;
      return acc;
    }, {});
    const sharePackCount = rows.reduce((acc, item) => (
      isSharePackArtifact(item?.path) ? acc + 1 : acc
    ), 0);
    return {
      total: rows.length,
      groups: grouped.length,
      mediaCounts,
      sharePackCount,
    };
  }, [artifacts, grouped.length, isSharePackArtifact]);

  const normalizedRunState = String(runState || '').trim().toUpperCase();

  return (
    <div className={`graph-section ${collapsed ? 'is-collapsed' : ''}`} style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div className="graph-header" style={{ background: '#ffffff', color: '#333333', borderBottom: '1px solid #d9d9d9', padding: '8px 16px' }}>
        <h3 style={{ fontSize: 14, margin: 0 }}>
          <FileTextOutlined style={{ marginRight: 8, color: '#1890ff' }} />
          Run Artifacts {runId ? `(Run ${runId})` : ''}
        </h3>
        <Space size={4}>
          {artifactStats.total > 0 && (
            <>
              <Tag color="blue">Files {artifactStats.total}</Tag>
              <Tag color="default">Node {artifactStats.groups}</Tag>
              {artifactStats.sharePackCount > 0 ? <Tag color="purple">Share Pack {artifactStats.sharePackCount}</Tag> : null}
            </>
          )}
          <Tooltip title={collapsed ? 'Expand panel' : 'Collapse panel'}>
            <Button
              type="text"
              size="small"
              icon={<CaretRightOutlined rotate={collapsed ? 0 : 90} />}
              onClick={onToggleCollapse}
            />
          </Tooltip>
          <Button
            size="small"
            icon={<SyncOutlined spin={loading} />}
            onClick={onRefresh}
            disabled={!runId || collapsed}
          >
            Refresh
          </Button>
        </Space>
      </div>
      {!collapsed && (
        <div style={{ flex: 1, background: '#f8fafc', padding: 12, overflowY: 'auto' }}>
          {!runId && (
            <div style={{ color: '#94a3b8', fontStyle: 'italic', marginTop: 12 }}>
              No active run selected.
            </div>
          )}
          {runId && artifactStats.total > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
              {Object.entries(artifactStats.mediaCounts)
                .sort((left, right) => right[1] - left[1])
                .slice(0, 6)
                .map(([media, count]) => (
                  <Tag key={media} color="default">
                    {media} {count}
                  </Tag>
                ))}
            </div>
          )}
          {runId && grouped.length === 0 && !loading && (
            <div style={{ color: '#94a3b8', fontStyle: 'italic', marginTop: 12 }}>
              {normalizedRunState === 'FAILED' || normalizedRunState === 'CANCELLED'
                ? `This run did not produce any files before it entered ${normalizedRunState.toLowerCase()}.`
                : 'No artifacts for this run yet.'}
            </div>
          )}
          {grouped.length > 0 && (
            <Collapse
              size="small"
              items={grouped.map((group) => ({
                key: group.nodeId,
                label: (() => {
                  const mediaSummary = group.rows.reduce((acc: Record<string, number>, item) => {
                    const media = String(item?.media_type || 'unknown').trim().toLowerCase();
                    acc[media] = Number(acc[media] || 0) + 1;
                    return acc;
                  }, {});
                  const topKinds = Object.entries(mediaSummary)
                    .sort((left, right) => right[1] - left[1])
                    .slice(0, 3)
                    .map(([media, count]) => `${media}x${count}`)
                    .join(' | ');
                  return topKinds
                    ? `${group.nodeId} (${group.rows.length}) | ${topKinds}`
                    : `${group.nodeId} (${group.rows.length})`;
                })(),
                children: (
                  <List
                    size="small"
                    dataSource={group.rows}
                    renderItem={(item) => {
                      const name = getPathBaseNameLocal(item.path) || item.path;
                      return (
                        <List.Item style={{ display: 'block' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontWeight: 600, fontSize: 12, color: '#334155' }}>
                            <span>{name}</span>
                            {renderSharePackTag ? renderSharePackTag(item.path) : null}
                          </div>
                          <div style={{ fontSize: 11, color: '#64748b', wordBreak: 'break-all' }}>{item.path}</div>
                          <div style={{ fontSize: 11, color: '#94a3b8', marginTop: 2 }}>
                            {(item.media_type || 'unknown')} {item.size_bytes ? `| ${item.size_bytes} bytes` : ''}
                          </div>
                          <div style={{ marginTop: 4 }}>
                            <Button
                              type="link"
                              size="small"
                              style={{ paddingInline: 0 }}
                              onClick={() => onPreviewArtifact(item)}
                            >
                              Preview
                            </Button>
                          </div>
                        </List.Item>
                      );
                    }}
                  />
                ),
              }))}
            />
          )}
        </div>
      )}
    </div>
  );
};

export default RunArtifactsPanel;
