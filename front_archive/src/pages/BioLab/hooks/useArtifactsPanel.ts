import { useCallback, useEffect, useRef, useState } from 'react';
import { loadArtifactPreview, PreviewRequestGate } from '../ArtifactPreviewUtils';

type ArtifactLike = {
  id: number;
  run_id: number;
  node_id: string;
  path: string;
  media_type?: string;
  size_bytes?: number;
  checksum?: string;
  created_at?: string;
  [key: string]: any;
};

export const useArtifactsPanel = (params: {
  apiBaseUrl: string;
  currentFolder: string;
}) => {
  const { apiBaseUrl, currentFolder } = params;

  const [runArtifacts, setRunArtifacts] = useState<ArtifactLike[]>([]);
  const [artifactsLoading, setArtifactsLoading] = useState(false);
  const [artifactPreviewVisible, setArtifactPreviewVisible] = useState(false);
  const [artifactPreviewLoading, setArtifactPreviewLoading] = useState(false);
  const [artifactPreviewItem, setArtifactPreviewItem] = useState<ArtifactLike | null>(null);
  const [artifactPreviewData, setArtifactPreviewData] = useState<any>(null);
  const [artifactPreviewResolvedPath, setArtifactPreviewResolvedPath] = useState('');
  const [artifactPreviewError, setArtifactPreviewError] = useState('');
  const requests = useRef(new PreviewRequestGate());
  const previewPath = useRef('');

  const resetArtifactPreview = useCallback(() => {
    requests.current.cancel();
    previewPath.current = '';
    setArtifactPreviewVisible(false);
    setArtifactPreviewLoading(false);
    setArtifactPreviewItem(null);
    setArtifactPreviewData(null);
    setArtifactPreviewResolvedPath('');
    setArtifactPreviewError('');
  }, []);

  useEffect(() => {
    resetArtifactPreview();
    return () => requests.current.cancel();
  }, [apiBaseUrl, currentFolder, resetArtifactPreview]);

  const fetchRunArtifacts = useCallback(async (runId: number, silent = true): Promise<boolean> => {
    if (!Number.isFinite(runId) || runId <= 0) {
      setRunArtifacts([]);
      return false;
    }
    if (!silent) setArtifactsLoading(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/workflows/runs/${runId}/artifacts`);
      if (!res.ok) {
        throw new Error(`artifact list request failed: ${res.status}`);
      }
      const data = await res.json();
      if (data.code === 200) {
        const rows = Array.isArray(data.data?.artifacts) ? data.data.artifacts : [];
        rows.sort((a: ArtifactLike, b: ArtifactLike) => {
          const left = String(b?.created_at || '');
          const right = String(a?.created_at || '');
          return left.localeCompare(right);
        });
        setRunArtifacts(rows);
        return true;
      }
      return false;
    } catch (e) {
      console.warn('Artifact fetch failed', e);
      return false;
    } finally {
      if (!silent) setArtifactsLoading(false);
    }
  }, [apiBaseUrl]);

  const resolveArtifactPathForPreview = useCallback((artifactPath: string): string => {
    const raw = String(artifactPath || '').trim();
    if (!raw) return '';
    const normalizedCurrentFolder = String(currentFolder || '').replace(/\\/g, '/').replace(/\/+$/, '');
    const isWindowsAbs = /^[a-zA-Z]:[\\/]/.test(raw);
    const isWslAbs = raw.startsWith('/mnt/');
    const isUnixAbs = raw.startsWith('/') && !raw.startsWith('./');
    const isHttpUrl = /^https?:\/\//i.test(raw);
    if (isWindowsAbs || isWslAbs || isUnixAbs || isHttpUrl) return raw;
    if (!normalizedCurrentFolder) return raw;
    if (raw.startsWith('./')) {
      return `${normalizedCurrentFolder}/${raw.slice(2)}`;
    }
    return `${normalizedCurrentFolder}/${raw.replace(/^\/+/, '')}`;
  }, [currentFolder]);

  const fetchArtifactPreview = useCallback(async (item: ArtifactLike, opts?: { silent?: boolean }) => {
    if (!item?.path) return;
    const silent = !!opts?.silent;
    const resolvedPath = resolveArtifactPathForPreview(item.path);
    const controller = requests.current.begin();
    // A refresh keeps the displayed image (and zoom) even if refresh fails.
    if (previewPath.current !== resolvedPath) setArtifactPreviewData(null);
    previewPath.current = resolvedPath;
    setArtifactPreviewError('');
    setArtifactPreviewItem(item);
    setArtifactPreviewResolvedPath(resolvedPath);
    if (!silent) setArtifactPreviewVisible(true);
    setArtifactPreviewLoading(true);
    try {
      const data = await loadArtifactPreview(resolvedPath, apiBaseUrl, controller.signal);
      if (requests.current.isCurrent(controller)) setArtifactPreviewData(data);
    } catch (e) {
      if (requests.current.isCurrent(controller)) {
        setArtifactPreviewError(e instanceof Error ? e.message : 'Failed to load artifact preview.');
      }
    } finally {
      if (requests.current.isCurrent(controller)) setArtifactPreviewLoading(false);
    }
  }, [apiBaseUrl, resolveArtifactPathForPreview]);

  const handleOpenArtifactPreview = useCallback(async (item: ArtifactLike) => {
    await fetchArtifactPreview(item, { silent: false });
  }, [fetchArtifactPreview]);

  const handleRefreshArtifactPreview = useCallback(async () => {
    if (!artifactPreviewItem) return;
    await fetchArtifactPreview(artifactPreviewItem, { silent: true });
  }, [artifactPreviewItem, fetchArtifactPreview]);

  const handleCloseArtifactPreview = useCallback(() => {
    requests.current.cancel();
    setArtifactPreviewLoading(false);
    setArtifactPreviewVisible(false);
  }, []);

  return {
    runArtifacts,
    setRunArtifacts,
    artifactsLoading,
    setArtifactsLoading,
    artifactPreviewVisible,
    setArtifactPreviewVisible,
    artifactPreviewLoading,
    setArtifactPreviewLoading,
    artifactPreviewItem,
    setArtifactPreviewItem,
    artifactPreviewData,
    setArtifactPreviewData,
    artifactPreviewResolvedPath,
    artifactPreviewError,
    resetArtifactPreview,
    setArtifactPreviewResolvedPath,
    fetchRunArtifacts,
    fetchArtifactPreview,
    handleOpenArtifactPreview,
    handleRefreshArtifactPreview,
    handleCloseArtifactPreview,
  };
};
