import React, { memo, useCallback, useEffect, useState, useMemo, useRef } from "react";
import {
  Button,
  Card,
  message,
  Result,
  Spin,
  Table,
  Tabs,
  Empty,
  Space,
  Tag,
  Tooltip,
  Modal,
  Switch,
  Tree,
  TreeDataNode,
} from "antd";
import "./index.scss";
import {
  ClearOutlined,
  ReloadOutlined,
  DownloadOutlined,
  EyeOutlined,
  FilePdfOutlined,
  CodeOutlined,
  MessageOutlined,
  FolderOpenOutlined,
  LeftOutlined,
  PlusOutlined,
  RightOutlined,
} from "@ant-design/icons";
import { Input } from "antd";
import apis from "../../apis";
import { ChatMessageItem, CsvResultVO, ImageArtifact, PictureItem } from "../../apis/type";
import { createChatMessageItem } from "../../apis/creator";
import MessageList from "./MessageList";
import ImageResult from "../../components/ImageResult";
import { ResizableBox, ResizeCallbackData } from "react-resizable";
import "react-resizable/css/styles.css";

const { TextArea, Search } = Input;
const { DirectoryTree } = Tree;

const normalizeUiPath = (value: string): string =>
  String(value || "").replace(/\\/g, "/");

const getPathBaseName = (value: string): string => {
  const normalized = normalizeUiPath(value);
  return normalized.split("/").filter(Boolean).pop() || normalized || "unknown";
};

const normalizeFolderTreeData = (items: any[]): TreeDataNode[] => {
  return (items || [])
    .filter((item) => !item?.isFile)
    .map((item) => {
      const path = normalizeUiPath(String(item?.path || ""));
      return {
        key: path,
        title: getPathBaseName(String(item?.name || path)),
        isLeaf: false,
        icon: <FolderOpenOutlined style={{ color: "orange" }} />,
        children: normalizeFolderTreeData(item?.dirList || []),
      };
    })
    .sort((a, b) =>
      String(a.title || "").localeCompare(String(b.title || ""), undefined, {
        sensitivity: "base",
      }),
    );
};

type TargetKey = React.MouseEvent | React.KeyboardEvent | string;

interface TabsItem {
  key: string;
  label: string;
  workingDir?: string;
}

type RectRegion = {
  x: number;
  y: number;
  width: number;
  height: number;
};

const ACTIVE_CHAT_CACHE_KEY = "BioGPT___activeChatKey";

const getViewportWidth = () =>
  typeof window !== "undefined" ? window.innerWidth : 1440;
const getViewportHeight = () =>
  typeof window !== "undefined" ? window.innerHeight : 900;
const clamp = (value: number, min: number, max: number) =>
  Math.min(max, Math.max(min, value));

