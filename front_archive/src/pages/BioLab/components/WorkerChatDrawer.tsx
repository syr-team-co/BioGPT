import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Collapse, Drawer, Modal, Spin, Tag, Tooltip, Upload, message } from 'antd';
import {
  ArrowDownOutlined,
  CaretRightOutlined,
  CloseOutlined,
  DeleteOutlined,
  EyeOutlined,
  FileOutlined,
  FileImageOutlined,
  PaperClipOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import CodeBlock from '../../../components/CodeBlock';
import { chatDraftKey } from '../WorkspaceRoster';
import SpecialistChatComposer from './SpecialistChatComposer';
import ProjectFileApprovals from './FileChangePanel';
import { loadChatImagePreview, resolveChatImagePath } from '../ChatImagePreviewUtils';
import './WorkerChatDrawer.scss';
import type {
  ChatAttachment,
  ExecutionSessionAction,
  WorkflowArtifact,
  WorkerChatSessionState,
} from '../BioLabTypes';

export interface WorkerChatDrawerProps {
  draftPrefill?: { token: number; text: string };
  draftScope?: string;
  drafts?: Map<string, string>;
  visible: boolean;
  workerType: string | null;
  workerDisplayName: string;
  workerId: number | null;
  workerScopeKey?: string;
  session: WorkerChatSessionState | null;
  attachments: ChatAttachment[];
  attachmentUploading?: boolean;
  onUploadAttachment?: (file: File) => Promise<void>;
  onRemoveAttachment?: (attachmentId: string) => void;
  onSend: (text?: string) => void;
  onStop?: () => void | Promise<void>;
  onConfirmExecutionAction?: (action: ExecutionSessionAction, executionSessionId: string) => void | Promise<void>;
  onOpenArtifactPreview?: (artifact: WorkflowArtifact) => void | Promise<void>;
  onClearChat?: () => void | Promise<void>;
  onClose: () => void;
  onRefresh: () => void;
  bindingTag?: React.ReactNode;
  tokenSummary?: React.ReactNode;
  apiBaseUrl?: string;
  currentFolder?: string;
}

const formatAttachmentSize = (sizeBytes: number): string => {
  const size = Number(sizeBytes || 0);
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
};

const ProjectAttachmentList = ({
  attachments,
  apiBaseUrl,
  currentFolder,
  removable = false,
  onRemove,
}: {
  attachments: ChatAttachment[];
  apiBaseUrl?: string;
  currentFolder?: string;
  removable?: boolean;
  onRemove?: (attachmentId: string) => void;
}) => (
  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
    {attachments.map((attachment) => {
      const contentUrl = `${apiBaseUrl || ''}/api/files/project-attachments/content?project_path=${encodeURIComponent(currentFolder || '')}&path=${encodeURIComponent(attachment.path)}`;
      return (
        <div
          key={`${attachment.attachmentId}-${attachment.path}`}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 7,
            maxWidth: 'min(320px, 100%)',
            padding: '5px 7px',
            border: '1px solid #dbe3ee',
            borderRadius: 7,
            background: '#f8fafc',
          }}
        >
          {attachment.kind === 'image' ? (
            <img src={contentUrl} alt={attachment.name} style={{ width: 34, height: 34, borderRadius: 5, objectFit: 'cover' }} />
          ) : (
            <FileOutlined style={{ color: '#64748b', fontSize: 18 }} />
          )}
          <a
            href={contentUrl}
            target="_blank"
            rel="noreferrer"
            title={attachment.mountedPath}
            style={{ minWidth: 0, color: '#334155', textDecoration: 'none' }}
          >
            <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontSize: 14, fontWeight: 600 }}>
              {attachment.name}
            </div>
            <div style={{ fontSize: 13, color: '#64748b' }}>{formatAttachmentSize(attachment.sizeBytes)}</div>
          </a>
          {removable && onRemove ? (
            <Button
              type="text"
              size="small"
              aria-label={`Remove ${attachment.name}`}
              icon={<CloseOutlined />}
              onClick={() => onRemove(attachment.attachmentId)}
            />
          ) : null}
        </div>
      );
    })}
  </div>
);

