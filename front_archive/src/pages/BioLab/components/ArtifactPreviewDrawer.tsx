import React, { useEffect, useState } from 'react';
import { Alert, Button, Card, Descriptions, Drawer, Space, Spin, Table, Tabs, Tag } from 'antd';
import { FullscreenExitOutlined, FullscreenOutlined, SyncOutlined } from '@ant-design/icons';
import type { ArtifactPreviewData, WorkflowArtifact } from '../BioLabTypes';
import ArtifactImagePreview from './ArtifactImagePreview';
import FigureActions, { type FigureActionsProps } from './FigureActions';
import { pdfDocumentPreviewUrl } from '../ArtifactPreviewUtils';

export interface ArtifactPreviewDrawerProps {
  visible: boolean;
  artifact: WorkflowArtifact | null;
  resolvedPath: string;
  previewData: ArtifactPreviewData | null;
  loading: boolean;
  error?: string;
  onClose: () => void;
  onRefresh: () => void;
  figureActions?: FigureActionsProps;
}

const getPathBaseNameLocal = (rawPath?: string | null): string => {
  const normalized = String(rawPath || '').replace(/\\/g, '/').replace(/\/$/, '').trim();
  if (!normalized) return '';
  const parts = normalized.split('/');
  return parts[parts.length - 1] || normalized;
};