const Chat: React.FC = () => {
  // === Layout State ===
  const [leftWidth, setLeftWidth] = useState(() =>
    clamp(getViewportWidth() * 0.46, 480, getViewportWidth() * 0.68),
  );
  const [topRightHeight, setTopRightHeight] = useState(() =>
    clamp(getViewportHeight() * 0.68, 360, getViewportHeight() - 120),
  );
  const [activeKey, setActiveKey] = useState("");
  const [chatTabList, setChatTabList] = useState<TabsItem[]>([]);
  const [messageList, setMessageList] = useState<ChatMessageItem[]>([]);
  const [userInput, setUserInput] = useState("");
  const [pictureList, setPictureList] = useState<PictureItem[]>([]);
  const [csvResult, setCsvResult] = useState<CsvResultVO>({
    dataSource: [],
    columns: [],
  });
  const [activeImageIndex, setActiveImageIndex] = useState(0);
  const [dataKeyword, setDataKeyword] = useState("");
  const [chatWorkDirMap, setChatWorkDirMap] = useState<Record<string, string>>({});
  const [isWorkDirModalOpen, setIsWorkDirModalOpen] = useState(false);
  const [folderTreeData, setFolderTreeData] = useState<TreeDataNode[]>([]);
  const [folderTreeLoading, setFolderTreeLoading] = useState(false);
  const [selectedWorkDir, setSelectedWorkDir] = useState("");
  const [isImageArtifactModalOpen, setIsImageArtifactModalOpen] = useState(false);
  const [imageArtifactPrompt, setImageArtifactPrompt] = useState("");
  const [selectedImageRegion, setSelectedImageRegion] = useState<RectRegion | null>(null);
  const [isSelectingImageRegion, setIsSelectingImageRegion] = useState(false);
  const [imageEditLoading, setImageEditLoading] = useState(false);
  const [imageEditOverwrite, setImageEditOverwrite] = useState(false);
  const [imageInferLoading, setImageInferLoading] = useState(false);
  const regionStartRef = useRef<{ x: number; y: number } | null>(null);
  const imageAnnotationFrameRef = useRef<HTMLDivElement>(null);
  const pictureListRequestSeqRef = useRef(0);

  const [loading, setLoading] = useState(false);
  const [csvLoading, setCsvLoading] = useState(false);
  const [pictureListLoading, setPictureListLoading] = useState(false);
  const [chatTabListLoading, setChatTabListLoading] = useState(false);
  const [chatMsgListLoading, setChatMsgListLoading] = useState(false);

  // === Init & Data Fetching ===
  async function init(editType?: string) {
    setChatTabListLoading(true);
    try {
      const res = await apis.getChatTabList();
      const _chatTabList = res?.data?.chatList || [];
      const tabs = _chatTabList.map((x) => ({
        key: `${x.id}`,
        label: x.name,
        workingDir: x.workingDir || "",
      }));
      setChatTabList(tabs);
      setChatWorkDirMap(
        tabs.reduce<Record<string, string>>((acc, tab) => {
          acc[tab.key] = tab.workingDir || "";
          return acc;
        }, {}),
      );
      if (tabs.length && editType !== "add") {
        const cachedActiveKey =
          typeof window !== "undefined"
            ? sessionStorage.getItem(ACTIVE_CHAT_CACHE_KEY) || ""
            : "";
        const nextActiveKey = tabs.some((tab) => tab.key === cachedActiveKey)
          ? cachedActiveKey
          : tabs[0].key;
        setActiveKey(nextActiveKey);
      } else if (!tabs.length) {
        setActiveKey("");
      }
    } catch (e) {
      console.error(e);
      message.warning(
        "Task Studio conversations failed to load. You can retry or create a new chat.",
      );
    } finally {
      setChatTabListLoading(false);
    }
  }

  async function getChatMsgList(activeKeyInParams: string) {
    if (!activeKeyInParams) return;
    setChatMsgListLoading(true);
    try {
      const res = await apis.getChatMessageList(Number(activeKeyInParams));
      setMessageList(res?.data?.messages || []);
    } catch (e) {
      console.error(e);
    } finally {
      setChatMsgListLoading(false);
    }
  }
  const [imgTimestamp, setImgTimestamp] = useState(Date.now()); // [鏂板]

  async function getPictureList(workDirOverride?: string, options?: { preferChatArtifacts?: boolean }) {
    const requestSeq = pictureListRequestSeqRef.current + 1;
    pictureListRequestSeqRef.current = requestSeq;
    const isCurrentRequest = () => pictureListRequestSeqRef.current === requestSeq;
    setPictureListLoading(true);
    try {
      const preferChatArtifacts = options?.preferChatArtifacts !== false;
      if (preferChatArtifacts && activeKey) {
        const chatRes = await apis.getChatImageArtifacts(activeKey);
        if (!isCurrentRequest()) return;
        const chatPictures = (chatRes?.data?.pictureList || [])
          .map((item: any) => ({
            ...item,
            path: normalizeImageUrl(item?.path || item?.url || item?.artifact?.publicUrl || ""),
          }))
          .filter((item: any) => Boolean(item.path));
        if (chatPictures.length > 0) {
          setPictureList(chatPictures);
          setActiveImageIndex(0);
          setImgTimestamp(Date.now());
          return;
        }
      }
      const safeOverride = typeof workDirOverride === "string" ? workDirOverride : undefined;
      const workDir = safeOverride ?? chatWorkDirMap[activeKey] ?? "";
      const res = await apis.getPictureList(workDir);
      if (!isCurrentRequest()) return;
      const nextList = (res?.data?.pictureList || []).map((item: any) => ({
        ...item,
        path: normalizeImageUrl(item?.path || item?.url || ""),
      }));
      setPictureList(nextList);
      if (nextList.length > 0) {
        // Default behavior: always focus latest file from current workspace.
        setActiveImageIndex(0);
      } else {
        setActiveImageIndex(0);
      }
      setImgTimestamp(Date.now()); // [鏂板] 鍙湁褰撲富鍔ㄥ埛鏂板垪琛ㄦ椂锛屾墠鏇存柊鏃堕棿鎴?
    } finally {
      if (isCurrentRequest()) {
        setPictureListLoading(false);
      }
    }
  }

  async function getCsvResult(workDirOverride?: string) {
    setCsvLoading(true);
    try {
      const workDir = workDirOverride ?? chatWorkDirMap[activeKey] ?? "";
      const res = await apis.getCsvResult(workDir);
      setCsvResult({
        dataSource: res?.data?.dataSource || [],
        columns: res?.data?.columns || [],
      });
    } finally {
      setCsvLoading(false);
    }
  }
  const normalizeBackendBase = useCallback((rawBase: string): string => {
    const base = String(rawBase || "")
      .trim()
      .replace(/\/+$/, "");
    if (!base)
      return typeof window !== "undefined" ? window.location.origin : "";
    if (/^https?:\/\//i.test(base)) return base;
    return `http://${base}`;
  }, []);

  const appendCacheBust = useCallback((url: string, ts: number): string => {
    if (!url) return "";
    const connector = url.includes("?") ? "&" : "?";
    return `${url}${connector}t=${ts}`;
  }, []);

  const normalizeImageUrl = useCallback(
    (rawUrl: any): string => {
      const source =
        typeof rawUrl === "string"
          ? rawUrl
          : rawUrl?.path || rawUrl?.url || rawUrl?.src || "";
      const url = String(source || "")
        .trim()
        .replace(/^['"]|['"]$/g, "");
      if (!url) return "";

      const normalized = url.replace(/\\/g, "/");
      const backendBase = normalizeBackendBase(
        (process.env.REACT_APP_FILE_BASE_URL as string) ||
          (process.env.REACT_APP_API_PROXY_TARGET as string) ||
          "",
      );

      if (/^https?:\/\//i.test(normalized)) {
        return normalized;
      }

      if (normalized.startsWith("/file/files/")) {
        return `${backendBase}${normalized}`;
      }
      if (normalized.startsWith("file/files/")) {
        return `${backendBase}/${normalized}`;
      }

      const filesMarker = "/files/";
      const filesIdx = normalized.toLowerCase().indexOf(filesMarker);
      if (filesIdx >= 0) {
        const rel = normalized
          .slice(filesIdx + filesMarker.length)
          .split("/")
          .filter(Boolean)
          .map((part) => encodeURIComponent(part))
          .join("/");
        return `${backendBase}/file/files/${rel}`;
      }

      if (normalized.startsWith("./files/")) {
        const rel = normalized
          .slice("./files/".length)
          .split("/")
          .filter(Boolean)
          .map((part) => encodeURIComponent(part))
          .join("/");
        return `${backendBase}/file/files/${rel}`;
      }

      return normalized;
    },
    [normalizeBackendBase],
  );
  useEffect(() => {
    // 鍒涘缓涓€涓?resize 浜嬩欢
    const event = new Event("resize");
    // 娲惧彂浜嬩欢锛岄€氱煡鎵€鏈夌洃鍚獥鍙ｅ彉鍖栫殑缁勪欢锛堝寘鎷?Carousel锛夎繘琛屾洿鏂?
    window.dispatchEvent(event);
  }, [leftWidth, topRightHeight]);

  useEffect(() => {
    const handleResize = () => {
      const width = getViewportWidth();
      const height = getViewportHeight();
      setLeftWidth((prev) => clamp(prev, 360, width * 0.78));
      setTopRightHeight((prev) => clamp(prev, 320, height - 120));
    };
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  // Initial Load
  useEffect(() => {
    let cancelled = false;
    const loadInitialChat = async () => {
      await init();
      if (cancelled) return undefined;
      return undefined;
    };

    let cleanupDeferred: void | (() => void);
    loadInitialChat().then((cleanup) => {
      cleanupDeferred = cleanup;
    });

    return () => {
      cancelled = true;
      if (cleanupDeferred) cleanupDeferred();
    };
  }, []);

  // On Tab Change
  useEffect(() => {
    // [浼樺寲] 澧炲姞 activeKey 鍒ゆ柇锛岄槻姝㈢┖璇锋眰
    if (chatTabList.length && activeKey) {
      getChatMsgList(activeKey);
    }
    if (!activeKey) {
      setUserInput("");
      return;
    }
    const cache =
      sessionStorage.getItem(`BioGPT___userInputCache_${activeKey}`) || "";
    setUserInput(cache);
  }, [activeKey, chatTabList.length]);

  useEffect(() => {
    if (!activeKey) return;
    const workDir = chatWorkDirMap[activeKey] || "";
    getPictureList(workDir);
    getCsvResult(workDir);
  }, [activeKey, chatWorkDirMap]);

  // === Event Handlers ===
  const onChange = (newActiveKey: string) => {
    sessionStorage.setItem(ACTIVE_CHAT_CACHE_KEY, newActiveKey);
    setActiveKey(newActiveKey);
  };

  const add = async () => {
    const res = await apis.createNewChat();
    init("add");
    const nextKey = res?.data?.id.toString();
    if (nextKey) {
      sessionStorage.setItem(ACTIVE_CHAT_CACHE_KEY, nextKey);
      setActiveKey(nextKey);
    }
  };

  const remove = async (targetKey: TargetKey) => {
    const res = await apis.deleteChat(Number(targetKey));
    const defaultTab = chatTabList.filter((c) => c.key !== targetKey)?.[0]?.key;
    setActiveKey(defaultTab || "");
    init();
  };

  const activeWorkDir = chatWorkDirMap[activeKey] || "";

  const openWorkDirModal = async () => {
    if (!activeKey) return;
    setSelectedWorkDir(activeWorkDir);
    setIsWorkDirModalOpen(true);
    if (folderTreeData.length > 0) return;
    setFolderTreeLoading(true);
    try {
      const res = await apis.getFileDirs();
      setFolderTreeData(normalizeFolderTreeData(res?.data?.files || []));
    } catch (e) {
      console.error(e);
      message.warning("Workspace list failed to load.");
    } finally {
      setFolderTreeLoading(false);
    }
  };

  const saveWorkDirForActiveChat = async () => {
    if (!activeKey || !selectedWorkDir) {
      message.info("Please select a workspace first.");
      return;
    }
    await apis.setChatWorkDir({
      chatId: Number(activeKey),
      workingDir: selectedWorkDir,
    });
    setChatWorkDirMap((prev) => ({ ...prev, [activeKey]: selectedWorkDir }));
    setChatTabList((prev) =>
      prev.map((tab) =>
        tab.key === activeKey ? { ...tab, workingDir: selectedWorkDir } : tab,
      ),
    );
    setIsWorkDirModalOpen(false);
    await getPictureList(selectedWorkDir);
    await getCsvResult(selectedWorkDir);
    message.success("Workspace saved for this chat.");
  };

  const onEdit = (
    targetKey: React.MouseEvent | React.KeyboardEvent | string,
    action: "add" | "remove",
  ) => {
    if (action === "add") {
      add();
    } else {
      remove(targetKey);
    }
  };

  const onPressEnterToSubmit = (e: any) => {
    if (!e.shiftKey) {
      e?.preventDefault();
      handleChatWithModel();
    }
  };

  const handleChatWithModel = async () => {
    if (!userInput.length || loading || !activeKey) return;

    const userInputCache = userInput;
    setUserInput("");
    sessionStorage.removeItem(`BioGPT___userInputCache_${activeKey}`);

    const tempUserMsg = createChatMessageItem(
      Date.now(),
      "user",
      userInputCache,
    );
    const tempModelId = Date.now() + 1;
    // @ts-ignore
    const tempModelMsg: ChatMessageItem = {
      id: tempModelId,
      type: "model",
      content: "",
      code: "",
      codeRes: "=== Analysis Process Log ===\n",
      language: "python",
    };

    setMessageList((prev) => [...prev, tempUserMsg, tempModelMsg]);
    setLoading(true);

    try {
      const updateTempModelMessage = (
        updater: (message: ChatMessageItem) => ChatMessageItem,
      ) => {
        setMessageList((prev) => {
          const newList = [...prev];
          const index = newList.findIndex((m) => m.id === tempModelId);
          if (index !== -1) {
            newList[index] = updater(newList[index]);
          }
          return newList;
        });
      };

      const response = await fetch("/api/chat/model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chatId: Number(activeKey),
          userInput: userInputCache,
          workingDir: activeWorkDir,
        }),
      });

      if (!response.body) throw new Error("No response body");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let currentTrace: string[] = [];

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (!line.trim()) continue;
          try {
            const event = JSON.parse(line);

            // 澶勭悊 Process Log
            if (event.type === "log") {
              currentTrace.push(event.data);
              updateTempModelMessage((message) => {
                const traceStr = currentTrace.join("\n");
                return {
                  ...message,
                  codeRes: `=== Analysis Process Log ===\n${traceStr}\n\n=== Execution Result ===\n`,
                };
              });
            }
            // Streaming content
            else if (event.type === "content") {
              const delta = event?.data?.delta || "";
              if (!delta) continue;
              updateTempModelMessage((message) => ({
                ...message,
                content: (message.content || "") + delta,
              }));
            }
            // 澶勭悊 Final Result
            else if (event.type === "result") {
              const { text, code, code_exec_res, trace, images, image_artifacts } = event.data;
              updateTempModelMessage((message) => {
                const finalTraceStr = (trace || currentTrace).join("\n");
                return {
                  ...message,
                  content: text || message.content,
                  code: code,
                  codeRes: `=== Analysis Process Log ===\n${finalTraceStr}\n\n=== Execution Result ===\n${code_exec_res || ""}`,
                };
              });
              // 濡傛灉鏈夊浘鐗囷紝鍒锋柊鍥剧墖鍒楄〃\
              if (images && images.length > 0) {
                // 鏋勯€犱复鏃剁殑 PictureItem 瀵硅薄
                const artifacts = Array.isArray(image_artifacts) ? image_artifacts : [];
                const newPics = images
                  .map((imgUrl: any, idx: number) => {
                    const normalizedPath = normalizeImageUrl(imgUrl);
                    const artifact = artifacts[idx] || null;
                    return {
                      id: Date.now() + idx, // 临时 ID
                      path: normalizedPath,
                      name: "Generated Result",
                      imageId: artifact?.imageId,
                      artifact,
                    };
                  })
                  .filter((item: any) => Boolean(item.path));

                // 鏇存柊鍒楄〃骞跺埛鏂版椂闂存埑
                if (newPics.length > 0) {
                  setPictureList((prev) => [...newPics, ...prev]);
                  setActiveImageIndex(0);
                  setImgTimestamp(Date.now());
                }
              }
            } else if (event.type === "error") {
              const errorText = String(
                event.data ||
                  "AI model has some problems, please try again later.",
              );
              updateTempModelMessage((message) => ({
                ...message,
                content: message.content || errorText,
                codeRes: message.codeRes
                  ? `${message.codeRes}\n${errorText}`
                  : `=== Analysis Process Log ===\n${currentTrace.join("\n")}\n\n=== Execution Result ===\n${errorText}`,
              }));
              message.error(errorText);
            }
          } catch (e) {
            console.error("JSON Parse Error", e);
          }
        }
      }
    } catch (err) {
      console.error(err);
      message.error("AI model has some problems, please try again later.");
    } finally {
      setLoading(false);
      await getPictureList();
      await getCsvResult();
    }
  };

  const handleClearChatHistory = useCallback(async () => {
    await apis.clearChatHistory(Number(activeKey));
    await getChatMsgList(activeKey);
    sessionStorage.removeItem("BioGPT___scrollTopCache_" + activeKey);
  }, [activeKey]);

  const handleClearResults = async () => {
    const res = await apis.clearResults();
    if (res?.code === 200) {
      message.success("Clear analysis results successfully");
      await getCsvResult();
      await getPictureList();
      setActiveImageIndex(0);
      setDataKeyword("");
    }
  };

  const activePicture = useMemo(() => {
    if (!pictureList.length) return null;
    const safeIndex = Math.max(
      0,
      Math.min(activeImageIndex, pictureList.length - 1),
    );
    return pictureList[safeIndex];
  }, [pictureList, activeImageIndex]);

  const activePicturePreviewSrc = useMemo(() => {
    if (!activePicture?.path) return "";
    return appendCacheBust(activePicture.path, imgTimestamp);
  }, [activePicture, appendCacheBust, imgTimestamp]);

  const activeImageArtifact: ImageArtifact | null = useMemo(() => {
    return activePicture?.artifact || null;
  }, [activePicture]);

  const getPathnameWithoutQuery = useCallback((rawUrl: string): string => {
    const url = String(rawUrl || "");
    return (url.split("#")[0] || "").split("?")[0] || "";
  }, []);

  const getPathBaseName = useCallback(
    (rawPath: string): string => {
      const normalized = getPathnameWithoutQuery(rawPath).replace(/\\/g, "/");
      return normalized.split("/").filter(Boolean).pop() || "";
    },
    [getPathnameWithoutQuery],
  );

  const isPdfUrl = useCallback(
    (rawUrl: string): boolean => {
      return getPathnameWithoutQuery(rawUrl).toLowerCase().endsWith(".pdf");
    },
    [getPathnameWithoutQuery],
  );

  const activePictureDownloadName = useMemo(() => {
    const baseName = getPathBaseName(activePicture?.path || "");
    if (baseName) return baseName;
    return isPdfUrl(activePicture?.path || "") ? "result.pdf" : "result.png";
  }, [activePicture, getPathBaseName, isPdfUrl]);

  const activePictureLabel = useMemo(() => {
    return getPathBaseName(activePicture?.path || "") || "Generated Result";
  }, [activePicture, getPathBaseName]);

  const activeImageHasFigNotes = useMemo(() => {
    return Boolean(String(activeImageArtifact?.figNotesMarkdown || "").trim());
  }, [activeImageArtifact]);

  const normalizedColumns = useMemo(() => {
    return (csvResult.columns || []).map((col, idx) => ({
      ...col,
      key: col?.key || col?.dataIndex || `col_${idx}`,
      ellipsis: true,
    }));
  }, [csvResult.columns]);

  const filteredCsvData = useMemo(() => {
    const source = csvResult.dataSource || [];
    const keyword = dataKeyword.trim().toLowerCase();
    if (!keyword) return source;
    return source.filter((row) => {
      const values = Object.values(row || {});
      return values.some((value) =>
        String(value ?? "")
          .toLowerCase()
          .includes(keyword),
      );
    });
  }, [csvResult.dataSource, dataKeyword]);

  const activeWorkDirLabel = useMemo(
    () => getPathBaseName(activeWorkDir) || "No workspace selected",
    [activeWorkDir],
  );
  const hasCsvFilter = !!dataKeyword.trim();

  const toCsvCell = (value: any): string => {
    const text = value == null ? "" : String(value);
    if (/[",\n]/.test(text)) return `"${text.replace(/"/g, '""')}"`;
    return text;
  };

  const resolveColumnDataKey = (col: Record<string, any>): string => {
    const dataIndex = col?.dataIndex;
    if (Array.isArray(dataIndex)) return String(dataIndex[0] ?? "");
    if (typeof dataIndex === "string") return dataIndex;
    if (typeof col?.key === "string") return col.key;
    if (typeof col?.title === "string") return col.title;
    return "";
  };

  const openImageArtifactModal = useCallback(() => {
    if (!activePicture) return;
    setImageArtifactPrompt("");
    setSelectedImageRegion(null);
    setIsSelectingImageRegion(false);
    setImageEditOverwrite(false);
    regionStartRef.current = null;
    setIsImageArtifactModalOpen(true);
  }, [activePicture]);

  const getPointerRegionPoint = useCallback((event: React.MouseEvent<HTMLDivElement>): { x: number; y: number } | null => {
    const frame = imageAnnotationFrameRef.current;
    if (!frame) return null;
    const rect = frame.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      x: clamp((event.clientX - rect.left) / rect.width, 0, 1),
      y: clamp((event.clientY - rect.top) / rect.height, 0, 1),
    };
  }, []);

  const beginImageRegionSelection = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    if (!activePicture || isPdfUrl(activePicture.path)) return;
    const point = getPointerRegionPoint(event);
    if (!point) return;
    regionStartRef.current = point;
    setSelectedImageRegion({ x: point.x, y: point.y, width: 0, height: 0 });
    setIsSelectingImageRegion(true);
  }, [activePicture, getPointerRegionPoint, isPdfUrl]);

  const updateImageRegionSelection = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    if (!isSelectingImageRegion || !regionStartRef.current) return;
    const point = getPointerRegionPoint(event);
    if (!point) return;
    const start = regionStartRef.current;
    setSelectedImageRegion({
      x: Math.min(start.x, point.x),
      y: Math.min(start.y, point.y),
      width: Math.abs(point.x - start.x),
      height: Math.abs(point.y - start.y),
    });
  }, [getPointerRegionPoint, isSelectingImageRegion]);

  const finishImageRegionSelection = useCallback(() => {
    setIsSelectingImageRegion(false);
    regionStartRef.current = null;
    setSelectedImageRegion((region) => {
      if (!region || region.width < 0.01 || region.height < 0.01) return null;
      return region;
    });
  }, []);

  const handleAskAboutImage = useCallback(async () => {
    if (!activePicture) return;
    const artifact = activeImageArtifact;
    const prompt = imageArtifactPrompt.trim();
    let savedArtifact = artifact;
    const imageId = artifact?.imageId || activePicture.imageId;
    const needsInferredContext = Boolean(
      imageId &&
      (!String(savedArtifact?.figNotesMarkdown || "").trim() || !String(savedArtifact?.generatedCode || "").trim())
    );
    if (imageId && needsInferredContext) {
      setImageInferLoading(true);
      try {
        const res = await apis.inferImageArtifactFigNotes(imageId, { hint: prompt || activePictureLabel });
        savedArtifact = res?.data?.artifact || savedArtifact;
        setPictureList((prev) =>
          prev.map((item) =>
            (item.imageId && item.imageId === imageId) || item.path === activePicture.path
              ? { ...item, artifact: savedArtifact || item.artifact, imageId: savedArtifact?.imageId || item.imageId }
              : item,
          ),
        );
      } catch (err) {
        console.error(err);
        message.warning("Fig Notes could not be inferred automatically; continuing with path context.");
      } finally {
        setImageInferLoading(false);
      }
    }
    if (imageId && selectedImageRegion) {
      try {
        const res = await apis.addImageArtifactAnnotation(imageId, {
          type: "rect",
          region: selectedImageRegion,
          note: prompt,
        });
        savedArtifact = res?.data?.artifact || artifact;
        setPictureList((prev) =>
          prev.map((item) =>
            item.path === activePicture.path
              ? { ...item, artifact: savedArtifact || item.artifact, imageId: savedArtifact?.imageId || item.imageId }
              : item,
          ),
        );
      } catch (err) {
        console.error(err);
        message.warning("Selected region could not be saved, but it will still be included in the chat input.");
      }
    }
    const regionText = selectedImageRegion
      ? `Selected region (normalized rectangle): x=${selectedImageRegion.x.toFixed(4)}, y=${selectedImageRegion.y.toFixed(4)}, width=${selectedImageRegion.width.toFixed(4)}, height=${selectedImageRegion.height.toFixed(4)}`
      : "";
    const contextLines = [
      "I want to discuss or modify the selected image artifact.",
      `Image URL: ${activePicture.path}`,
      savedArtifact?.imageId ? `Image ID: ${savedArtifact.imageId}` : "",
      savedArtifact?.filePath ? `File path: ${savedArtifact.filePath}` : "",
      savedArtifact?.workingDir ? `Workspace: ${savedArtifact.workingDir}` : activeWorkDir ? `Workspace: ${activeWorkDir}` : "",
      savedArtifact?.prompt ? `Original prompt: ${savedArtifact.prompt}` : "",
      savedArtifact?.figNotesMarkdown ? `Fig Notes:\n${savedArtifact.figNotesMarkdown}` : "",
      regionText,
      prompt ? `Requested change/question: ${prompt}` : "Requested change/question: ",
    ].filter(Boolean);
    setUserInput(contextLines.join("\n"));
    if (activeKey) {
      sessionStorage.setItem(`BioGPT___userInputCache_${activeKey}`, contextLines.join("\n"));
    }
    setIsImageArtifactModalOpen(false);
    message.info("Image context copied into the chat input.");
  }, [activeImageArtifact, activeKey, activePicture, activePictureLabel, activeWorkDir, imageArtifactPrompt, selectedImageRegion]);

  const handleCreateImageEditVersion = useCallback(async () => {
    if (!activePicture) return;
    const artifact = activeImageArtifact;
    const imageId = artifact?.imageId || activePicture.imageId;
    if (!imageId) {
      message.warning("This image has no artifact ID yet. Generate it from Task Studio first, then edit it.");
      return;
    }
    setImageEditLoading(true);
    try {
      const prompt = imageArtifactPrompt.trim() || "Create an edited version from the selected image region.";
      if (!String(artifact?.figNotesMarkdown || "").trim() || !String(artifact?.generatedCode || "").trim()) {
        try {
          await apis.inferImageArtifactFigNotes(imageId, { hint: prompt || activePictureLabel });
        } catch (err) {
          console.warn("Image context inference before edit failed", err);
        }
      }
      const annotation = selectedImageRegion
        ? { type: "rect", region: selectedImageRegion, note: prompt }
        : undefined;
      const res = await apis.createImageArtifactEdit(imageId, { prompt, annotation, overwrite: imageEditOverwrite });
      const artifactResult = res?.data?.artifact;
      const nextPath = normalizeImageUrl(res?.data?.path || artifactResult?.publicUrl || artifactResult?.filePath || "");
      if (!nextPath) throw new Error("No edited image returned");
      const nextPic: PictureItem = {
        id: Date.now(),
        path: nextPath,
        name: getPathBaseName(nextPath) || "Edited Result",
        imageId: artifactResult?.imageId,
        artifact: artifactResult,
      };
      if (imageEditOverwrite) {
        setPictureList((prev) =>
          prev.map((item) =>
            (item.imageId && item.imageId === imageId) || item.path === activePicture.path
              ? { ...item, path: nextPath, name: nextPic.name, imageId: artifactResult?.imageId || item.imageId, artifact: artifactResult || item.artifact }
              : item,
          ),
        );
      } else {
        setPictureList((prev) => [nextPic, ...prev]);
        setActiveImageIndex(0);
      }
      setImgTimestamp(Date.now());
      setIsImageArtifactModalOpen(false);
      message.success(imageEditOverwrite ? "Image artifact overwritten." : "Edited image version created.");
    } catch (err: any) {
      console.error(err);
      message.error(err?.response?.data?.msg || err?.message || "Failed to create edited image version.");
    } finally {
      setImageEditLoading(false);
    }
  }, [activeImageArtifact, activePicture, activePictureLabel, getPathBaseName, imageArtifactPrompt, imageEditOverwrite, normalizeImageUrl, selectedImageRegion]);

  const handleExportCsv = useCallback(() => {
    if (!filteredCsvData.length) {
      message.info("No data to export.");
      return;
    }

    const fallbackColumns = Object.keys(filteredCsvData[0] || {}).map(
      (key) => ({
        title: key,
        dataIndex: key,
      }),
    );
    const columns: Record<string, any>[] = normalizedColumns.length
      ? (normalizedColumns as Record<string, any>[])
      : fallbackColumns;

    const header = columns
      .map((col) => toCsvCell(col?.title ?? resolveColumnDataKey(col)))
      .join(",");
    const body = filteredCsvData.map((row) =>
      columns
        .map((col) => toCsvCell(row?.[resolveColumnDataKey(col)]))
        .join(","),
    );

    const csvText = [header, ...body].join("\n");
    const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `chat_data_result_${Date.now()}.csv`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }, [filteredCsvData, normalizedColumns]);

  const moveToPrevImage = useCallback(() => {
    if (pictureList.length <= 1) return;
    setActiveImageIndex((prev) =>
      prev <= 0 ? pictureList.length - 1 : prev - 1,
    );
  }, [pictureList.length]);

  const moveToNextImage = useCallback(() => {
    if (pictureList.length <= 1) return;
    setActiveImageIndex((prev) =>
      prev >= pictureList.length - 1 ? 0 : prev + 1,
    );
  }, [pictureList.length]);

  useEffect(() => {
    if (!pictureList.length) {
      setActiveImageIndex(0);
      return;
    }
    setActiveImageIndex((prev) => Math.min(prev, pictureList.length - 1));
  }, [pictureList.length]);

  // === Layout Handlers ===
  const onResizeLeft = (event: any, { size }: ResizeCallbackData) => {
    setLeftWidth(size.width);
  };
  const onResizeTopRight = (event: any, { size }: ResizeCallbackData) => {
    setTopRightHeight(size.height);
  };
  return (
    <div className="chat-page-container">
      <Modal
        title="Select Workspace for This Chat"
        open={isWorkDirModalOpen}
        onOk={saveWorkDirForActiveChat}
        onCancel={() => setIsWorkDirModalOpen(false)}
        okButtonProps={{ disabled: !selectedWorkDir }}
      >
        <Spin spinning={folderTreeLoading}>
          <div style={{ marginBottom: 8, color: "#666" }}>
            This workspace is saved only for the current Task Studio conversation.
          </div>
          <DirectoryTree
            treeData={folderTreeData}
            selectedKeys={selectedWorkDir ? [selectedWorkDir] : []}
            onSelect={(keys) => setSelectedWorkDir(String(keys?.[0] || ""))}
            height={360}
            showIcon
          />
        </Spin>
      </Modal>
      <Modal
        title="Image Artifact"
        open={isImageArtifactModalOpen}
        onOk={handleAskAboutImage}
        okText="Use in Chat"
        onCancel={() => setIsImageArtifactModalOpen(false)}
        confirmLoading={imageEditLoading}
        width={820}
      >
        <div className="image-artifact-modal">
          <div className="image-artifact-preview-row">
            {activePicture && !isPdfUrl(activePicture.path) ? (
              <div
                className="image-artifact-annotator"
                ref={imageAnnotationFrameRef}
                onMouseDown={beginImageRegionSelection}
                onMouseMove={updateImageRegionSelection}
                onMouseUp={finishImageRegionSelection}
                onMouseLeave={finishImageRegionSelection}
              >
                <img src={activePicturePreviewSrc} alt="Selected result" draggable={false} />
                {selectedImageRegion && (
                  <div
                    className="image-artifact-region-box"
                    style={{
                      left: `${selectedImageRegion.x * 100}%`,
                      top: `${selectedImageRegion.y * 100}%`,
                      width: `${selectedImageRegion.width * 100}%`,
                      height: `${selectedImageRegion.height * 100}%`,
                    }}
                  />
                )}
              </div>
            ) : (
              <div className="image-artifact-file-badge">PDF / File Artifact</div>
            )}
            <div className="image-artifact-meta">
              <div><strong>Image:</strong> {activePictureLabel}</div>
              <div><strong>ID:</strong> {activeImageArtifact?.imageId || activePicture?.imageId || "Unregistered"}</div>
              <div><strong>Workspace:</strong> {activeImageArtifact?.workingDir || activeWorkDir || "—"}</div>
              <div><strong>Source message:</strong> {activeImageArtifact?.sourceMessageId || "—"}</div>
              <div><strong>Version:</strong> v{activeImageArtifact?.version || 1}{activeImageArtifact?.parentImageId ? ` · parent ${activeImageArtifact.parentImageId}` : ""}</div>
              <div><strong>Fig Notes:</strong> {activeImageHasFigNotes ? "Recorded" : "Not recorded yet"}</div>
              <div><strong>Edit mode:</strong> {activeImageArtifact?.editMetadata?.mode || "Original / generated image"}</div>
              <div><strong>Region:</strong> {selectedImageRegion ? `${Math.round(selectedImageRegion.width * 100)}% × ${Math.round(selectedImageRegion.height * 100)}%` : "Drag on image to select"}</div>
              {selectedImageRegion && (
                <Button size="small" onClick={() => setSelectedImageRegion(null)}>Clear region</Button>
              )}
            </div>
          </div>
          <div className="image-artifact-section">
            <strong>Original prompt</strong>
            <pre>{activeImageArtifact?.prompt || "No prompt recorded for this file yet."}</pre>
          </div>
          <div className="image-artifact-section">
            <strong>Fig Notes</strong>
            <pre>{activeImageArtifact?.figNotesMarkdown || "No Fig Notes recorded for this file yet."}</pre>
          </div>
          <div className="image-artifact-section">
            <strong>Generated code</strong>
            <pre>{activeImageArtifact?.generatedCode || "No generated code recorded for this file yet."}</pre>
          </div>
          <TextArea
            rows={4}
            value={imageArtifactPrompt}
            onChange={(e) => setImageArtifactPrompt(e.target.value)}
            placeholder="Ask about this image, or describe the edit you want. Example: make the title larger, change the palette, annotate the top-right cluster..."
          />
          <Space className="image-artifact-actions" wrap>
            <Button
              loading={imageInferLoading}
              disabled={!activeImageArtifact?.imageId && !activePicture?.imageId}
              onClick={async () => {
                const imageId = activeImageArtifact?.imageId || activePicture?.imageId;
                if (!imageId || !activePicture) return;
                setImageInferLoading(true);
                try {
                  const res = await apis.inferImageArtifactFigNotes(imageId, {
                    hint: imageArtifactPrompt.trim() || activePictureLabel,
                    force: true,
                  });
                  const artifactResult = res?.data?.artifact;
                  setPictureList((prev) =>
                    prev.map((item) =>
                      (item.imageId && item.imageId === imageId) || item.path === activePicture.path
                        ? { ...item, artifact: artifactResult || item.artifact, imageId: artifactResult?.imageId || item.imageId }
                        : item,
                    ),
                  );
                  message.success("Fig Notes inferred from image/path context.");
                } catch (err: any) {
                  console.error(err);
                  message.error(err?.response?.data?.msg || err?.message || "Failed to infer Fig Notes.");
                } finally {
                  setImageInferLoading(false);
                }
              }}
            >
              Infer Fig Notes
            </Button>
            <Switch
              checked={imageEditOverwrite}
              checkedChildren="Overwrite"
              unCheckedChildren="New version"
              onChange={setImageEditOverwrite}
              disabled={imageEditLoading}
            />
            <Button
              type="primary"
              ghost
              loading={imageEditLoading}
              disabled={!activeImageArtifact?.imageId && !activePicture?.imageId}
              onClick={handleCreateImageEditVersion}
            >
              {imageEditOverwrite ? "Overwrite Image" : "Create Edited Version"}
            </Button>
            <span>{imageEditOverwrite ? "Updates the current artifact and keeps Fig Notes." : "Creates a child image artifact and keeps the original unchanged."}</span>
          </Space>
        </div>
      </Modal>
      {/* === Left Column === */}
      <ResizableBox
        width={leftWidth}
        height={Infinity}
        axis="x"
        resizeHandles={["e"]}
        minConstraints={[420, getViewportHeight()]}
        maxConstraints={[getViewportWidth() * 0.72, getViewportHeight()]}
        onResize={onResizeLeft}
        className="chat-left-column"
        handle={(h, ref) => (
          <span className={`custom-handle custom-handle-e`} ref={ref}>
            <div className="handle-bar-vertical" />
          </span>
        )}
      >
        <div
          style={{ height: "100%", display: "flex", flexDirection: "column" }}
        >
          {/* 1. Chat Interface */}
          <div className="quadrant-container flex-grow">
            <Card
              title="Task Studio"
              className="quadrant-card"
              extra={
                <Space size={4}>
                  <Tooltip title={activeWorkDir ? `Workspace: ${activeWorkDirLabel}` : "Select workspace"}>
                    <Button
                      type="link"
                      icon={<FolderOpenOutlined />}
                      onClick={openWorkDirModal}
                      disabled={!activeKey || loading}
                    />
                  </Tooltip>
                  <Tooltip title="New chat">
                    <Button
                      type="link"
                      icon={<PlusOutlined />}
                      onClick={add}
                      disabled={loading}
                    />
                  </Tooltip>
                  <Tooltip title="Refresh current conversation">
                    <Button
                      type="link"
                      icon={<ReloadOutlined />}
                      onClick={() => activeKey && getChatMsgList(activeKey)}
                      disabled={!activeKey || loading}
                    />
                  </Tooltip>
                  <Tooltip title="Clear current conversation history">
                    <Button
                      type="link"
                      icon={<ClearOutlined />}
                      onClick={handleClearChatHistory}
                      disabled={!activeKey || loading}
                    />
                  </Tooltip>
                </Space>
              }
              styles={{
                body: {
                  display: "flex",
                  flexDirection: "column",
                  height: "calc(100% - 57px)",
                  padding: 12,
                },
              }}
            >
              <div className="chat-tabs-container">
                <Spin spinning={chatTabListLoading}>
                  <Tabs
                    type="editable-card"
                    onChange={onChange}
                    activeKey={activeKey}
                    onEdit={onEdit}
                    items={chatTabList}
                    size="small"
                  />
                </Spin>
              </div>

              <div className="chat-messages-container">
                <Spin spinning={chatMsgListLoading}>
                  {chatTabList?.length ? (
                    messageList.length > 0 ? (
                      <MessageList
                        messages={messageList}
                        isLoading={loading}
                        chatId={`${activeKey}`}
                      />
                    ) : (
                      <div className="chat-empty-state">
                        <div className="chat-empty-icon">💬</div>
                        <div className="chat-empty-title">Ready for analysis</div>
                        <div className="chat-empty-copy">
                          Ask for a dataset summary, plot, statistical check, or code-backed analysis.
                        </div>
                      </div>
                    )
                  ) : (
                    <Result
                      title="Start a conversation"
                      subTitle="Create a chat to begin analysis."
                      extra={<Button type="primary" onClick={add}>New Chat</Button>}
                    />
                  )}
                </Spin>
              </div>

              <div className="chat-input-container">
                <div className="chat-input-meta">
                  <span>Enter to send · Shift+Enter for new line</span>
                  <span>{userInput.length} chars</span>
                </div>
                <div className="input-wrapper">
                  <TextArea
                    className="custom-textarea"
                    placeholder={
                      activeKey
                        ? "Ask Task Studio to analyze artifacts, explain results, generate code, or prepare work for Research Workspace..."
                        : "Create or select a conversation first..."
                    }
                    onPressEnter={onPressEnterToSubmit}
                    value={userInput}
                    disabled={!activeKey || loading}
                    onChange={(e) => {
                      setUserInput(e.target.value);
                      if (activeKey)
                        sessionStorage.setItem(
                          `BioGPT___userInputCache_${activeKey}`,
                          e.target.value,
                        );
                    }}
                  />
                  <Button
                    type="primary"
                    disabled={!activeKey || !userInput.trim().length || loading}
                    onClick={handleChatWithModel}
                    className="send-btn"
                  >
                    Send
                  </Button>
                </div>
              </div>
            </Card>
          </div>
        </div>
      </ResizableBox>

      {/* === Right Column === */}
      <div className="chat-right-column">
        <div
          style={{ height: "100%", display: "flex", flexDirection: "column" }}
        >
          {/* 3. Top-Right: Image Results */}
          <ResizableBox
            width={Infinity}
            height={topRightHeight}
            axis="y"
            resizeHandles={["s"]}
            minConstraints={[100, 340]}
            maxConstraints={[2000, getViewportHeight() - 100]}
            onResize={onResizeTopRight}
            className="quadrant-container"
            handle={(h, ref) => (
              <span className={`custom-handle custom-handle-s`} ref={ref}>
                <div className="handle-bar-horizontal" />
              </span>
            )}
          >
            <Card
              title="Image Results"
              className="quadrant-card"
              extra={
                <Space size={4}>
                  {activePicture && (
                    <Tooltip title={activeImageHasFigNotes ? "Fig Notes, image source, and edit actions" : "Image source, edit actions, and empty Fig Notes"}>
                      <Button
                        type="link"
                        icon={activeImageArtifact ? <CodeOutlined /> : <MessageOutlined />}
                        onClick={openImageArtifactModal}
                      />
                    </Tooltip>
                  )}
                  {activePicture && (
                    <Tooltip title="Download current result">
                      <Button
                        type="link"
                        icon={<DownloadOutlined />}
                        href={activePicture.path}
                        download={activePictureDownloadName}
                      />
                    </Tooltip>
                  )}
                  {activePicture && (
                    <Tooltip title="Open current result">
                      <Button
                        type="link"
                        icon={<EyeOutlined />}
                        href={activePicture.path}
                        target="_blank"
                      />
                    </Tooltip>
                  )}
                  <Tooltip title="Previous image">
                    <Button
                      type="link"
                      icon={<LeftOutlined />}
                      onClick={moveToPrevImage}
                      disabled={pictureList.length <= 1}
                    />
                  </Tooltip>
                  <Tooltip title="Next image">
                    <Button
                      type="link"
                      icon={<RightOutlined />}
                      onClick={moveToNextImage}
                      disabled={pictureList.length <= 1}
                    />
                  </Tooltip>
                  <Tooltip title="Refresh">
                    <Button
                      type="link"
                      icon={<ReloadOutlined />}
                      onClick={() => getPictureList()}
                    />
                  </Tooltip>
                </Space>
              }
              styles={{
                body: {
                  padding: 0,
                  height: "calc(100% - 57px)",
                  display: "flex",
                  flexDirection: "column",
                },
              }}
            >
              <Spin
                spinning={pictureListLoading}
                wrapperClassName="image-result-spin"
                style={{ width: "100%", height: "100%" }}
              >
                {pictureList.length > 0 ? (
                  <div className="image-result-panel">
                    <div className="image-result-stage">
                      <ImageResult
                        src={activePicturePreviewSrc}
                        alt={`Analysis Result ${activePicture?.id || ""}`}
                      />
                    </div>
                    {pictureList.length > 1 && (
                      <div className="image-thumb-strip">
                        {pictureList.map((pic, idx) => (
                          <button
                            key={`${pic.id}_${idx}`}
                            className={`image-thumb-item ${idx === activeImageIndex ? "active" : ""}`}
                            onClick={() => setActiveImageIndex(idx)}
                            title={
                              getPathBaseName(pic.path) || `Result ${idx + 1}`
                            }
                          >
                            {isPdfUrl(pic.path) ? (
                              <div className="image-thumb-pdf">
                                <FilePdfOutlined />
                                <span>PDF</span>
                              </div>
                            ) : (
                              <img
                                src={appendCacheBust(pic.path, imgTimestamp)}
                                alt={`result-${idx + 1}`}
                              />
                            )}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ) : (
                  <div
                    style={{
                      height: "100%",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                    }}
                  >
                    <Empty
                      description="No images generated"
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                    />
                  </div>
                )}
              </Spin>
            </Card>
          </ResizableBox>

          {/* 4. Bottom-Right: Data Results */}
          <div className="quadrant-container flex-grow">
            <Card
              title={
                <Space>
                  <span>Data Results</span>
                  {csvResult.dataSource.length > 0 && (
                    <Tag color="blue">
                      {filteredCsvData.length}/{csvResult.dataSource.length}{" "}
                      Rows
                    </Tag>
                  )}
                  {normalizedColumns.length > 0 && (
                    <Tag color="cyan">{normalizedColumns.length} Cols</Tag>
                  )}
                  {hasCsvFilter && (
                    <Tooltip title={`Filter: ${dataKeyword}`}>
                      <Tag color="gold">Filtered</Tag>
                    </Tooltip>
                  )}
                </Space>
              }
              className="quadrant-card"
              extra={
                <Space>
                  <Tooltip title="Export CSV">
                    <Button
                      type="link"
                      icon={<DownloadOutlined />}
                      onClick={handleExportCsv}
                      disabled={!filteredCsvData.length}
                    />
                  </Tooltip>
                  <Button
                    type="link"
                    icon={<ReloadOutlined />}
                    onClick={() => void getCsvResult()}
                  />
                  <Button
                    type="link"
                    icon={<ClearOutlined />}
                    onClick={handleClearResults}
                  />
                </Space>
              }
              styles={{
                body: {
                  padding: 0,
                  height: "calc(100% - 57px)",
                  overflow: "hidden",
                },
              }}
            >
              <Spin spinning={csvLoading} wrapperClassName="h-full">
                <div className="data-result-panel">
                  <div className="data-result-toolbar">
                    <Search
                      allowClear
                      size="small"
                      placeholder="Filter table values"
                      value={dataKeyword}
                      onChange={(e) => setDataKeyword(e.target.value)}
                    />
                  </div>
                  <div className="data-result-table-wrap">
                    {filteredCsvData.length && normalizedColumns.length ? (
                      <Table
                        dataSource={filteredCsvData}
                        columns={normalizedColumns}
                        // Keep rowKey stable for sort/filter updates.
                        rowKey={(_record, index) => `${index ?? 0}`}
                        scroll={{ x: "max-content", y: "100%" }}
                        size="small"
                        pagination={{
                          pageSize: 50,
                          showSizeChanger: true,
                          pageSizeOptions: [20, 50, 100, 200],
                        }}
                        className="custom-table"
                      />
                    ) : (
                      <div
                        style={{
                          height: "100%",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                        }}
                      >
                        <Empty
                          description={
                            dataKeyword ? "No matched data" : "No data results"
                          }
                          image={Empty.PRESENTED_IMAGE_SIMPLE}
                        />
                      </div>
                    )}
                  </div>
                </div>
              </Spin>
            </Card>
          </div>
        </div>
      </div>
    </div>
  );
};

export default memo(Chat);