const IMAGE_PATH_RE = /(?:(?:https?:\/\/|\/workspace\/project_data\/|\/mnt\/[A-Za-z]\/|[A-Za-z]:[\\/]|\.{1,2}\/|outputs\/|files\/|[\w.-]+\/)[^\s`'")\]}<>]*?\.(?:png|jpe?g|gif|webp|svg|bmp))(?:\?[^\s`'")\]}<>]*)?/gi;

const cleanImagePathToken = (value: string): string => (
  String(value || '').trim().replace(/[.,;:!?]+$/g, '')
);

const extractImagePaths = (content: string): string[] => {
  const text = String(content || '');
  const matches = text.match(IMAGE_PATH_RE) || [];
  const seen = new Set<string>();
  const paths: string[] = [];
  matches.forEach((match) => {
    const clean = cleanImagePathToken(match);
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    paths.push(clean);
  });
  return paths.slice(0, 6);
};

export const ChatImagePreview = ({
  rawPath,
  apiBaseUrl,
  currentFolder,
}: {
  rawPath: string;
  apiBaseUrl?: string;
  currentFolder?: string;
}) => {
  const [loading, setLoading] = useState(false);
  const [previewUrl, setPreviewUrl] = useState('');
  const [openUrl, setOpenUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const container = useRef<HTMLDivElement>(null);
  const resolvedPath = useMemo(
    () => resolveChatImagePath(rawPath, currentFolder),
    [rawPath, currentFolder],
  );

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const loadPreview = async () => {
      setError('');
      setPreviewUrl('');
      setOpenUrl('');
      setLoading(true);
      try {
        const data = await loadChatImagePreview(resolvedPath, apiBaseUrl, controller.signal);
        if (cancelled) return;
        setPreviewUrl(data.previewUrl);
        setOpenUrl(data.openUrl);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load image preview.');
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    const observer = container.current && typeof IntersectionObserver !== 'undefined'
      ? new IntersectionObserver(entries => {
        if (!cancelled && entries.some(entry => entry.isIntersecting)) {
          observer?.disconnect();
          void loadPreview();
        }
      }, { rootMargin: '320px' }) : null;
    if (observer && container.current) observer.observe(container.current);
    else void loadPreview();
    return () => {
      observer?.disconnect();
      cancelled = true;
      controller.abort();
    };
  }, [apiBaseUrl, resolvedPath, retry]);

  return (
    <div ref={container}
      style={{
        border: '1px solid #e2e8f0',
        borderRadius: 8,
        overflow: 'hidden',
        background: '#ffffff',
        width: 320,
        maxWidth: '100%',
        minWidth: 0,
      }}
    >
      <div
        style={{
          minHeight: 120,
          maxHeight: 180,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: '#f8fafc',
        }}
      >
        {loading && <Spin size="small" />}
        {!loading && previewUrl && !error && (
          <img
            src={previewUrl}
            alt={rawPath}
            onError={() => {
              if (openUrl && openUrl !== previewUrl) setPreviewUrl(openUrl);
              else setError('The image could not be loaded. Retry or open the original file.');
            }}
            style={{
              display: 'block',
              maxWidth: '100%',
              maxHeight: 180,
              objectFit: 'contain',
            }}
          />
        )}
        {!loading && (!previewUrl || error) && (
          <div role={error ? 'alert' : 'status'} style={{ color: error ? '#b91c1c' : '#64748b', fontSize: 14, padding: 12 }}>
            {error || 'Image preview'}
          </div>
        )}
      </div>
      <div style={{ padding: '6px 8px', display: 'grid', gap: 6 }}>
        <Tooltip title={resolvedPath || rawPath}>
          <div style={{ fontSize: 13, color: '#475569', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            <FileImageOutlined style={{ marginRight: 4 }} />
            {rawPath}
          </div>
        </Tooltip>
        <Button
          size="small"
          icon={<EyeOutlined />}
          href={openUrl || previewUrl || undefined}
          target="_blank"
          rel="noreferrer"
          disabled={!openUrl && !previewUrl}
        >
          Open
        </Button>
        {error && <Button size="small" icon={<SyncOutlined />} aria-label="Retry image preview"
          onClick={() => setRetry(value => value + 1)}>Retry preview</Button>}
      </div>
    </div>
  );
};

const WorkerChatDrawer = ({
  draftPrefill,
  draftScope,
  drafts: sharedDrafts,
  visible,
  workerType,
  workerDisplayName,
  workerId,
  workerScopeKey,
  session,
  attachments,
  attachmentUploading,
  onUploadAttachment,
  onRemoveAttachment,
  onSend,
  onStop,
  onClearChat,
  onClose,
  onRefresh,
  apiBaseUrl,
  currentFolder,
}: WorkerChatDrawerProps) => {
  // Keep only user-edited drafts in memory. A plan revision is a different
  // conversation from general Chat, even when assigned to the same Specialist.
  const drafts = useMemo(() => sharedDrafts || new Map<string, string>(), [sharedDrafts, currentFolder]);
  const draftKey = chatDraftKey(currentFolder, workerScopeKey || workerType, draftScope);
  const chatMessages = session?.messages || [];
  const isBusy = !!(session?.loading || session?.sending);
  const chatBodyRef = useRef<HTMLDivElement | null>(null);
  const chatNearBottomRef = useRef(true);
  const [showJumpToBottom, setShowJumpToBottom] = useState(false);
  const scrollChatToBottom = (behavior: ScrollBehavior = 'smooth') => {
    const node = chatBodyRef.current;
    if (!node) return;
    node.scrollTo({ top: node.scrollHeight, behavior });
    chatNearBottomRef.current = true;
    setShowJumpToBottom(false);
  };
  const handleChatScroll = () => {
    const node = chatBodyRef.current;
    if (!node) return;
    const nearBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 80;
    chatNearBottomRef.current = nearBottom;
    setShowJumpToBottom(!nearBottom);
  };
  const clearChat = () => {
    if (!onClearChat) return;
    Modal.confirm({
      title: 'Clear this Specialist chat?',
      content: 'Only this Specialist chat history will be cleared. Project Flow, Observer state, artifacts, outputs, Sessions, and Runtimes will not be changed.',
      okText: 'Clear chat',
      okButtonProps: { danger: true },
      cancelText: 'Cancel',
      onOk: () => onClearChat(),
    });
  };

  useEffect(() => {
    if (!visible) return;
    window.requestAnimationFrame(() => scrollChatToBottom('auto'));
  }, [visible]);

  useEffect(() => {
    if (!visible || !chatNearBottomRef.current) return;
    window.requestAnimationFrame(() => scrollChatToBottom('smooth'));
  }, [chatMessages.length, session?.sending]);
  return (
    <Drawer
      rootClassName="specialist-chat-drawer"
      title={`Specialist Chat | ${workerDisplayName || workerType || ''}`}
      placement="right"
      width="min(1120px, 96vw)"
      open={visible}
      onClose={onClose}
      destroyOnClose={false}
      styles={{ body: { display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'hidden', padding: 'clamp(12px, 2vw, 28px)', fontSize: 16, lineHeight: 1.75 } }}
      extra={(
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Button
            data-bio-help="canvas.clearChat"
            danger
            icon={<DeleteOutlined />}
            onClick={clearChat}
            disabled={!workerType || !onClearChat || isBusy || chatMessages.length === 0}
          >
            Clear chat
          </Button>
          <Button
            data-bio-help="canvas.refreshChat"
            icon={<SyncOutlined spin={!!session?.loading} />}
            onClick={onRefresh}
            disabled={!workerType || isBusy}
          >
            Refresh
          </Button>
        </div>
      )}
    >
      {!workerType && <div style={{ color: '#94a3b8' }}>No Specialist selected yet.</div>}

      {workerType && (
        <div data-testid="specialist-chat-layout" style={{ display: 'flex', flexDirection: 'column', gap: 18, flex: 1, minHeight: 0, minWidth: 0 }}>
          <div style={{ position: 'relative', flex: '1 1 0', minHeight: 0 }}>
            <div
              ref={chatBodyRef}
              data-testid="specialist-chat-history"
              onScroll={handleChatScroll}
              style={{
                border: '1px solid #e2e8f0',
                borderRadius: 12,
                background: '#ffffff',
                padding: 'clamp(12px, 2vw, 24px)',
                height: '100%',
                boxSizing: 'border-box',
                overflowY: 'auto',
                overflowWrap: 'anywhere',
              }}
            >
            {chatMessages.length === 0 && !session?.loading && (
              <div style={{ color: '#94a3b8' }}>No chat history yet. You can ask this Specialist directly.</div>
            )}
            {chatMessages.map((item) => {
              const isBoss = item.role === 'boss';
              const isRuntime = item.messageType === 'runtime';
              const analysisText = String(item.analysisSummary || '').trim();
              const codeText = String(item.code || '').trim();
              const quickExec = item.quickExec;
              const quickExecStatus = String(quickExec?.status || '').toLowerCase();
              const quickExecSucceeded = quickExecStatus === 'succeeded';
              // Legacy Quick Exec used requires_confirmation for ANY policy
              // rejection. It never had an approval token/button; label it honestly.
              const quickExecRejected = ['rejected', 'requires_confirmation'].includes(quickExecStatus);
              const imagePaths = extractImagePaths([
                item.content,
                analysisText,
                ...(Array.isArray((item as any).outputs) ? (item as any).outputs : []),
              ].join('\n'));
              const runtimeColor = item.runtimeStage === 'error'
                ? { background: '#fff1f2', border: '#fecdd3', text: '#9f1239', tag: 'error', label: 'Error' }
                : item.runtimeStage === 'success'
                  ? { background: '#f0fdf4', border: '#bbf7d0', text: '#166534', tag: 'success', label: 'Completed' }
                  : item.runtimeStage === 'running'
                    ? { background: '#eff6ff', border: '#bfdbfe', text: '#1d4ed8', tag: 'processing', label: 'Running' }
                    : item.runtimeStage === 'coding'
                      ? { background: '#fffbeb', border: '#fde68a', text: '#92400e', tag: 'gold', label: 'Coding' }
                      : { background: '#f8fafc', border: '#cbd5e1', text: '#475569', tag: 'default', label: 'Runtime' };
              const summaryItems = analysisText
                ? [{
                    key: `summary-${item.id}`,
                    label: <span style={{ fontSize: 15, color: '#334155' }}>Summary</span>,
                    children: (
                      <div style={{ fontSize: 16, lineHeight: 1.75, color: '#475569', whiteSpace: 'pre-wrap' }}>
                        {analysisText}
                      </div>
                    ),
                  }]
                : [];
              return (
                <div
                  key={item.id}
                  style={{
                    marginBottom: 18,
                    display: 'flex',
                    justifyContent: isBoss ? 'flex-end' : 'flex-start',
                  }}
                >
                  <div
                    className="specialist-chat-message"
                    style={{
                      maxWidth: 'min(92%, 880px)',
                      minWidth: 0,
                      borderRadius: 12,
                      padding: '14px 18px',
                      background: isBoss ? '#e6f7ff' : (isRuntime ? runtimeColor.background : '#f6ffed'),
                      border: `1px solid ${isBoss ? '#91d5ff' : (isRuntime ? runtimeColor.border : '#b7eb8f')}`,
                      color: isRuntime ? runtimeColor.text : '#1f2937',
                      whiteSpace: 'pre-wrap',
                      fontSize: 16,
                      lineHeight: 1.75,
                    }}
                  >
                    <div style={{ fontSize: 13, color: '#64748b', marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span>{isBoss ? 'User' : workerDisplayName} | {new Date(item.timestamp).toLocaleTimeString()}</span>
                      {!isBoss && isRuntime ? (
                        <Tag color={runtimeColor.tag as any} style={{ marginInlineEnd: 0 }}>
                          {runtimeColor.label}
                        </Tag>
                      ) : null}
                    </div>
                    {item.content}
                    {Array.isArray(item.attachments) && item.attachments.length > 0 ? (
                      <div style={{ marginTop: 8 }}>
                        <ProjectAttachmentList
                          attachments={item.attachments}
                          apiBaseUrl={apiBaseUrl}
                          currentFolder={currentFolder}
                        />
                      </div>
                    ) : null}
                    {!isBoss && !isRuntime && quickExec ? (
                      <div style={{ marginTop: 8 }}>
                        <Tag
                          color={quickExecSucceeded ? 'success' : (quickExecRejected ? 'warning' : 'error')}
                          style={{ marginInlineEnd: 0 }}
                        >
                          {quickExecSucceeded
                            ? "Quick Exec completed"
                            : (quickExecRejected ? "Call rejected (not awaiting approval)" : (quickExecStatus === 'aborted' ? "Quick Exec stopped" : "Call failed"))}
                          {quickExec.language ? ` · ${quickExec.language}` : ''}
                          {quickExec.observerEventId ? ' · Observer recorded' : ''}
                        </Tag>
                        {(quickExec.stdout || quickExec.reason) ? (
                          <Collapse
                            ghost
                            size="small"
                            style={{ marginTop: 4 }}
                            expandIcon={({ isActive }) => <CaretRightOutlined rotate={isActive ? 90 : 0} style={{ fontSize: 10 }} />}
                            items={[{
                              key: `quick-exec-${item.id}`,
                              label: <span style={{ fontSize: 15, color: '#334155' }}>{quickExecRejected ? "Reason not executed" : "Execution receipt"}</span>,
                              children: (
                                <div style={{ fontSize: 16, lineHeight: 1.75, color: '#475569', whiteSpace: 'pre-wrap' }}>
                                  {quickExec.stdout || quickExec.reason}
                                  {quickExec.outputTruncated ? '\n…output truncated' : ''}
                                </div>
                              ),
                            }]}
                          />
                        ) : null}
                      </div>
                    ) : null}
                    {!isBoss && !isRuntime && summaryItems.length > 0 && (
                      <div style={{ marginTop: 8 }}>
                        <Collapse
                          ghost
                          size="small"
                          expandIcon={({ isActive }) => <CaretRightOutlined rotate={isActive ? 90 : 0} style={{ fontSize: 10 }} />}
                          items={summaryItems}
                        />
                      </div>
                    )}
                    {!isBoss && !isRuntime && codeText && (
                      <div style={{ marginTop: 8 }}>
                        <CodeBlock
                          language={item.codeLanguage || 'python'}
                          code={codeText}
                          headerText={item.codeFilename ? `Code | ${item.codeFilename}` : 'Code'}
                        />
                      </div>
                    )}
                    {imagePaths.length > 0 && (
                      <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                        {imagePaths.map((path) => (
                          <ChatImagePreview
                            key={`${item.id}-${path}`}
                            rawPath={path}
                            apiBaseUrl={apiBaseUrl}
                            currentFolder={currentFolder}
                          />
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
            </div>
            {showJumpToBottom && (
              <Tooltip title="Jump to latest message">
                <Button
                  type="primary"
                  shape="circle"
                  size="small"
                  icon={<ArrowDownOutlined />}
                  aria-label="Jump to latest message"
                  onClick={() => scrollChatToBottom('smooth')}
                  style={{
                    position: 'absolute',
                    right: 16,
                    bottom: 14,
                    zIndex: 2,
                    boxShadow: '0 4px 12px rgba(15, 23, 42, 0.2)',
                  }}
                />
              </Tooltip>
            )}
          </div>

          <div data-testid="specialist-chat-footer" style={{ flexShrink: 0, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
          {attachments.length > 0 ? (
            <div style={{ maxHeight: 120, overflowY: 'auto' }}>
            <ProjectAttachmentList
              attachments={attachments}
              apiBaseUrl={apiBaseUrl}
              currentFolder={currentFolder}
              removable
              onRemove={onRemoveAttachment}
            />
            </div>
          ) : null}
          {visible && currentFolder && workerId ? <div style={{ maxHeight: '20vh', overflowY: 'auto' }}><ProjectFileApprovals
            chatOnly
            api={apiBaseUrl || ''} project={currentFolder} scope={workerScopeKey || `worker:${workerId}`}
            busy={isBusy} revision={String(chatMessages[chatMessages.length - 1]?.id || '')} onContinue={onSend}
          /></div> : null}
          <SpecialistChatComposer key={draftKey} prefill={draftPrefill} initialDraft={drafts.get(draftKey)}
            rememberDraft={value => { if (value) drafts.set(draftKey, value); else drafts.delete(draftKey); }}
            sending={!!session?.sending} loadingHistory={!!session?.loading}
            uploading={!!attachmentUploading} attachmentCount={attachments.length} onSend={onSend} onStop={onStop}>
            <Upload
              accept=".png,.jpg,.jpeg,.webp,.gif,.pdf,.docx,.csv,.tsv,.xlsx,.txt,.md,.json,.yaml,.yml"
              multiple
              showUploadList={false}
              beforeUpload={(file) => {
                if (!onUploadAttachment) return Upload.LIST_IGNORE;
                void onUploadAttachment(file as File).catch((error) => {
                  message.error(error instanceof Error ? error.message : 'Attachment upload failed.');
                });
                return Upload.LIST_IGNORE;
              }}
              disabled={!!session?.sending || attachmentUploading || !onUploadAttachment || attachments.length >= 8}
            >
              <Button data-bio-help="canvas.attach" size="large" icon={<PaperClipOutlined />}
                loading={attachmentUploading} aria-label="Attach file" />
            </Upload>
          </SpecialistChatComposer>
          {session?.error && (
            <div role="alert" style={{ color: '#dc2626', fontSize: 14, maxHeight: 80, overflowY: 'auto', overflowWrap: 'anywhere' }}>{session.error}</div>
          )}
          </div>
        </div>
      )}
    </Drawer>
  );
};

export default WorkerChatDrawer;
