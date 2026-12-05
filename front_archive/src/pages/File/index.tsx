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
import React, { memo, useEffect, useMemo, useRef, useState } from "react";
import { renderAsync } from "docx-preview";
import { Document as DocxDocument, Packer, Paragraph, TextRun } from "docx";
import { PDFDocument, StandardFonts, rgb } from "pdf-lib";
import { FilePreviewVO, NotebookOutputPreviewVO, NotebookPreviewVO } from "../../apis/type";
import apis from "../../apis";
import { renameKeys } from "../../utils/commonUtils";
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
import { useAppDispatch, useAppSelector } from "../../hooks/useReduxState";
import { setIsPrevDelete } from "../../reducers/slices/commonSlice";
import { createCreateNewFolderDTO, createDeleteFileFolderDTO } from "../../apis/creator";
import { ResizableBox } from 'react-resizable';
import 'react-resizable/css/styles.css';

const KEY_MAP = {
  name: 'title',
  path: 'key',
  isFile: 'isLeaf',
  dirList: 'children'
}

const normalizeUiPath = (value: string): string => String(value || '').replace(/\\/g, '/');

const getPathBaseName = (value: string): string => {
  const normalized = normalizeUiPath(value);
  return normalized.split('/').filter(Boolean).pop() || normalized || 'unknown';
};

const shouldHideTreeNode = (value: TreeDataNode, showHidden: boolean = false): boolean => {
  const title = String(value?.title || '').trim();
  if (!title) return false;
  const lower = title.toLowerCase();
  if (showHidden) return false;
  return title.startsWith('.') || lower === '__pycache__';
};

const normalizeTreeData = (data: TreeDataNode[], showHidden: boolean = false): TreeDataNode[] => {
  return (data || [])
    .map((item) => {
      const children = Array.isArray(item.children) ? normalizeTreeData(item.children, showHidden) : undefined;
      return {
        ...item,
        title: getPathBaseName(String(item.title || '')),
        key: normalizeUiPath(String(item.key || '')),
        children,
      };
    })
    .filter((item) => !shouldHideTreeNode(item, showHidden))
    .sort((a, b) => {
      const aIsDir = !a.isLeaf;
      const bIsDir = !b.isLeaf;
      if (aIsDir !== bIsDir) return aIsDir ? -1 : 1;
      return String(a.title || '').localeCompare(String(b.title || ''), undefined, { sensitivity: 'base' });
    });
};

type DirectoryTreeProps = GetProps<typeof Tree.DirectoryTree>;
type FileTreeNode = TreeDataNode & {
  key: React.Key;
  title?: React.ReactNode;
  fileName?: string;
  isLeaf?: boolean;
  children?: FileTreeNode[];
};
type GetFileDirsOptions = { showHidden?: boolean; preserveExpansion?: boolean };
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

type DirProcessFunctions = {
  refreshFileList: () => Promise<void> | void;
  handleDropUpload: (files: File[], targetPath: string) => Promise<void> | void;
}

