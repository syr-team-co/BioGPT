import { loadArtifactPreview } from './ArtifactPreviewUtils';

/** Resolve project paths without treating the normal same-origin API base ("") as missing. */
export function resolveChatImagePath(rawPath: string, currentFolder?: string): string {
  const raw = String(rawPath || '').trim();
  if (!raw) return '';
  if (/^https?:\/\//i.test(raw)) return raw;
  const folder = String(currentFolder || '').replace(/\\/g, '/').replace(/\/+$/, '');
  if (raw === '/workspace/project_data' || raw.startsWith('/workspace/project_data/')) {
    const suffix = raw.slice('/workspace/project_data'.length).replace(/^\/+/, '');
    return folder ? `${folder}${suffix ? `/${suffix}` : ''}` : raw;
  }
  if (/^[a-zA-Z]:[\\/]/.test(raw) || raw.startsWith('/')) return raw;
  return folder ? `${folder}/${raw.replace(/^\.\/+/, '').replace(/^\/+/, '')}` : raw;
}

export async function loadChatImagePreview(path: string, apiBaseUrl = '', signal?: AbortSignal): Promise<{
  previewUrl: string; openUrl: string;
}> {
  if (!path) throw new Error('No image path was provided.');
  // Web images are already URLs, not host filesystem paths for /api/files/preview.
  if (/^https?:\/\//i.test(path)) return {previewUrl:path, openUrl:path};
  const data = await loadArtifactPreview(path, apiBaseUrl, signal);
  if (String(data?.type || '').toLowerCase() !== 'image' || !data?.imgResult) {
    throw new Error('No image was returned for this file.');
  }
  const previewUrl = String(data.thumbnailUrl || data.imgResult || '');
  if (!previewUrl) throw new Error('No image was returned for this file.');
  return {previewUrl, openUrl:data.downloadUrl || previewUrl};
}
