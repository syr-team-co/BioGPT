import {
  Card,
  Empty,
  GetProps,
  Tree,
  TreeDataNode,
  Typography,
  Image,
  Button,
  Spin,
  Modal,
  Input,
  InputNumber,
  message,
  Upload,
  UploadProps,
  Table,
  Space,
  Tooltip,
  Tag,
  Popconfirm,
  Switch,
} from "antd";
import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FilePreviewVO, NotebookOutputPreviewVO, NotebookPreviewVO } from "../../apis/type";
import apis from "../../apis";
import { displayRoot, indexFileTree, isCollectionKey } from './fileTree';
import { DirectoryCache } from './directoryCache';
import PageTour from '../../components/QuickTours/PageTour';
import './index.scss'
import {
  FileTextOutlined,
  FolderOpenOutlined,
  ReloadOutlined,
  UploadOutlined,
  FileImageOutlined,
  FileExcelOutlined,
  FilePdfOutlined,
  EditOutlined,
  SaveOutlined,
  CloseOutlined,
  MinusSquareOutlined,
  DeleteOutlined,
  BorderOutlined,
  CheckSquareOutlined,
  DownloadOutlined,
  ZoomInOutlined,
  ZoomOutOutlined,
  ColumnWidthOutlined,
  CodeOutlined,
  FullscreenOutlined,
} from "@ant-design/icons";
import TreeTitleWithMenu from "./components/TreeTitleWithMenu";
import TreeTitle from "./components/TreeTitle";
import { createCreateNewFolderDTO, createDeleteFileFolderDTO } from "../../apis/creator";
import { ResizableBox } from 'react-resizable';
import 'react-resizable/css/styles.css';

const normalizeUiPath = (value: string): string => String(value || '').replace(/\\/g, '/');

const getPathBaseName = (value: string): string => {
  const normalized = normalizeUiPath(value);
  return normalized.split('/').filter(Boolean).pop() || normalized || 'unknown';
};


type DirectoryTreeProps = GetProps<typeof Tree.DirectoryTree>;
type FileTreeNode = TreeDataNode & {
  key: React.Key;
  title?: React.ReactNode;
  fileName?: string;
  isLeaf?: boolean;
  children?: FileTreeNode[];
};
type BrowserUploadFile = File & { webkitRelativePath?: string };

const { DirectoryTree } = Tree;
const { TextArea } = Input;

const UPLOAD_IGNORE_NAMES = new Set(['.git', 'node_modules', '.venv', '__pycache__', '.cache']);
const UPLOAD_SIZE_UNITS = ['B', 'KB', 'MB', 'GB'];

const formatUploadSize = (bytes: number): string => {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < UPLOAD_SIZE_UNITS.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(unitIndex === 0 ? 0 : 1)} ${UPLOAD_SIZE_UNITS[unitIndex]}`;
};

const getUploadPathParts = (file: BrowserUploadFile): string[] => {
  const relativePath = String(file.webkitRelativePath || file.name || '').replace(/\\/g, '/');
  return relativePath.split('/').filter(Boolean);
};

const shouldSkipDroppedFile = (file: BrowserUploadFile, showHidden: boolean): boolean => {
  const parts = getUploadPathParts(file);
  if (parts.length === 0) return true;
  return parts.some((part) => {
    const lower = part.toLowerCase();
    if (UPLOAD_IGNORE_NAMES.has(lower)) return true;
    return !showHidden && part.startsWith('.');
  });
};

function fileIcon(node: { isLeaf?: boolean; title?: unknown }) {
  if (!node.isLeaf) return <FolderOpenOutlined data-bio-help="files.directory" title="" style={{ color: 'orange' }} />;
  const extension = String(node.title || '').split('.').pop()?.toLowerCase();
  switch (extension) {
    case 'png': case 'jpg': case 'jpeg': return <FileImageOutlined data-bio-help="files.preview" title="" style={{ color: '#13c2c2' }} />;
    case 'csv': case 'xlsx': case 'xls': return <FileExcelOutlined data-bio-help="files.preview" title="" style={{ color: '#52c41a' }} />;
    case 'pdf': return <FilePdfOutlined data-bio-help="files.preview" title="" style={{ color: '#ff4d4f' }} />;
    case 'ipynb': return <CodeOutlined data-bio-help="files.preview" title="" style={{ color: '#f59e0b' }} />;
    default: return <FileTextOutlined data-bio-help="files.preview" title="" style={{ color: 'blue' }} />;
  }
}

const renderNotebookInlineText = (value: string): React.ReactNode[] => {
  return String(value || '').split(/(`[^`]*`)/g).filter(Boolean).map((part, index) => {
    if (part.startsWith('`') && part.endsWith('`')) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    return <React.Fragment key={index}>{part}</React.Fragment>;
  });
};