const generateTreeData = (data: FileTreeNode[], dirProcessFunctions: DirProcessFunctions): TreeDataNode[] => {
  return data.map((item) => {
    const nodeTitle = String(item.title || '');
    if (item.children && !item.isLeaf) {
      return {
        ...item,
        key: item.key,
        fileName: nodeTitle,
        icon: <FolderOpenOutlined style={{ color: "orange" }} />,
        title: <TreeTitleWithMenu treeData={item} {...dirProcessFunctions} />,
        children: generateTreeData(item.children, dirProcessFunctions),
      };
    }

    let FileIcon = <FileTextOutlined style={{ color: 'blue' }} />;
    const lowerFileName = nodeTitle.toLowerCase();
    if (lowerFileName.endsWith('.png') || lowerFileName.endsWith('.jpg') || lowerFileName.endsWith('.jpeg')) {
        FileIcon = <FileImageOutlined style={{ color: '#13c2c2' }} />;
    } else if (lowerFileName.endsWith('.csv') || lowerFileName.endsWith('.xlsx') || lowerFileName.endsWith('.xls')) {
        FileIcon = <FileExcelOutlined style={{ color: '#52c41a' }} />;
    } else if (lowerFileName.endsWith('.pdf')) {
        FileIcon = <FilePdfOutlined style={{ color: '#ff4d4f' }} />;
    } else if (lowerFileName.endsWith('.ipynb')) {
        FileIcon = <CodeOutlined style={{ color: '#f59e0b' }} />;
    }

    return {
      ...item,
      key: item.key,
      fileName: nodeTitle,
      icon: FileIcon,
      title: <TreeTitle treeData={item} id={String(item.key)} {...dirProcessFunctions} />,
    };
  });
};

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
            <Button size="small" icon={<FullscreenOutlined />} onClick={onOpenFullscreen}>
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
const FILE_PAGE_TREE_CACHE_KEY = 'biolab_file_page_tree_cache_v1';

const readCachedFilePageTree = (): { treeData: FileTreeNode[]; workDir: string } => {
  if (typeof window === 'undefined') return { treeData: [], workDir: '' };
  try {
    const parsed = JSON.parse(window.localStorage.getItem(FILE_PAGE_TREE_CACHE_KEY) || '{}');
    return {
      treeData: Array.isArray(parsed?.treeData) ? parsed.treeData : [],
      workDir: typeof parsed?.workDir === 'string' ? parsed.workDir : '',
    };
  } catch {
    return { treeData: [], workDir: '' };
  }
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
  url: string;
  fileName: string;
  onSave: (blob: Blob) => Promise<void>;
};