const ArtifactPreviewDrawer = ({
  visible,
  artifact,
  resolvedPath,
  previewData,
  loading,
  error,
  onClose,
  onRefresh,
  figureActions,
}: ArtifactPreviewDrawerProps) => {
  const [expanded, setExpanded] = useState(false);
  useEffect(() => { if (!visible) setExpanded(false); }, [visible]);
  const fileName = getPathBaseNameLocal(artifact?.path) || artifact?.path || 'Artifact';
  const previewType = (previewData?.type || '').toLowerCase();
  const hasImage = previewType === 'image' && !!previewData?.imgResult;
  const hasTable = (previewType === 'csv' || previewType === 'xlsx')
    && Array.isArray(previewData?.csvResult?.dataSource)
    && (previewData?.csvResult?.dataSource?.length || 0) > 0;
  const frameUrl = previewType === 'docx'
    ? previewData?.previewUrl
    : previewType === 'pdf'
      ? pdfDocumentPreviewUrl(previewData?.downloadUrl || '')
      : previewData?.downloadUrl;
  const hasFrame = (previewType === 'pdf' || previewType === 'html' || previewType === 'docx') && !!frameUrl;
  const hasText = !!(previewData?.txtResult && String(previewData.txtResult).trim());
  const hasDownload = !!(previewData?.downloadUrl && String(previewData.downloadUrl).trim());
  const dataNotes = previewData?.dataNotes || previewData?.metaText || '';
  const isSharePackImported = String(previewData?.metaSource || '').trim() === 'imported_biopack';
  const sharePackInfo = previewData?.sharePackInfo || null;

  return (
    <Drawer
      title={`Artifact Preview | ${fileName}`}
      placement="right"
      width={expanded ? '100vw' : 'min(1600px, 98vw)'}
      styles={{ body: { padding: '12px 20px', overflow: 'auto' } }}
      open={visible}
      onClose={onClose}
      maskClosable={false}
      destroyOnClose={false}
      extra={(
        <Space size={6}>
          <Button size="small" icon={expanded ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
            data-bio-help="canvas.preview" onClick={() => setExpanded(value => !value)}>{expanded ? 'Restore panel' : 'Expand panel'}</Button>
          <Button
            size="small"
            icon={<SyncOutlined spin={loading} />}
            data-bio-help="canvas.reloadPreview" onClick={onRefresh}
            disabled={!artifact}
          >
            Refresh
          </Button>
        </Space>
      )}
    >
      <Tabs
        defaultActiveKey="preview"
        items={[
          {
            key: 'preview',
            label: 'File Preview',
            children: (
              <div style={{ minHeight: 260 }}>
                {loading && <Spin />}
                {error && <Alert type="error" showIcon message="Preview could not be loaded"
                  description={`${error}${previewData ? ' The previous preview is still displayed.' : ''}`}
                  action={<Button size="small" data-bio-help="canvas.reloadPreview" onClick={onRefresh} loading={loading}>Retry preview</Button>}
                  style={{marginBottom:12}} />}
                {!loading && !previewData && !error && (
                  <div style={{ color: '#94a3b8' }}>Preview has not been loaded yet.</div>
                )}
                {previewData && (
                  <div>
                    {visible && figureActions && (hasImage || previewType === 'pdf') && <FigureActions
                      key={resolvedPath} {...figureActions} current={previewData} resolvedPath={resolvedPath} />}
                    {hasDownload && (
                      <div style={{ marginBottom: 10 }}>
                        <Button type="link" href={previewData.downloadUrl} target="_blank" rel="noreferrer">
                          Open / Download
                        </Button>
                      </div>
                    )}
                    {hasImage && (
                      <ArtifactImagePreview
                        key={`${artifact?.path}:${previewData.imgResult}`}
                        src={previewData.imgResult}
                        alt={fileName}
                        active={visible}
                      />
                    )}
                    {hasImage && hasDownload && (
                      <Button type="link" href={previewData.downloadUrl} target="_blank" rel="noreferrer">Open / Download original</Button>
                    )}
                    {!hasImage && hasFrame && (
                      <iframe
                        src={frameUrl}
                        title={`artifact-preview-${fileName}`}
                        sandbox={previewType === 'html' ? '' : undefined}
                        referrerPolicy={previewType === 'html' ? 'no-referrer' : 'same-origin'}
                        loading="lazy"
                        style={{
                          width: '100%',
                          height: previewType === 'pdf' ? 'calc(100dvh - 185px)' : 'calc(100vh - 245px)',
                          minHeight: previewType === 'pdf' ? 220 : 620,
                          border: '1px solid #e2e8f0',
                          borderRadius: 8,
                          background: '#ffffff',
                        }}
                      />
                    )}
                    {!hasImage && !hasFrame && hasTable && (
                      <Table
                        size="small"
                        pagination={false}
                        columns={Array.isArray(previewData?.csvResult?.columns) ? (previewData?.csvResult?.columns || []) : []}
                        dataSource={Array.isArray(previewData?.csvResult?.dataSource) ? (previewData?.csvResult?.dataSource || []) : []}
                        scroll={{ x: 'max-content', y: 420 }}
                        bordered
                      />
                    )}
                    {!hasImage && !hasFrame && !hasTable && hasText && (
                      <pre
                        style={{
                          whiteSpace: 'pre-wrap',
                          margin: 0,
                          padding: 10,
                          borderRadius: 8,
                          background: '#f8fafc',
                          border: '1px solid #e2e8f0',
                          maxHeight: 460,
                          overflow: 'auto',
                          fontSize: 12,
                        }}
                      >
                        {previewData.txtResult}
                      </pre>
                    )}
                    {!hasImage && !hasFrame && !hasTable && !hasText && (
                      <div style={{ color: '#94a3b8' }}>
                        Inline preview is not supported for this file type yet.
                      </div>
                    )}
                  </div>
                )}
              </div>
            ),
          },
          {
            key: 'notes',
            label: 'Notes',
            children: (
              <div style={{ minHeight: 260 }}>
                <div style={{ marginBottom: 12, fontSize: 12, color: '#64748b', wordBreak: 'break-all' }}>
                  <div><strong>Stored Path: </strong> {artifact?.path || '-'}</div>
                  <div><strong>Resolved Path: </strong> {resolvedPath || '-'}</div>
                  {isSharePackImported && <Space wrap size={6} style={{ marginTop: 8 }}>
                    <Tag color="purple">Share Pack</Tag><Tag color="blue">Source Imported</Tag>
                    {previewData?.importPackId && <Tag color="processing">{previewData.importPackId}</Tag>}
                    {previewData?.sourceSha256 && <Tag color="gold">SHA256 {String(previewData.sourceSha256).slice(0, 12)}...</Tag>}
                  </Space>}
                </div>
                {loading && <Spin />}
                {!loading && !previewData && (
                  <div style={{ color: '#94a3b8' }}>Notes have not been loaded yet.</div>
                )}
                {!loading && previewData && (
                  <div style={{ display: 'grid', gap: 12 }}>
                    {isSharePackImported && (
                      <Card size="small" style={{ borderRadius: 8, background: '#faf5ff', borderColor: '#e9d5ff' }}>
                        <Descriptions column={1} size="small">
                          <Descriptions.Item label="Source">Share Pack</Descriptions.Item>
                          {sharePackInfo?.packId && <Descriptions.Item label="Pack ID">{sharePackInfo.packId}</Descriptions.Item>}
                          {sharePackInfo?.sourceApp && <Descriptions.Item label="Source App">{sharePackInfo.sourceApp}</Descriptions.Item>}
                          {sharePackInfo?.originalFilename && <Descriptions.Item label="Original File">{sharePackInfo.originalFilename}</Descriptions.Item>}
                          {sharePackInfo?.exportedProjectName && <Descriptions.Item label="Exported Project">{sharePackInfo.exportedProjectName}</Descriptions.Item>}
                          {sharePackInfo?.sourceSha256 && (
                            <Descriptions.Item label="Source SHA256">
                              <span style={{ fontFamily: 'Consolas, monospace', fontSize: 12 }}>
                                {sharePackInfo.sourceSha256}
                              </span>
                            </Descriptions.Item>
                          )}
                        </Descriptions>
                      </Card>
                    )}
                    <pre
                      style={{
                        whiteSpace: 'pre-wrap',
                        margin: 0,
                        padding: 10,
                        borderRadius: 8,
                        background: '#f8fafc',
                        border: '1px solid #e2e8f0',
                        maxHeight: 520,
                        overflow: 'auto',
                        fontSize: 12,
                        color: '#334155',
                      }}
                    >
                      {dataNotes || 'No notes yet. Notes are optional.'}
                    </pre>
                  </div>
                )}
              </div>
            ),
          },
        ]}
      />
    </Drawer>
  );
};

export default ArtifactPreviewDrawer;