const SafeNotebookMarkdown = ({ source }: { source: string }) => {
  const lines = String(source || '').replace(/\r\n/g, '\n').split('\n');
  const nodes: React.ReactNode[] = [];
  let codeLines: string[] = [];
  let codeLanguage = '';
  let inFence = false;

  const flushCode = (key: string) => {
    if (!codeLines.length && !inFence) return;
    nodes.push(
      <pre className="notebook-markdown-code" key={key}>
        <code data-language={codeLanguage || undefined}>{codeLines.join('\n')}</code>
      </pre>
    );
    codeLines = [];
    codeLanguage = '';
  };

  lines.forEach((line, index) => {
    const fence = line.match(/^\s*```(.*)$/);
    if (fence) {
      if (inFence) {
        inFence = false;
        flushCode(`code-${index}`);
      } else {
        inFence = true;
        codeLanguage = String(fence[1] || '').trim();
      }
      return;
    }
    if (inFence) {
      codeLines.push(line);
      return;
    }

    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      const HeadingTag = `h${level}` as keyof JSX.IntrinsicElements;
      nodes.push(<HeadingTag key={index}>{renderNotebookInlineText(heading[2])}</HeadingTag>);
      return;
    }
    const unordered = line.match(/^\s*[-*+]\s+(.*)$/);
    if (unordered) {
      nodes.push(<div className="notebook-markdown-list-item" key={index}>• {renderNotebookInlineText(unordered[1])}</div>);
      return;
    }
    const ordered = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
    if (ordered) {
      nodes.push(<div className="notebook-markdown-list-item" key={index}>{ordered[1]}. {renderNotebookInlineText(ordered[2])}</div>);
      return;
    }
    const quote = line.match(/^\s*>\s?(.*)$/);
    if (quote) {
      nodes.push(<blockquote key={index}>{renderNotebookInlineText(quote[1])}</blockquote>);
      return;
    }
    if (!line.trim()) {
      nodes.push(<div className="notebook-markdown-spacer" key={index} />);
      return;
    }
    nodes.push(<p key={index}>{renderNotebookInlineText(line)}</p>);
  });
  if (inFence || codeLines.length) flushCode('code-final');

  return <div className="notebook-markdown">{nodes}</div>;
};

const NotebookOutput = ({ output }: { output: NotebookOutputPreviewVO }) => {
  const isSourceOnly = output.format === 'html-source' || output.format === 'javascript-source';
  const shouldStartOpen = output.format === 'image' || String(output.text || '').length < 4000;
  const label = output.format === 'error'
    ? `${output.errorName || 'Error'}${output.errorValue ? `: ${output.errorValue}` : ''}`
    : output.name || `Output ${output.index + 1}`;

  return (
    <details className={`notebook-output notebook-output-${output.format}`} open={shouldStartOpen}>
      <summary>
        <span>{label}</span>
        <span className="notebook-output-meta">
          {isSourceOnly ? 'safe source view · not executed' : output.outputType}
          {output.truncated ? ' · truncated' : ''}
        </span>
      </summary>
      <div className="notebook-output-body">
        {isSourceOnly && (
          <div className="notebook-safe-notice">
            Active HTML/JavaScript is shown as escaped source and is never executed.
          </div>
        )}
        {output.format === 'image' && output.imageDataUrl ? (
          <img className="notebook-output-image" src={output.imageDataUrl} alt={`Notebook output ${output.index + 1}`} />
        ) : output.format === 'markdown' ? (
          <SafeNotebookMarkdown source={output.text} />
        ) : (
          <pre>{output.text}</pre>
        )}
      </div>
    </details>
  );
};

const NotebookPreviewContent = ({
  notebook,
  onOpenFullscreen,
}: {
  notebook: NotebookPreviewVO;
  onOpenFullscreen?: () => void;
}) => {
  return (
    <div className="notebook-preview">
      <div className="notebook-preview-header">
        <div className="notebook-preview-title"><CodeOutlined /> Read-only Notebook Preview</div>
        <Space size={[6, 6]} wrap>
          <Tag color="gold">{notebook.cellCount} cells</Tag>
          {notebook.kernelName ? <Tag>{notebook.kernelName}</Tag> : null}
          {notebook.language ? <Tag color="blue">{notebook.language}</Tag> : null}
          <Tag color="green">Safe mode</Tag>
          {onOpenFullscreen ? (
            <Button data-bio-help="files.expand" size="small" icon={<FullscreenOutlined />} onClick={onOpenFullscreen}>
              Full screen
            </Button>
          ) : null}
        </Space>
        <Typography.Text type="secondary">
          Cells and saved outputs are displayed only. No notebook code is executed.
        </Typography.Text>
        {notebook.truncatedCells ? (
          <Typography.Text type="warning">Only the first {notebook.cells.length} cells are shown.</Typography.Text>
        ) : null}
      </div>
      <div className="notebook-cells">
        {notebook.cells.map((cell) => (
          <section className={`notebook-cell notebook-cell-${cell.cellType}`} key={cell.index}>
            <div className="notebook-cell-gutter">
              <span>Cell {cell.index + 1}</span>
              {cell.cellType === 'code' ? (
                <span>In [{cell.executionCount ?? ' '}]:</span>
              ) : (
                <span>{cell.cellType}</span>
              )}
            </div>
            <div className="notebook-cell-content">
              {cell.cellType === 'markdown' ? (
                <SafeNotebookMarkdown source={cell.source} />
              ) : (
                <pre className="notebook-cell-source"><code>{cell.source}</code></pre>
              )}
              {cell.sourceTruncated ? <div className="notebook-truncated-note">Cell source was truncated for preview.</div> : null}
              {cell.outputs.length ? (
                <div className="notebook-outputs">
                  {cell.outputs.map((output) => <NotebookOutput output={output} key={output.index} />)}
                </div>
              ) : null}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
};

const NotebookPreview = ({ notebook }: { notebook?: NotebookPreviewVO }) => {
  const [isFullscreenOpen, setIsFullscreenOpen] = useState(false);

  if (!notebook) {
    return <Empty description="Notebook preview data is unavailable." image={Empty.PRESENTED_IMAGE_SIMPLE} />;
  }
  if (notebook.error) {
    return <div className="notebook-preview-error">{notebook.error}</div>;
  }

  return (
    <>
      <NotebookPreviewContent notebook={notebook} onOpenFullscreen={() => setIsFullscreenOpen(true)} />
      <Modal
        title="Notebook Preview"
        open={isFullscreenOpen}
        onCancel={() => setIsFullscreenOpen(false)}
        footer={null}
        width="calc(100vw - 32px)"
        centered
        destroyOnClose
        styles={{
          body: {
            height: 'calc(100vh - 116px)',
            minHeight: 0,
            padding: 0,
            overflow: 'hidden',
            display: 'flex',
          },
        }}
      >
        <NotebookPreviewContent notebook={notebook} />
      </Modal>
    </>
  );
};

interface IFileProps {}
const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
const emptyPreview: FilePreviewVO = {
  type: '', metaText: '', csvResult: { dataSource: [], columns: [] },
  imgResult: '', txtResult: '', downloadUrl: '', figNotesMarkdown: '',
};
const buildBackendFileUrl = (tail: string): string => {
  const clean = (tail || '').replace(/\\/g, '/').replace(/^\/+/, '');
  const encoded = clean
    .split('/')
    .filter(Boolean)
    .map((seg) => encodeURIComponent(seg))
    .join('/');
  return `${API_BASE_URL}/file/files/${encoded}`;
};

const normalizePreviewUrl = (url: string, filePath?: string): string => {
  const raw = String(url || '').trim();
  if (!raw) return '';
  if (/^https?:\/\//i.test(raw) || raw.startsWith('/file/files/')) return raw;
  if (raw.startsWith('./files/')) return buildBackendFileUrl(raw.slice('./files/'.length));

  const sourcePath = String(filePath || '').replace(/\\/g, '/');
  const idx = sourcePath.toLowerCase().indexOf('/files/');
  if (idx >= 0) return buildBackendFileUrl(sourcePath.slice(idx + '/files/'.length));

  const rawPath = raw.replace(/\\/g, '/');
  const rawIdx = rawPath.toLowerCase().indexOf('/files/');
  if (rawIdx >= 0) return buildBackendFileUrl(rawPath.slice(rawIdx + '/files/'.length));

  return raw;
};

type DocxPreviewProps = {
  readOnly?: boolean;
  url: string;
  fileName: string;
  onSave: (blob: Blob) => Promise<void>;
};

const DocxPreview: React.FC<DocxPreviewProps> = ({ url, fileName, onSave, readOnly }) => {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const styleRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [editMode, setEditMode] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const renderDocx = async () => {
      const bodyEl = bodyRef.current;
      const styleEl = styleRef.current;
      if (!url || !bodyEl || !styleEl) return;

      setLoading(true);
      setError("");
      setEditMode(false);
      bodyEl.innerHTML = "";
      styleEl.innerHTML = "";

      try {
        const [response, { renderAsync }] = await Promise.all([
          fetch(url, { signal: controller.signal }), import("docx-preview"),
        ]);
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const buffer = await response.arrayBuffer();
        if (controller.signal.aborted) return;
        await renderAsync(buffer, bodyEl, styleEl, {
          className: "docx-preview",
          inWrapper: true,
          breakPages: true,
          ignoreLastRenderedPageBreak: false,
          renderHeaders: true,
          renderFooters: true,
          renderFootnotes: true,
          renderEndnotes: true,
          renderComments: false,
          useBase64URL: true,
        });
      } catch (err) {
        if (!controller.signal.aborted) {
          const msg = err instanceof Error ? err.message : String(err || "Unknown error");
          setError(`Failed to render DOCX preview: ${msg}`);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };

    renderDocx();

    return () => {
      controller.abort();
      if (bodyRef.current) bodyRef.current.innerHTML = "";
      if (styleRef.current) styleRef.current.innerHTML = "";
    };
  }, [url]);

  useEffect(() => {
    if (bodyRef.current) {
      bodyRef.current.contentEditable = editMode ? "true" : "false";
    }
  }, [editMode]);

  const handleSaveDocx = async () => {
    const bodyEl = bodyRef.current;
    if (!bodyEl) return;

    setSaving(true);
    try {
      const blockNodes = Array.from(
        bodyEl.querySelectorAll("h1,h2,h3,h4,h5,h6,p,li,table tr")
      ) as HTMLElement[];
      const lines = blockNodes
        .map((node) => String(node.innerText || "").replace(/\s+\n/g, "\n").trim())
        .filter(Boolean);
      const textLines = lines.length ? lines : String(bodyEl.innerText || "").split(/\n+/).map((line) => line.trim()).filter(Boolean);
      if (!textLines.length) {
        throw new Error("No editable document text found.");
      }
      const { Document: DocxDocument, Packer, Paragraph, TextRun } = await import("docx");
      const doc = new DocxDocument({
        sections: [
          {
            properties: {},
            children: textLines.map((line) => new Paragraph({
              children: [new TextRun(line)],
              spacing: { after: 160 },
            })),
          },
        ],
      });
      const blob = await Packer.toBlob(doc);
      await onSave(blob);
      setEditMode(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || "Unknown error");
      message.error(`Failed to save DOCX: ${msg}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="docx-preview-shell">
      <div className="docx-preview-toolbar">
        <div className="document-toolbar-main">
          <span className="document-toolbar-icon docx"><FileTextOutlined /></span>
          <span className="document-toolbar-title">{fileName || "DOCX Preview"}</span>
          {loading && <Tag color="processing">Rendering</Tag>}
          {editMode && <Tag color="warning">Editing</Tag>}
          {error && <Tag color="error">Preview Error</Tag>}
        </div>
        <Space className="document-toolbar-actions" size={8} wrap>
          {readOnly ? <Tag>Read-only</Tag> : editMode ? (
            <>
              <Button size="small" icon={<CloseOutlined />} onClick={() => setEditMode(false)} disabled={saving}>
                Cancel
              </Button>
              <Button data-bio-help="files.docxSave" size="small" type="primary" icon={<SaveOutlined />} loading={saving} onClick={handleSaveDocx}>
                Save DOCX
              </Button>
            </>
          ) : (
            <Button data-bio-help="files.docxEdit" size="small" icon={<EditOutlined />} onClick={() => setEditMode(true)} disabled={loading || Boolean(error)}>
              Edit
            </Button>
          )}
          <Button data-bio-help="files.download" size="small" icon={<DownloadOutlined />} href={`${url}?n=download`} download target="_blank">
            Download
          </Button>
        </Space>
      </div>
      {error ? (
        <Empty
          className="docx-preview-error"
          description={<Typography.Text type="secondary">{error}</Typography.Text>}
          image={Empty.PRESENTED_IMAGE_SIMPLE}
        />
      ) : null}
      <div ref={styleRef} className="docx-preview-styles" />
      <div ref={bodyRef} className={`docx-preview-body ${editMode ? "is-editing" : ""}`} />
    </div>
  );
};

type PdfTextPatch = {
  id: string;
  page: number;
  x: number;
  y: number;
  size: number;
  text: string;
};

type PdfPreviewProps = {
  readOnly?: boolean;
  url: string;
  fileName: string;
  onSave: (blob: Blob) => Promise<void>;
};

const PdfPreview: React.FC<PdfPreviewProps> = ({ url, fileName, onSave, readOnly }) => {
  const [editMode, setEditMode] = useState(false);
  const [saving, setSaving] = useState(false);
  const [zoom, setZoom] = useState(125);
  const [text, setText] = useState("");
  const [page, setPage] = useState(1);
  const [x, setX] = useState(72);
  const [y, setY] = useState(120);
  const [size, setSize] = useState(12);
  const [patches, setPatches] = useState<PdfTextPatch[]>([]);

  useEffect(() => {
    setEditMode(false);
    setText("");
    setPage(1);
    setX(72);
    setY(120);
    setSize(12);
    setPatches([]);
  }, [url]);

  const pdfSrc = `${url}#toolbar=0&navpanes=0&scrollbar=1&view=FitH&zoom=${zoom}`;

  const addPatch = () => {
    const value = text.trim();
    if (!value) {
      message.info("Enter text to add to the PDF.");
      return;
    }
    setPatches((prev) => [
      ...prev,
      {
        id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
        page: Math.max(1, Number(page) || 1),
        x: Math.max(0, Number(x) || 0),
        y: Math.max(0, Number(y) || 0),
        size: Math.max(6, Number(size) || 12),
        text: value,
      },
    ]);
    setText("");
  };

  const handleSavePdf = async () => {
    if (!patches.length) {
      message.info("Add at least one PDF text edit before saving.");
      return;
    }
    setSaving(true);
    try {
      const [response, { PDFDocument, StandardFonts, rgb }] = await Promise.all([
        fetch(url), import("pdf-lib"),
      ]);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const sourceBytes = await response.arrayBuffer();
      const pdfDoc = await PDFDocument.load(sourceBytes);
      const font = await pdfDoc.embedFont(StandardFonts.Helvetica);
      const pages = pdfDoc.getPages();

      patches.forEach((patch) => {
        const targetPage = pages[Math.min(Math.max(1, patch.page), pages.length) - 1];
        if (!targetPage) return;
        const { height } = targetPage.getSize();
        targetPage.drawText(patch.text, {
          x: patch.x,
          y: Math.max(0, height - patch.y),
          size: patch.size,
          font,
          color: rgb(0.05, 0.11, 0.22),
          lineHeight: patch.size * 1.25,
        });
      });

      const bytes = await pdfDoc.save();
      const browserBytes = Uint8Array.from(bytes);
      await onSave(new Blob([browserBytes], { type: "application/pdf" }));
      setPatches([]);
      setEditMode(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || "Unknown error");
      message.error(`Failed to save PDF: ${msg}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="pdf-preview-shell">
      <div className="pdf-preview-toolbar">
        <div className="document-toolbar-main">
          <span className="document-toolbar-icon pdf"><FilePdfOutlined /></span>
          <span className="document-toolbar-title">{fileName || "PDF Preview"}</span>
          {editMode && <Tag color="warning">Editing</Tag>}
          {patches.length ? <Tag color="blue">{patches.length} edit(s)</Tag> : null}
        </div>
        <Space className="document-toolbar-actions" size={8} wrap>
          <Tooltip title="Zoom out">
            <Button aria-label="Zoom out" size="small" icon={<ZoomOutOutlined />} onClick={() => setZoom((value) => Math.max(75, value - 25))} />
          </Tooltip>
          <Button data-bio-help="files.resetZoom" size="small" icon={<ColumnWidthOutlined />} onClick={() => setZoom(125)}>
            {zoom}%
          </Button>
          <Tooltip title="Zoom in">
            <Button aria-label="Zoom in" size="small" icon={<ZoomInOutlined />} onClick={() => setZoom((value) => Math.min(200, value + 25))} />
          </Tooltip>
          {readOnly ? <Tag>Read-only</Tag> : editMode ? (
            <>
              <Button data-bio-help="files.pdfAdd" size="small" onClick={addPatch}>Add Text</Button>
              <Button data-bio-help="files.pdfCancel" size="small" icon={<CloseOutlined />} onClick={() => { setEditMode(false); setPatches([]); }} disabled={saving}>Cancel</Button>
              <Button data-bio-help="files.pdfSave" size="small" type="primary" icon={<SaveOutlined />} loading={saving} onClick={handleSavePdf}>Save PDF</Button>
            </>
          ) : (
            <Button data-bio-help="files.pdfEdit" size="small" icon={<EditOutlined />} onClick={() => setEditMode(true)}>Edit</Button>
          )}
          <Button data-bio-help="files.download" size="small" icon={<DownloadOutlined />} href={`${url}?n=download`} download target="_blank">
            Download
          </Button>
        </Space>
      </div>
      <div className={`pdf-preview-workspace ${editMode ? "has-edit-panel" : ""}`}>
        <div className="pdf-preview-frame-wrap">
          <iframe src={pdfSrc} title="PDF Preview" />
        </div>
        {editMode && (
          <aside className="pdf-edit-panel">
            <div className="pdf-edit-panel-title">Text Overlay</div>
            <Input.TextArea
              data-bio-help="files.pdfAdd" aria-label="Text to add to the PDF"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Text to add to the PDF"
              autoSize={{ minRows: 4, maxRows: 7 }}
            />
            <div className="pdf-edit-grid">
              <label>Page<InputNumber size="small" min={1} value={page} onChange={(value) => setPage(Number(value || 1))} /></label>
              <label data-bio-help="files.pdfPosition">X<InputNumber size="small" min={0} value={x} onChange={(value) => setX(Number(value || 0))} /></label>
              <label data-bio-help="files.pdfPosition">Y<InputNumber size="small" min={0} value={y} onChange={(value) => setY(Number(value || 0))} /></label>
              <label>Size<InputNumber size="small" min={6} max={72} value={size} onChange={(value) => setSize(Number(value || 12))} /></label>
            </div>
            <Typography.Text type="secondary">
              Coordinates are measured from the top-left of the page. Save writes overlays into the PDF.
            </Typography.Text>
            {patches.length ? (
              <div className="pdf-edit-list">
                {patches.map((patch) => (
                  <Tag
                    key={patch.id}
                    closable
                    onClose={(event) => {
                      event.preventDefault();
                      setPatches((prev) => prev.filter((item) => item.id !== patch.id));
                    }}
                  >
                    p{patch.page} ({patch.x},{patch.y}) {patch.text.slice(0, 24)}
                  </Tag>
                ))}
              </div>
            ) : null}
          </aside>
        )}
      </div>
    </div>
  );
};

const FileManager: React.FC<IFileProps> = () => {
  const [isRootModalOpen, setIsRootModalOpen] = useState(false)
  const [rootFolderName, setRootFolderName] = useState('')
  const [revision, setRevision] = useState(0);
  const [folders] = useState(() => new DirectoryCache(
    async (path, signal) => (await apis.getFileDirs(path, signal)).data,
    () => setRevision(n => n + 1),
  ));
  const [filter, setFilter] = useState('');
  const treeContainer = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(500);
  const [showHiddenTreeNodes, setShowHiddenTreeNodes] = useState(false);
  const [expandedKeys, setExpandedKeys] = useState<React.Key[]>([]);
  const [openCollections, setOpenCollections] = useState<string[]>([]);
  const [closedMatches, setClosedMatches] = useState<string[]>([]);
  const [selectedKeys, setSelectedKeys] = useState<React.Key[]>([]);
  const [checkedKeys, setCheckedKeys] = useState<React.Key[]>([]);
  const workDir = folders.root;
  const getFileDirs = useCallback((path = '') => folders.load(path, true), [folders]);
  const [previewDataLoading, setPreviewDataLoading] = useState(false);
  const previewRequest = useRef<AbortController>();
  const tree = useMemo(() => folders.tree(showHiddenTreeNodes), [folders, revision, showHiddenTreeNodes]);
  const { entries: filtered, collectionKeys } = useMemo(() => displayRoot(tree, filter), [tree, filter]);
  // Searching opens matching collections without changing the user's unfiltered view.
  const searching = Boolean(filter.trim());
  const visibleExpandedKeys = useMemo(() => [
    ...expandedKeys,
    ...collectionKeys.filter(key => searching ? !closedMatches.includes(key) : openCollections.includes(key)),
  ], [expandedKeys, collectionKeys, searching, closedMatches, openCollections]);
  const byPath = useMemo(() => indexFileTree(tree), [tree]);

  const onCheck: DirectoryTreeProps['onCheck'] = keys => {
    setCheckedKeys((Array.isArray(keys) ? keys : keys.checked).filter(key => byPath.has(String(key)) && !byPath.get(String(key))?.disableCheckbox));
  };

  const handleBatchDelete = async () => {
    // Only explicitly selected entries. A selected parent already includes its children.
    const selected = new Set(checkedKeys.map(String));
    const items = Array.from(selected).filter(key => {
      if (!byPath.has(key) || byPath.get(key)?.disableCheckbox) return false;
      for (let parent = folders.parent(key); parent; parent = folders.parent(parent)) {
        if (selected.has(parent)) return false;
      }
      return true;
    });
    const changed = new Set<string>();
    try {
      for (const path of items) {
        await apis.deleteFileFolder(createDeleteFileFolderDTO(path, byPath.get(path)!.title));
        changed.add(folders.parent(path));
      }
      message.success('Deleted ' + items.length + ' item(s).');
      setCheckedKeys([]);
    } catch {
      message.error('Delete failed.');
    } finally {
      await Promise.all(Array.from(changed, getFileDirs));
    }
  };

  const handleSelectAll = () => {
    const visible: string[] = [];
    const expanded = new Set(visibleExpandedKeys);
    const visit = (rows: typeof tree) => rows.forEach(row => {
      if (row.isLeaf && !row.disableCheckbox) visible.push(row.key);
      else if (expanded.has(row.key)) visit(row.children || []);
    });
    if (!checkedKeys.length) visit(filtered);
    setCheckedKeys(visible);
  };

  const [previewData, setPreviewData] = useState<FilePreviewVO>(emptyPreview);

  const [isEditingNotes, setIsEditingNotes] = useState(false);
  const [editingNotes, setEditingNotes] = useState('');
  const [isEditingFigNotes, setIsEditingFigNotes] = useState(false);
  const [editingFigNotes, setEditingFigNotes] = useState('');
  const [saveLoading, setSaveLoading] = useState(false);
  const [figNotesSaveLoading, setFigNotesSaveLoading] = useState(false);
  const [currentFilePath, setCurrentFilePath] = useState('');
  const readOnly = Boolean(byPath.get(currentFilePath)?.readOnly);
  const currentFileBaseName = useMemo(() => getPathBaseName(currentFilePath), [currentFilePath]);

  useEffect(() => {
    setExpandedKeys(prev => prev.filter(key => byPath.has(String(key))));
    setCheckedKeys(prev => prev.filter(key => byPath.has(String(key))));
    setSelectedKeys(prev => prev.filter(key => byPath.has(String(key))));
  }, [byPath]);

  useEffect(() => {
    if (!currentFilePath || byPath.has(currentFilePath)) return;
    previewRequest.current?.abort();
    setPreviewDataLoading(false);
    setCurrentFilePath('');
    setPreviewData(emptyPreview);
    setEditingNotes('');
    setEditingFigNotes('');
    setIsEditingNotes(false);
    setIsEditingFigNotes(false);
  }, [byPath, currentFilePath]);

  // [闁哄倹婢橀·鍍?濠㈣泛瀚幃濠囨嚍閸屾粌浠悘鐐存礀缁?闁硅埖锚瑜?
  const onExpand: DirectoryTreeProps['onExpand'] = (keys, { node, expanded }) => {
    const path = String(node.key);
    if (isCollectionKey(path)) {
      if (searching) setClosedMatches(prev => expanded ? prev.filter(key => key !== path) : [...prev, path]);
      else setOpenCollections(prev => expanded ? [...prev, path] : prev.filter(key => key !== path));
      return;
    }
    const physicalKeys = keys.filter(key => byPath.has(String(key)));
    if (expanded) {
      setExpandedKeys(physicalKeys);
      void folders.load(path);
    } else {
      folders.cancel(path);
      setExpandedKeys(physicalKeys.filter(key => !String(key).startsWith(path + '/')));
    }
  };

  const handleCollapseAll = () => {
    expandedKeys.forEach(key => folders.cancel(String(key)));
    setExpandedKeys([]);
    setOpenCollections([]);
    setClosedMatches(collectionKeys);
  };

  const refreshContents = useCallback(async (path: string) => {
    setExpandedKeys(keys => keys.includes(path) ? keys : [...keys, path]);
    await getFileDirs(path);
  }, [getFileDirs]);

  async function getFilePreview(name: string, path: string) {
    previewRequest.current?.abort();
    const controller = new AbortController();
    previewRequest.current = controller;
    setCurrentFilePath(path);
    setPreviewData(emptyPreview);
    setIsEditingNotes(false);
    setIsEditingFigNotes(false);
    setEditingNotes('');
    setEditingFigNotes('');
    setPreviewDataLoading(true);
    try {
      const res = await apis.getFilePreview(name, path, controller.signal);
      if (controller.signal.aborted) return;
      const data = res.data;
      setPreviewData(data);
      setEditingNotes(data.dataNotes || data.metaText || '');
      setEditingFigNotes(data.figNotesMarkdown || '');
    } catch (error) {
      if (!controller.signal.aborted) {
        const detail = (error as { data?: { msg?: string } })?.data?.msg;
        message.error(detail || 'Failed to load preview.');
      }
    } finally {
      if (!controller.signal.aborted) setPreviewDataLoading(false);
    }
  }

  const handleSaveNotes = async () => {
    if (!currentFilePath) return;
    const target = previewRequest.current;
    setSaveLoading(true);
    try {
        await apis.saveNotes(currentFilePath, editingNotes);
        if (target?.signal.aborted) return;
        message.success("Notes saved successfully!");
        setPreviewData(prev => ({ ...prev, metaText: editingNotes, dataNotes: editingNotes }));
        setIsEditingNotes(false);
    } catch (e) {
        message.error("Failed to save notes.");
    } finally {
        setSaveLoading(false);
    }
  };

  const handleSaveFigNotes = async () => {
    if (!currentFilePath) return;
    const target = previewRequest.current;
    setFigNotesSaveLoading(true);
    try {
        const res = await apis.saveFigNotes(currentFilePath, editingFigNotes);
        if (target?.signal.aborted) return;
        const artifact = res?.data?.artifact;
        const nextMarkdown = artifact?.figNotesMarkdown ?? editingFigNotes;
        message.success("Fig Notes saved successfully!");
        setPreviewData(prev => ({
          ...prev,
          imageArtifact: artifact || prev.imageArtifact,
          figNotes: artifact?.figNotes || prev.figNotes,
          figNotesMarkdown: nextMarkdown,
        }));
        setEditingFigNotes(nextMarkdown);
        setIsEditingFigNotes(false);
    } catch (e) {
        message.error("Failed to save Fig Notes.");
    } finally {
        setFigNotesSaveLoading(false);
    }
  };

  const handleSaveCurrentFileBlob = async (blob: Blob, mimeType: string) => {
    if (!currentFilePath) {
      message.warning("No file selected.");
      return;
    }
    const target = previewRequest.current;
    const normalizedFilePath = normalizeUiPath(currentFilePath);
    const fileName = getPathBaseName(normalizedFilePath);
    const lastSlashIndex = normalizedFilePath.lastIndexOf('/');
    const dirPath = lastSlashIndex !== -1 ? normalizedFilePath.substring(0, lastSlashIndex) : normalizeUiPath(workDir || './files');
    const fileObj = new File([blob], fileName, { type: mimeType });

    message.loading({ content: `Saving ${fileName}...`, key: 'saveDocumentFile', duration: 0 });
    await apis.uploadFile({ file: fileObj, path: dirPath });
    message.success({ content: `${fileName} saved.`, key: 'saveDocumentFile' });
    if (!target?.signal.aborted) await getFilePreview(fileName, currentFilePath);
    await getFileDirs(dirPath);
  };

  const handleCustomUpload: UploadProps['customRequest'] = async (options) => {
    const { file, onSuccess, onError } = options;
    try {
      message.loading({ content: 'Uploading...', key: 'uploading' });
      await apis.uploadFile({
        file: file as File,
        path: normalizeUiPath(workDir || './files'),
      });
      message.success({ content: 'Upload Successful!', key: 'uploading' });
      if (onSuccess) onSuccess("ok");
      await getFileDirs();
    } catch (err) {
      message.error({ content: 'Upload Failed.', key: 'uploading' });
      if (onError) onError(err as Error);
    }
  };

  const handleDropUpload = useCallback(async (files: File[], targetPath: string) => {
    const normalizedTargetPath = normalizeUiPath(targetPath);
    const acceptedFiles = files.filter((file) => !shouldSkipDroppedFile(file as BrowserUploadFile, showHiddenTreeNodes));
    const skippedCount = files.length - acceptedFiles.length;
    const totalSize = acceptedFiles.reduce((sum, file) => sum + (file.size || 0), 0);

    if (acceptedFiles.length === 0) {
      message.info(skippedCount > 0 ? 'All dropped files were skipped by hidden/cache ignore rules.' : 'No files to upload.');
      return;
    }

    await new Promise<void>((resolve) => {
      Modal.confirm({
        title: `Copy ${acceptedFiles.length} file(s) to ${getPathBaseName(normalizedTargetPath)}?`,
        content: (
          <div>
            <div>Target: {normalizedTargetPath}</div>
            <div>Total size: {formatUploadSize(totalSize)}</div>
            {skippedCount > 0 && (
              <div style={{ marginTop: 8 }}>
                Skipping {skippedCount} hidden/cache item(s): .git, node_modules, .venv, __pycache__, .cache, and dot-prefixed items while Hidden is off.
              </div>
            )}
          </div>
        ),
        okText: 'Copy',
        cancelText: 'Cancel',
        onCancel: () => resolve(),
        onOk: async () => {
          const key = 'dropUpload';
          try {
            message.loading({ content: `Uploading 0/${acceptedFiles.length}...`, key, duration: 0 });
            for (let index = 0; index < acceptedFiles.length; index += 1) {
              await apis.uploadFile({ file: acceptedFiles[index], path: normalizedTargetPath });
              message.loading({ content: `Uploading ${index + 1}/${acceptedFiles.length}...`, key, duration: 0 });
            }
            message.success({ content: `Uploaded ${acceptedFiles.length} file(s).`, key });
            await refreshContents(normalizedTargetPath);
          } catch (error) {
            message.error({ content: 'Drag upload failed.', key });
          } finally {
            resolve();
          }
        },
      });
    });
  }, [refreshContents, showHiddenTreeNodes]);

  useEffect(() => {
    void folders.load();
    const observer = new ResizeObserver(([entry]) => setHeight(Math.max(1, Math.floor(entry.contentRect.height))));
    if (treeContainer.current) observer.observe(treeContainer.current);
    return () => {
      observer.disconnect();
      folders.cancel();
      previewRequest.current?.abort();
    };
  }, [folders]);

  const renderTreeTitle = useCallback((node: TreeDataNode) => {
    const path = String(node.key);
    if (isCollectionKey(path)) {
      return <div className="file-tree-node" title="Virtual collection · expand to access the original projects"
        onDragOver={event => { event.preventDefault(); event.dataTransfer.dropEffect = 'none'; }}
        onDrop={event => { event.preventDefault(); event.stopPropagation(); }}>
        <span className="file-tree-node__name">{String(node.title)}</span>
        <Tag color="blue">{node.children?.length} projects</Tag>
      </div>;
    }
    const entry = byPath.get(path);
    if (entry?.readOnly) return <div className="file-tree-node" title="Read-only Windows data"
      onDragOver={event => { event.preventDefault(); event.dataTransfer.dropEffect = 'none'; }}
      onDrop={event => { event.preventDefault(); event.stopPropagation(); }}>
      <span className="file-tree-node__name">{entry.title}</span>
      {!node.isLeaf && <>
        {entry.title === 'raw' && <Tag>Read-only</Tag>}
        <Button data-bio-help="files.refreshFolder" aria-label="Refresh folder" size="small" type="text"
          icon={<ReloadOutlined />} onClick={e => { e.stopPropagation(); void refreshContents(path); }} />
      </>}
    </div>;
    const refreshParent = () => getFileDirs(folders.parent(path));
    return node.isLeaf
      ? <TreeTitle treeData={node} refreshFileList={refreshParent} />
      : <TreeTitleWithMenu treeData={node} protectRoot={entry?.windowsLink} refreshFileList={refreshParent}
          refreshContents={() => refreshContents(path)} failed={folders.failed.has(path)}
          handleDropUpload={handleDropUpload} />;
  }, [byPath, folders, revision, getFileDirs, refreshContents, handleDropUpload]);

  const onSelect: DirectoryTreeProps['onSelect'] = (keys, info) => {
    // DirectoryTree's Shift range can include an otherwise non-selectable row.
    setSelectedKeys(keys.filter(key => byPath.has(String(key))));
    if (!info.node.isLeaf) return;
    const node = info.node as FileTreeNode;
    const fileName = node.fileName || String(node.title || '');
    const filePath = String(node.key || '');
    if (filePath) void getFilePreview(fileName, filePath);
  };

  const handleCreateRootFolder = async () => {
    const folderName = rootFolderName.trim();
    if (!folderName) { message.warning('Folder name cannot be empty.'); return }
    setRootFolderName('');
    setIsRootModalOpen(false);
    try {
      await apis.createNewFolder(createCreateNewFolderDTO(folderName, normalizeUiPath(workDir || "./files")))
      await getFileDirs()
    } catch {
      message.error('Failed to create root folder.');
    }
  }

  // === 婵炴挸寮堕悡瀣紣閸曨噮娼旈柛鏍ф惈閻?(缂備礁鐗婇悗顒勬嚊椤忓牃鍋撻崒姘卞畨闁? ===
  const renderNotesCard = (fullHeight: boolean = false) => (
    <Card
      className={`metaText data-notes-compact ${isEditingNotes ? 'editing' : ''} ${fullHeight ? 'meta-only-card' : ''}`}
      title={
        <div className="data-notes-title">
          <span data-bio-help="files.notes" className="data-notes-title-text">Data Notes</span>
          {currentFilePath && !readOnly && (
            !isEditingNotes ? (
              <Button data-bio-help="files.notes" type="text" icon={<EditOutlined />} size="small" onClick={() => { setEditingNotes(previewData.dataNotes || previewData.metaText || ''); setIsEditingNotes(true); }}>Edit</Button>
            ) : (
              <Space>
                <Button type="text" icon={<CloseOutlined />} size="small" onClick={() => setIsEditingNotes(false)}>Cancel</Button>
                <Button data-bio-help="files.saveNotes" type="primary" icon={<SaveOutlined />} size="small" loading={saveLoading} onClick={handleSaveNotes}>Save</Button>
              </Space>
            )
          )}
        </div>
      }
      style={fullHeight ? { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' } : { width: '100%', flex: '0 0 auto', display: 'flex', flexDirection: 'column' }}
      styles={{ body: { overflow: 'auto', padding: isEditingNotes ? 0 : '8px 10px' }, header: { padding: '0 10px' } }}
    >
      {isEditingNotes ? (
        <TextArea className="meta-edit-textarea" value={editingNotes} onChange={(e) => setEditingNotes(e.target.value)} style={{ height: 74, resize: 'none' }} placeholder="Optional notes for this artifact. Research Workspace, Task Studio, and Specialists may use these notes as context." />
      ) : (
        <Typography.Paragraph className="data-notes-preview" ellipsis={{ rows: 2, expandable: false, tooltip: previewData.dataNotes || previewData.metaText || "No notes yet. Notes are optional." }}>
          {previewData.dataNotes || previewData.metaText || "No notes yet. Notes are optional."}
        </Typography.Paragraph>
      )}
    </Card>
  );

  const renderFigNotesCard = () => {
    const notesText = previewData.figNotesMarkdown || '';
    return (
      <Card
        className={`metaText data-notes-compact ${isEditingFigNotes ? 'editing' : ''}`}
        title={
          <div className="data-notes-title">
            <span data-bio-help="files.figNotes" className="data-notes-title-text">Fig Notes</span>
            {currentFilePath && !readOnly && previewData.type === 'image' && (
              !isEditingFigNotes ? (
                <Button data-bio-help="files.figNotes" type="text" icon={<EditOutlined />} size="small" onClick={() => { setEditingFigNotes(notesText); setIsEditingFigNotes(true); }}>Edit</Button>
              ) : (
                <Space>
                  <Button type="text" icon={<CloseOutlined />} size="small" onClick={() => setIsEditingFigNotes(false)}>Cancel</Button>
                  <Button data-bio-help="files.saveNotes" type="primary" icon={<SaveOutlined />} size="small" loading={figNotesSaveLoading} onClick={handleSaveFigNotes}>Save</Button>
                </Space>
              )
            )}
          </div>
        }
        style={{ width: '100%', flex: '0 0 auto', display: 'flex', flexDirection: 'column' }}
        styles={{ body: { overflow: 'auto', padding: isEditingFigNotes ? 0 : '8px 10px', maxHeight: 180 }, header: { padding: '0 10px' } }}
      >
        {isEditingFigNotes ? (
          <TextArea
            className="meta-edit-textarea"
            value={editingFigNotes}
            onChange={(e) => setEditingFigNotes(e.target.value)}
            style={{ height: 150, resize: 'none' }}
            placeholder="Fig Notes for this image: input, code, what the figure shows, interpretation, and edit history."
          />
        ) : (
          <Typography.Paragraph
            className="data-notes-preview"
            ellipsis={{ rows: 5, expandable: true, tooltip: notesText || "No Fig Notes yet." }}
          >
            {notesText || "No Fig Notes yet."}
          </Typography.Paragraph>
        )}
      </Card>
    );
  };

  const renderResultCard = () => {
    const resolvedDownloadUrl = normalizePreviewUrl(previewData.downloadUrl || '', currentFilePath);
    const tableResult = previewData.csvResult || { dataSource: [], columns: [] };
    const isDocumentPreview = ['docx', 'pdf', 'notebook'].includes(previewData.type);
    return (
      <Card
        className={`result ${isDocumentPreview ? 'result-document' : ''}`}
        title={<div>File Content {resolvedDownloadUrl && <a data-bio-help="files.download" href={resolvedDownloadUrl + '?n=download'} download target="_blank" rel="noreferrer">&nbsp;&nbsp;Download</a>}</div>}
        styles={{ header: { paddingLeft: '12px', paddingRight: '12px' }, body: { padding: isDocumentPreview ? 0 : '12px', flex: 1, overflow: 'hidden' } }}
        style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}
      >
        <div className={'result-preview-container'} style={{ height: '100%', overflow: isDocumentPreview ? 'hidden' : 'auto' }}>
          { previewData.type === '' && <Empty description={<Typography.Text style={{ color: 'gray' }}>Select a file to view</Typography.Text>} image={Empty.PRESENTED_IMAGE_SIMPLE} /> }
          { ['csv', 'xlsx'].includes(previewData.type) && <Table dataSource={tableResult.dataSource} columns={tableResult.columns} scroll={{ x: 'max-content', y: 400 }} size={"small"} pagination={false} /> }
          { previewData.type === 'txt' && <pre style={{ whiteSpace: 'pre-wrap', fontFamily: 'monospace', fontSize: '12px' }}>{previewData.txtResult}</pre> }
          { previewData.type === 'notebook' && <NotebookPreview notebook={previewData.notebookResult} /> }
          { previewData.type === 'pdf' && resolvedDownloadUrl && (
            <PdfPreview readOnly={readOnly}
              url={resolvedDownloadUrl}
              fileName={currentFileBaseName}
              onSave={(blob) => handleSaveCurrentFileBlob(blob, 'application/pdf')}
            />
          ) }
          { previewData.type === 'docx' && resolvedDownloadUrl && (
            <DocxPreview readOnly={readOnly}
              url={resolvedDownloadUrl}
              fileName={currentFileBaseName}
              onSave={(blob) => handleSaveCurrentFileBlob(blob, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')}
            />
          ) }
        </div>
      </Card>
    );
  };

  const renderPreviewSection = () => {
      const resolvedImgUrl = normalizePreviewUrl(previewData.imgResult || '', currentFilePath);
      // 1. 闁搞儱澧芥晶鏍尵鐠囪尙鈧?
      if (previewData.type === 'image' && resolvedImgUrl) {
          return (
            <div style={{ display: 'flex', flexDirection: 'column', height: '100%', width: '100%', overflow: 'hidden', gap: 10, padding: 10 }}>
                <div style={{ flex: 1, width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', overflow: 'hidden' }}>
                    <Image 
                        src={resolvedImgUrl} 
                        style={{ maxHeight: '100%', maxWidth: '100%', objectFit: 'contain' }}
                    />
                </div>
                {renderFigNotesCard()}
                <div style={{ flexShrink: 0, display: 'flex', justifyContent: 'center' }}>
                    <Button data-bio-help="files.download" type="link" href={resolvedImgUrl} download target="_blank">Download Image</Button>
                </div>
            </div>
          )
      }

      // 2. Default file preview: notes + content
      return (
          <div className={'file-preview-wrapper'} style={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0, minWidth: 0, flex: 1, gap: '12px' }}>
            <div className="preview-mode-toolbar">
              <div className="preview-file-meta">
                {currentFileBaseName ? (
                  <Tooltip title={currentFilePath}>
                    <Tag color="blue" className="preview-file-tag">{currentFileBaseName}</Tag>
                  </Tooltip>
                ) : (
                  <Tag className="preview-file-tag">No file selected</Tag>
                )}
                {previewData.type ? <Tag color="cyan">{String(previewData.type).toUpperCase()}</Tag> : null}
                {currentFilePath ? (
                  <Typography.Text className="preview-path-text" ellipsis={{ tooltip: currentFilePath }}>
                    {currentFilePath}
                  </Typography.Text>
                ) : null}
              </div>
            </div>

            <div className={'preview-top-section overview-only'} style={{ display: 'flex', flexDirection: 'column', flex: 1, gap: '10px', minHeight: 0 }}>
              {previewData.type !== 'notebook' ? renderNotesCard(false) : null}
              {renderResultCard()}
            </div>
          </div>
      );
  }

  return (
    <>
      <Card
        style={{ display: "flex", flexDirection: "column", height: '100%' }}
        styles={{ header: { paddingLeft: '12px', paddingRight: '12px' }, body: { flex: 1, padding: '12px', overflow: "hidden" } }}
        className={'file'}
        title={workDir ? 'File Manager · ' + workDir : 'File Manager'}
        extra={<PageTour id="files" />}
      >
        <div className={'file-content'} style={{ display: 'flex', height: '100%', gap: '12px' }}>
          
          <ResizableBox
            width={360}
            height={Infinity}
            axis="x"
            minConstraints={[200, 500]}
            maxConstraints={[800, window.innerHeight]}
            resizeHandles={['e']}
            handle={(h, ref) => (
              <span
                data-bio-help="files.resize"
                className={`custom-handle custom-handle-${h}`}
                ref={ref}
                style={{
                  position: 'absolute',
                  right: -10,
                  top: 0,
                  bottom: 0,
                  width: 20,
                  cursor: 'col-resize',
                  zIndex: 10,
                  display: 'flex',
                  justifyContent: 'center',
                  alignItems: 'center',
                }}
              >
                 <div style={{ width: 4, height: 40, borderRadius: 2, backgroundColor: '#d9d9d9' }} />
              </span>
            )}
            style={{ height: '100%', display: 'flex', flexDirection: 'column', position: 'relative' }}
          >
            <Card
              className={'file-dir'}
              title={<span data-bio-help="files.directory" className="file-dir-title">Directory</span>}
              type={"inner"}
              style={{ height: '100%', display: 'flex', flexDirection: 'column' }}
              styles={{ header: { paddingLeft: '12px', paddingRight: '12px' }, body: { padding: 0, flex: 1, overflow: "hidden", display: 'flex', flexDirection: 'column', minHeight: 0 } }}
            >
              <div className="file-dir-toolbar">
                <Space size={6} wrap>
                  <Button data-bio-help="files.newRoot" className={'root-btn'} type="primary" size="small" onClick={() => setIsRootModalOpen(true)}>New Folder</Button>
                  <Upload customRequest={handleCustomUpload} showUploadList={false}>
                    <Button data-bio-help="files.uploadRoot" icon={<UploadOutlined />} size="small">Upload</Button>
                  </Upload>
                </Space>
                <Space size={6} wrap className="file-dir-secondary-actions">
                  <Input data-bio-help="files.filter" aria-label="Filter projects, collections and root files" size="small" allowClear placeholder="Filter projects, collections and root files" value={filter}
                    onChange={event => { setFilter(event.target.value); setClosedMatches([]); setCheckedKeys([]); }} />
                  <Tooltip title={checkedKeys.length === 0 ? "Select visible files only, not entire folders" : "Clear selection"}>
                    <Button
                      className={'root-btn'}
                      size="small"
                      icon={checkedKeys.length === 0 ? <BorderOutlined /> : <CheckSquareOutlined />}
                      onClick={handleSelectAll}
                    >
                      {checkedKeys.length === 0 ? 'Select files' : 'Clear'}
                    </Button>
                  </Tooltip>
                  <Tooltip title={showHiddenTreeNodes ? "Hide dotfiles and cache folders" : "Show hidden dotfiles and cache folders"}>
                    <Switch
                      aria-label="Show hidden files and folders"
                      size="small"
                      checked={showHiddenTreeNodes}
                      checkedChildren="Hidden"
                      unCheckedChildren="Hidden"
                      onChange={setShowHiddenTreeNodes}
                    />
                  </Tooltip>
                  <Button data-bio-help="files.collapse" className={'root-btn'} size="small" icon={<MinusSquareOutlined />} onClick={handleCollapseAll}>Collapse</Button>
                  <Button data-bio-help="files.refreshRoot" size="small" loading={folders.busy()} icon={<ReloadOutlined />} onClick={() => getFileDirs()}>Refresh root</Button>
                </Space>
                {checkedKeys.length > 0 && (
                  <Popconfirm
                    title={`Delete ${checkedKeys.length} selected item(s)?`}
                    description="Selected folders include all contents, even hidden and unloaded files."
                    onConfirm={handleBatchDelete}
                    okText="Delete"
                    cancelText="Cancel"
                  >
                    <Button
                      data-bio-help="files.deleteSelected"
                      className="file-dir-delete-selected"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                    >
                      Delete Selected ({checkedKeys.length})
                    </Button>
                  </Popconfirm>
                )}
              </div>
              {folders.failed.has('') && <div role="alert">Could not read this directory. Use Refresh root to retry.</div>}
              <div className="file-dir-tree-wrap" ref={treeContainer}>
                {!workDir && !folders.failed.has('') && <Spin delay={150} />}
                {workDir && !filtered.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={filter ? 'No matching entries' : 'Empty directory'} />}
                {workDir && filtered.length > 0 && <DirectoryTree
                  height={height}
                  virtual
                  checkStrictly
                  multiple
                  checkable
                  showIcon
                  blockNode
                  className="file-dir-tree"
                  // [闁哄秶顭堢缓缍?濞达綀娉曢弫銈夊矗濡や礁浠橀悘鐐靛仦閳?expandedKeys闁挎稑鐬间簺闂?defaultExpandAll
                  expandedKeys={visibleExpandedKeys}
                  onExpand={onExpand}
                  onCheck={onCheck}
                  checkedKeys={checkedKeys}
                  selectedKeys={selectedKeys}
                  onSelect={onSelect}
                  treeData={filtered}
                  icon={node => folders.busy(String(node.eventKey)) ? <Spin size="small" /> : fileIcon(node)}
                  titleRender={renderTreeTitle}
                  expandAction="click"
                />}
              </div>
            </Card>
          </ResizableBox>
          
          <Card
            className={'file-preview'}
            title={<span data-bio-help="files.preview">Preview</span>}
            type={"inner"}
            style={{ flex: 1, height: '100%', display: 'flex', flexDirection: 'column', minWidth: 0 }}
            // [闁哄秶顭堢缓缍?闁告瑥鍘栭弲?Body 濞达綀娉曢弫?Flex 閻㈩垰鍟惇顒勬晬鐎涚挦dding 0闁挎稑鐬奸弫?index.scss 闁硅矇鍐ㄧ厬
            styles={{ 
                header: { paddingLeft: '12px', paddingRight: '12px' }, 
                body: { 
                    padding: 0, 
                    flex: 1, 
                    overflow: 'hidden', 
                    display: 'flex', 
                    flexDirection: 'column' 
                } 
            }}
          >
            {/* [闁哄秶顭堢缓缍?Spin 闁圭偓鍨跺褎顨囧Ο鍝勵唺 */}
            <Spin spinning={previewDataLoading} wrapperClassName="h-full" style={{ height: '100%', maxHeight: '100%' }}>
               <div style={{ height: '100%', width: '100%', display: 'flex', flexDirection: 'column' }}>
                  {renderPreviewSection()}
               </div>
            </Spin>
          </Card>
        </div>
      </Card>
      
      <Modal
        title={'Create Root Directory'}
        open={isRootModalOpen}
        onCancel={() => { setIsRootModalOpen(false); setRootFolderName('') }}
        onOk={handleCreateRootFolder}
      >
        <span>Root Directory Name: &nbsp;&nbsp;</span>
        <Input data-bio-help="files.newRoot" aria-label="Root directory name" value={rootFolderName} onChange={(e) => setRootFolderName(e.target.value)} />
      </Modal>
    </>
  )
}

export default memo(FileManager)