const DocxPreview: React.FC<DocxPreviewProps> = ({ url, fileName, onSave }) => {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const styleRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [editMode, setEditMode] = useState(false);

  useEffect(() => {
    let cancelled = false;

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
        const response = await fetch(url);
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const buffer = await response.arrayBuffer();
        if (cancelled) return;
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
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : String(err || "Unknown error");
          setError(`Failed to render DOCX preview: ${msg}`);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    renderDocx();

    return () => {
      cancelled = true;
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
          {editMode ? (
            <>
              <Button size="small" icon={<CloseOutlined />} onClick={() => setEditMode(false)} disabled={saving}>
                Cancel
              </Button>
              <Button size="small" type="primary" icon={<SaveOutlined />} loading={saving} onClick={handleSaveDocx}>
                Save DOCX
              </Button>
            </>
          ) : (
            <Button size="small" icon={<EditOutlined />} onClick={() => setEditMode(true)} disabled={loading || Boolean(error)}>
              Edit
            </Button>
          )}
          <Button size="small" icon={<DownloadOutlined />} href={`${url}?n=download`} download target="_blank">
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
  url: string;
  fileName: string;
  onSave: (blob: Blob) => Promise<void>;
};

const PdfPreview: React.FC<PdfPreviewProps> = ({ url, fileName, onSave }) => {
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
      const response = await fetch(url);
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
            <Button size="small" icon={<ZoomOutOutlined />} onClick={() => setZoom((value) => Math.max(75, value - 25))} />
          </Tooltip>
          <Button size="small" icon={<ColumnWidthOutlined />} onClick={() => setZoom(125)}>
            {zoom}%
          </Button>
          <Tooltip title="Zoom in">
            <Button size="small" icon={<ZoomInOutlined />} onClick={() => setZoom((value) => Math.min(200, value + 25))} />
          </Tooltip>
          {editMode ? (
            <>
              <Button size="small" onClick={addPatch}>Add Text</Button>
              <Button size="small" icon={<CloseOutlined />} onClick={() => { setEditMode(false); setPatches([]); }} disabled={saving}>Cancel</Button>
              <Button size="small" type="primary" icon={<SaveOutlined />} loading={saving} onClick={handleSavePdf}>Save PDF</Button>
            </>
          ) : (
            <Button size="small" icon={<EditOutlined />} onClick={() => setEditMode(true)}>Edit</Button>
          )}
          <Button size="small" icon={<DownloadOutlined />} href={`${url}?n=download`} download target="_blank">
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
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Text to add to the PDF"
              autoSize={{ minRows: 4, maxRows: 7 }}
            />
            <div className="pdf-edit-grid">
              <label>Page<InputNumber size="small" min={1} value={page} onChange={(value) => setPage(Number(value || 1))} /></label>
              <label>X<InputNumber size="small" min={0} value={x} onChange={(value) => setX(Number(value || 0))} /></label>
              <label>Y<InputNumber size="small" min={0} value={y} onChange={(value) => setY(Number(value || 0))} /></label>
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
  const cachedFileTree = readCachedFilePageTree();
  
  const [treeDataState, setTreeDataState] = useState<FileTreeNode[]>(cachedFileTree.treeData)
  const [showHiddenTreeNodes, setShowHiddenTreeNodes] = useState(false);
  // [闁哄倹婢橀·鍍?閻忕偞娲栫槐鎴︽儍閸曨喖螡闁?keys
  const [expandedKeys, setExpandedKeys] = useState<React.Key[]>([]);
  const hasLoadedFileTreeRef = useRef(cachedFileTree.treeData.length > 0);

  const [workDir, setWorkDir] = useState(cachedFileTree.workDir)
  const [treeDataStateLoading, setTreeDataStateLoading] = useState(cachedFileTree.treeData.length === 0)
  
  const dispatch = useAppDispatch()
  const isPrevDelete = useAppSelector(state => state.common.isPrevDelete)
  const [previewDataLoading, setPreviewDataLoading] = useState(false)

  // [濠㈣埖宀搁埀顒€銆?闁绘鍩栭埀顑胯兌椤撴悂鎮?
  const [checkedKeys, setCheckedKeys] = useState<React.Key[]>([]);
  const [selectedFolderKeys, setSelectedFolderKeys] = useState<React.Key[]>([]); // 闂侇偄顦懙鎴炪亜閸︻厽鐣遍柣鏍煐閺嬪啯绂掔捄鎭掍粴

  // [濠㈣埖宀搁埀顒€銆?濠㈣泛瀚幃濠冨緞瀹ュ鍋撴径瀣垫敱闁告瑦锚鐎?
  const onCheck: DirectoryTreeProps['onCheck'] = (checkedKeys, info) => {
    // 1. 鐎殿喖鎼崺妤冪尵鐠囪尙鈧攱娼浣稿簥闁挎稑鐗嗛々褔寮稿鍕紦鐎殿喒鍋撻柛?checkStrictly闁挎稑鐣県eckedKeys 閻忓繗椴稿Σ?Key 闁轰焦澹嗙划宥夋晬?
    const checked = checkedKeys as React.Key[];
    // 2. 闁靛棙鍔栭悧瀹犵疀閸愌勫弿濠㈣泛绉查埀顒佸灥瑜把勭┍濠靛棛鎽犻悗鐟拌嫰閸欏繘鏌呮径澶庡幀闁汇劌瀚俊顓㈡倷?(checked)闁挎稑濂旂粭澶屾啺娴ｅ憡鍊ゆ?halfCheckedKeys闁?
    // 濞戞柨顑呮晶鐘绘儍閸曨垱锛栧Λ鐗埫﹢顏呯鎼淬垹惟闁告锕埀顒€顦卞▓鎴︽偉閹澘螡闁绘劘顫夐弬浣规交濞戞鍟?checkedKeys闁挎稑鑻閬嶆嚊?Antd 閻犲浂鍨伴崹鑺ョ▔閾忕懓鐓戦柤鍝勫€婚崑锝囨偖椤愩垹寮块梺顐㈩檧缁辨繃绂掓惔銈傚亾瀹€鈧鍥嚂閺冨牃鍋撴径澶庡幀濞存粌妫欐晶宥夊嫉婢跺﹦鎽嶉柤鍝勫€婚崑锝夊Υ?
    setCheckedKeys(checked);
    // 3. 閺夆晜鐟╅崳鐑芥儍閸曨垪鍋撻弰蹇曞竼闁哄嫷鍨拹鐔哥閸℃凹鍚€缂?婵炴垵顦鐑藉礆閹殿喗鐣遍柡鍌氭矗濞嗐垺寰?闁挎稑鐬奸弫銈嗙鎼粹剝鍊电紓渚囧幖瑜版煡鎳楅悾灞剧暠闂侇偅妲掔欢?
    // 濠碘€冲€归悘澶嬫媴閻樿尙鐟栭柡鍫熺⊕婢规帡鏌岃箛鎾崇仼闂傚嫨鍊栧鍌炴晬鐏炶棄鐦堕柛姘煎亜瀹曟劙鏌呮径灞剧暠闁绘牞鍩栭弸鍐╃鐠烘亽浠氶柨娑樼墦閳ь剚鑹鹃悥鑸电▔瀹ュ浠橀悷鏇氱筏缁辨岸鏁嶇仦钘夎濞寸姰鍎扮换姘舵偩濞嗘帞绠归梺顔哄妼閸ㄥ海鎷嬮敍鍕毈闁?
    // 濞达絽妫涚划椋庘偓鐢糕偓娑氱憹閻熸洑鐒︽俊鍝モ偓?set 闁?checkedKeys 闂佹彃琚埀?
    const halfCheckedKeys = info.halfCheckedKeys || [];
    const allInvolvedKeys = [...checked, ...halfCheckedKeys];
    // 闁哄洤鐡ㄩ弻濠囨焻婢跺鍘柣銊ュ閺嬪啯绂掔捄鎭掍粴闁绘鍩栭埀顑跨筏缁辨瑩鎮介妸銈囪壘閺夊牆鎳庢慨顏堟焻閺勫繒甯嗛柨娑樺缁楀銇愰崡鐐存儥 UI 闁告洟绠栭埀顒€顧€缁?
    const folderKeys = allInvolvedKeys.filter((key: React.Key) => {
      const node = findNodeByKey(treeDataState, key);
      return node && !node.isLeaf;
    });
    setSelectedFolderKeys(folderKeys);
  };

  // [濠㈣埖宀搁埀顒€銆?闁哄被鍎叉竟姗€鎳為崒婊冧化
  const findNodeByKey = (nodes: TreeDataNode[], key: React.Key): TreeDataNode | null => {
    for (const node of nodes) {
      if (node.key === key) return node;
      if (node.children) {
        const found = findNodeByKey(node.children, key);
        if (found) return found;
      }
    }
    return null;
  };

  // [濠㈣埖宀搁埀顒€銆?闁兼儳鍢茶ぐ鍥焻婢跺鍘銈呮贡濞堟垿宕ュ鍥嗙偤宕畝鍐唴鐎?
  const getCheckedItemsInfo = () => {
    const items: { name: string; path: string; isLeaf: boolean }[] = [];
    checkedKeys.forEach((key) => {
      const node = findNodeByKey(treeDataState, key);
      if (node) {
        items.push({
          name: node.title as string,
          path: node.key as string,
          isLeaf: node.isLeaf || false
        });
      }
    });
    return items;
  };

  // [濠㈣埖宀搁埀顒€銆?闁归潧缍婇崳娲礆閻樼粯鐝?
  const handleBatchDelete = async () => {
    const items = getCheckedItemsInfo();
    if (items.length === 0) {
      message.warning('Please select files or folders first.');
      return;
    }

    try {
      for (const item of items) {
        await apis.deleteFileFolder(createDeleteFileFolderDTO(item.path, item.name));
      }
      message.success(`Deleted ${items.length} item(s).`);
      setCheckedKeys([]);
      setSelectedFolderKeys([]);
      await getFileDirs();
    } catch (error) {
      message.error('Delete failed.');
    }
  };

  // [濠㈣埖宀搁埀顒€銆?闁稿繈鍔戦埀?闁告瑦鐗楃粔鐑藉礂閵娾斁鍋?
  const handleSelectAll = () => {
    if (checkedKeys.length === 0) {
      // 闁稿繈鍔戦埀顒€顧€缁变即鎳㈠畡鏉跨悼闁圭鍋撻柡?key闁挎稑鐗嗙€垫﹢骞忛浣圭€ù鐘烘硾閵囨瑩宕仦鐐€ù鐘侯啇缁?
      const allKeys = getAllKeys(treeDataState);
      // 闁告娲滅€氼厽寰勯崟顓熷€為柨娑欎亢楠炲繘宕ｉ弽銊ヮ暡闁哄牆顦ぐ鍓р偓娑欏姌婵☆參鎮欓惂鍝ョ闁哄倸娲ｅ▎銏ゆ晬婢跺本鐣?key
      const getAllLeafKeys = (data: TreeDataNode[]): React.Key[] => {
        let keys: React.Key[] = [];
        data.forEach(item => {
          if (item.isLeaf) {
            keys.push(item.key);
          } else if (item.children) {
            keys = keys.concat(getAllLeafKeys(item.children));
          }
        });
        return keys;
      };
      const allLeafKeys = getAllLeafKeys(treeDataState);
      setCheckedKeys([...allKeys, ...allLeafKeys]);
    } else {
      setCheckedKeys([]);
    }
  };

  const [previewData, setPreviewData] = useState<FilePreviewVO>({
    type: '',
    metaText: '',
    csvResult: { dataSource: [], columns: [] },
    imgResult: '',
    txtResult: '',
    downloadUrl: '',
    figNotesMarkdown: '',
  })

  const [isEditingNotes, setIsEditingNotes] = useState(false);
  const [editingNotes, setEditingNotes] = useState('');
  const [isEditingFigNotes, setIsEditingFigNotes] = useState(false);
  const [editingFigNotes, setEditingFigNotes] = useState('');
  const [saveLoading, setSaveLoading] = useState(false);
  const [figNotesSaveLoading, setFigNotesSaveLoading] = useState(false);
  const [currentFilePath, setCurrentFilePath] = useState('');
  const currentFileBaseName = useMemo(() => getPathBaseName(currentFilePath), [currentFilePath]);

  // [闁哄倹婢橀·鍍?闂侇偅甯掔紞濠囨嚔瀹勬澘绲块柟纰樺亾闁哄牆顦伴弸鍐╃鐠烘亽浠氶柣?Key闁挎稑鐬奸弫銈嗙鎼淬劎甯涢悹浣靛€曢惈宥咁嚕閳?
  const getAllKeys = (data: TreeDataNode[]): React.Key[] => {
    let keys: React.Key[] = [];
    data.forEach(item => {
      // 濠碘€冲€归悘澶愬嫉?children闁挎稑鐭侀鈺呭及鎼淬垺笑闁哄倸娲ｅ▎銏″緞閻у摜绀勯柟瀛樼墳閳ь剙鎳忛崹婊勭椤掑喚鍚囧☉鎾跺劋濡叉悂寮崶锔筋偨濠㈣泛婀卞▓鎴︽嚍閸屾粌浠柨?
      if (item.children) {
        keys.push(item.key);
        keys = keys.concat(getAllKeys(item.children));
      }
    });
    return keys;
  };

  async function getFileDirs(options?: GetFileDirsOptions) {
    setTreeDataStateLoading(true)
    const [res, resDir] = await Promise.all([
      apis.getFileDirs(),
      apis.getWorkDir(),
    ])
    const rawData = res?.data?.files || [];
    const shouldShowHidden = options?.showHidden ?? showHiddenTreeNodes;
    const treeData = normalizeTreeData(
      rawData.map((file: unknown) => JSON.parse(JSON.stringify(renameKeys(file, KEY_MAP)))) as FileTreeNode[],
      shouldShowHidden
    ) as FileTreeNode[];
    
    setTreeDataState(treeData || [])
    
    const allKeys = getAllKeys(treeData || []);
    const validExpandedKeySet = new Set(allKeys);
    hasLoadedFileTreeRef.current = true;
    setExpandedKeys((prevExpandedKeys) => {
      // Large workspaces must not mount every nested file action on opening.
      // Expand only the folders the user opens, retaining them after refresh.
      return prevExpandedKeys.filter((key) => validExpandedKeySet.has(key));
    });

    const nextWorkDir = resDir?.data?.workDir || '';
    setWorkDir(nextWorkDir)
    try {
      localStorage.setItem(FILE_PAGE_TREE_CACHE_KEY, JSON.stringify({ treeData: treeData || [], workDir: nextWorkDir, cachedAt: Date.now() }));
    } catch {
      // Best-effort UI cache only.
    }
    setTreeDataStateLoading(false)
  }

  // [闁哄倹婢橀·鍍?濠㈣泛瀚幃濠囨嚍閸屾粌浠悘鐐存礀缁?闁硅埖锚瑜?
  const onExpand = (newExpandedKeys: React.Key[]) => {
    setExpandedKeys(newExpandedKeys);
  };

  // [闁哄倹婢橀·鍍?濞戞挴鍋撻梺娆惧枟婵矂宕ｉ悩鍐差暡闁?
  const handleCollapseAll = () => {
    setExpandedKeys([]);
  };

  const handleShowHiddenChange = (checked: boolean) => {
    setShowHiddenTreeNodes(checked);
    getFileDirs({ showHidden: checked });
  };

  async function getFilePreview(name: string, path: string, isFile: boolean = true) {
    setCurrentFilePath(path);
    setIsEditingNotes(false);
    setIsEditingFigNotes(false);

    if (isPrevDelete) {
      setPreviewData({
        type: '',
        metaText: '',
        csvResult: { dataSource: [], columns: [] },
        imgResult: '',
        txtResult: '',
        downloadUrl: '',
        figNotesMarkdown: '',
      })
      dispatch(setIsPrevDelete(false))
      return
    }

    setPreviewDataLoading(true)

    try {
      const res = await apis.getFilePreview(name, path) 
      const data = res?.data;
      setPreviewData(data)
      setEditingNotes(data?.dataNotes || data?.metaText || ''); 
      setEditingFigNotes(data?.figNotesMarkdown || '');

    } catch (e) {
      message.error('Failed to load preview.');
    } finally {
      setPreviewDataLoading(false)
    }
  }

  const handleSaveNotes = async () => {
    if (!currentFilePath) return;
    setSaveLoading(true);
    try {
        await apis.saveNotes(currentFilePath, editingNotes);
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
    setFigNotesSaveLoading(true);
    try {
        const res = await apis.saveFigNotes(currentFilePath, editingFigNotes);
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
    const normalizedFilePath = normalizeUiPath(currentFilePath);
    const fileName = getPathBaseName(normalizedFilePath);
    const lastSlashIndex = normalizedFilePath.lastIndexOf('/');
    const dirPath = lastSlashIndex !== -1 ? normalizedFilePath.substring(0, lastSlashIndex) : normalizeUiPath(workDir || './files');
    const fileObj = new File([blob], fileName, { type: mimeType });

    message.loading({ content: `Saving ${fileName}...`, key: 'saveDocumentFile', duration: 0 });
    await apis.uploadFile({ file: fileObj, path: dirPath });
    message.success({ content: `${fileName} saved.`, key: 'saveDocumentFile' });
    await getFilePreview(fileName, currentFilePath, true);
    await getFileDirs({ preserveExpansion: true });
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
      await getFileDirs({ preserveExpansion: true });
    } catch (err) {
      message.error({ content: 'Upload Failed.', key: 'uploading' });
      if (onError) onError(err as Error);
    }
  };

  const handleDropUpload = async (files: File[], targetPath: string) => {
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
            await getFileDirs({ preserveExpansion: true });
          } catch (error) {
            message.error({ content: 'Drag upload failed.', key });
          } finally {
            resolve();
          }
        },
      });
    });
  };

  useEffect(() => { getFileDirs() }, [])

  const onSelect: DirectoryTreeProps['onSelect'] = (_keys, info) => {
    const node = info.node as FileTreeNode;
    const fileName = node.fileName || String(node.title || '');
    const filePath = String(node.key || '');
    const isLeaf = Boolean(node.isLeaf);
    if (filePath) { getFilePreview(fileName, filePath, isLeaf); }
  };

  const handleCreateRootFolder = async () => {
    const folderName = rootFolderName.trim();
    if (!folderName) { message.warning('Folder name cannot be empty.'); return }
    setRootFolderName('');
    setIsRootModalOpen(false);
    try {
      await apis.createNewFolder(createCreateNewFolderDTO(folderName, normalizeUiPath(workDir || "./files")))
      await getFileDirs({ preserveExpansion: true })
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
          <span className="data-notes-title-text">Data Notes</span>
          {currentFilePath && (
            !isEditingNotes ? (
              <Button type="text" icon={<EditOutlined />} size="small" onClick={() => { setEditingNotes(previewData.dataNotes || previewData.metaText || ''); setIsEditingNotes(true); }}>Edit</Button>
            ) : (
              <Space>
                <Button type="text" icon={<CloseOutlined />} size="small" onClick={() => setIsEditingNotes(false)}>Cancel</Button>
                <Button type="primary" icon={<SaveOutlined />} size="small" loading={saveLoading} onClick={handleSaveNotes}>Save</Button>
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
            <span className="data-notes-title-text">Fig Notes</span>
            {currentFilePath && previewData.type === 'image' && (
              !isEditingFigNotes ? (
                <Button type="text" icon={<EditOutlined />} size="small" onClick={() => { setEditingFigNotes(notesText); setIsEditingFigNotes(true); }}>Edit</Button>
              ) : (
                <Space>
                  <Button type="text" icon={<CloseOutlined />} size="small" onClick={() => setIsEditingFigNotes(false)}>Cancel</Button>
                  <Button type="primary" icon={<SaveOutlined />} size="small" loading={figNotesSaveLoading} onClick={handleSaveFigNotes}>Save</Button>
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
        title={<div>File Content {resolvedDownloadUrl && <a href={resolvedDownloadUrl + '?n=download'} download target="_blank" rel="noreferrer">&nbsp;&nbsp;Download</a>}</div>}
        styles={{ header: { paddingLeft: '12px', paddingRight: '12px' }, body: { padding: isDocumentPreview ? 0 : '12px', flex: 1, overflow: 'hidden' } }}
        style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}
      >
        <div className={'result-preview-container'} style={{ height: '100%', overflow: isDocumentPreview ? 'hidden' : 'auto' }}>
          { previewData.type === '' && <Empty description={<Typography.Text style={{ color: 'gray' }}>Select a file to view</Typography.Text>} image={Empty.PRESENTED_IMAGE_SIMPLE} /> }
          { ['csv', 'xlsx'].includes(previewData.type) && <Table dataSource={tableResult.dataSource} columns={tableResult.columns} scroll={{ x: 'max-content', y: 400 }} size={"small"} pagination={false} /> }
          { previewData.type === 'txt' && <pre style={{ whiteSpace: 'pre-wrap', fontFamily: 'monospace', fontSize: '12px' }}>{previewData.txtResult}</pre> }
          { previewData.type === 'notebook' && <NotebookPreview notebook={previewData.notebookResult} /> }
          { previewData.type === 'pdf' && resolvedDownloadUrl && (
            <PdfPreview
              url={resolvedDownloadUrl}
              fileName={currentFileBaseName}
              onSave={(blob) => handleSaveCurrentFileBlob(blob, 'application/pdf')}
            />
          ) }
          { previewData.type === 'docx' && resolvedDownloadUrl && (
            <DocxPreview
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
                    <Button type="link" href={resolvedImgUrl} download target="_blank">Download Image</Button>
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
        title={treeDataStateLoading ? 'File Manager (Loading...)' : `File Manager (Path: ${workDir})`}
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
              title={<span className="file-dir-title">Directory</span>}
              type={"inner"}
              style={{ height: '100%', display: 'flex', flexDirection: 'column' }}
              styles={{ header: { paddingLeft: '12px', paddingRight: '12px' }, body: { padding: 0, flex: 1, overflow: "hidden", display: 'flex', flexDirection: 'column', minHeight: 0 } }}
            >
              <div className="file-dir-toolbar">
                <Space size={6} wrap>
                  <Button className={'root-btn'} type="primary" size="small" onClick={() => setIsRootModalOpen(true)}>New Folder</Button>
                  <Upload customRequest={handleCustomUpload} showUploadList={false}>
                    <Button icon={<UploadOutlined />} size="small">Upload</Button>
                  </Upload>
                </Space>
                <Space size={6} wrap className="file-dir-secondary-actions">
                  <Tooltip title={checkedKeys.length === 0 ? "Select all files" : "Clear selection"}>
                    <Button
                      className={'root-btn'}
                      size="small"
                      icon={checkedKeys.length === 0 ? <BorderOutlined /> : <CheckSquareOutlined />}
                      onClick={handleSelectAll}
                    >
                      {checkedKeys.length === 0 ? 'Select All' : 'Clear'}
                    </Button>
                  </Tooltip>
                  <Tooltip title={showHiddenTreeNodes ? "Hide dotfiles and cache folders" : "Show hidden dotfiles and cache folders"}>
                    <Switch
                      size="small"
                      checked={showHiddenTreeNodes}
                      checkedChildren="Hidden"
                      unCheckedChildren="Hidden"
                      onChange={handleShowHiddenChange}
                    />
                  </Tooltip>
                  <Tooltip title="Collapse All Folders">
                    <Button className={'root-btn'} size="small" icon={<MinusSquareOutlined />} onClick={handleCollapseAll}>Collapse</Button>
                  </Tooltip>
                  <Button className={'root-btn'} size="small" icon={<ReloadOutlined />} onClick={() => getFileDirs()}>Refresh</Button>
                </Space>
                {checkedKeys.length > 0 && (
                  <Popconfirm
                    title={`Delete ${checkedKeys.length} selected item(s)?`}
                    onConfirm={handleBatchDelete}
                    okText="Delete"
                    cancelText="Cancel"
                  >
                    <Button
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
              <div className="file-dir-tree-wrap">
                {treeDataStateLoading && <Spin wrapperClassName={'file-dir'} />}
                {!treeDataStateLoading && <DirectoryTree
                  multiple
                  checkable
                  showIcon
                  blockNode
                  className="file-dir-tree"
                  // [闁哄秶顭堢缓缍?濞达綀娉曢弫銈夊矗濡や礁浠橀悘鐐靛仦閳?expandedKeys闁挎稑鐬间簺闂?defaultExpandAll
                  expandedKeys={expandedKeys}
                  onExpand={onExpand}
                  onCheck={onCheck}
                  checkedKeys={checkedKeys}
                  onSelect={onSelect}
                  treeData={generateTreeData(treeDataState, {
                    refreshFileList: getFileDirs,
                    handleDropUpload: handleDropUpload,
                              })}
                  expandAction={'doubleClick'}
                />}
              </div>
            </Card>
          </ResizableBox>
          
          <Card
            className={'file-preview'}
            title={'Preview'}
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
        <Input value={rootFolderName} onChange={(e) => setRootFolderName(e.target.value)} />
      </Modal>
    </>
  )
}

export default memo(FileManager)
