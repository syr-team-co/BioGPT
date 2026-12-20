import type { ArtifactPreviewData } from './BioLabTypes';

/** Shared by task/file drawers and chat thumbnails, including same-origin deployments. */
export async function loadArtifactPreview(path: string, apiBaseUrl = '', signal?: AbortSignal): Promise<ArtifactPreviewData> {
  const base = apiBaseUrl.replace(/\/+$/, '');
  const response = await fetch(`${base}/api/files/preview?path=${encodeURIComponent(path)}`, {signal});
  const payload = await response.json().catch((error) => {
    if (signal?.aborted) throw error;
    return null;
  });
  if (!response.ok || (payload?.code !== undefined && Number(payload.code) !== 200)) {
    const status = !response.ok ? `HTTP ${response.status}` : `code ${payload.code}`;
    const reason = String(payload?.msg || payload?.message || '').trim().slice(0, 500);
    throw new Error(`Preview request failed (${status}).${reason ? ` ${reason}` : ''}`);
  }
  const data = payload?.data ?? payload;
  if (!data || typeof data !== 'object' || !data.type) throw new Error('The server returned no usable file preview.');
  const fileUrl = (value: unknown) => {
    const url = String(value || '').trim();
    return url.startsWith('/') && !url.startsWith('//') ? `${base}${url}` : url;
  };
  return {...data, previewUrl:fileUrl(data.previewUrl), imgResult:fileUrl(data.imgResult),
    ...(data.thumbnailUrl ? {thumbnailUrl:fileUrl(data.thumbnailUrl)} : {}), downloadUrl:fileUrl(data.downloadUrl)};
}

/** Aborting alone is insufficient: a completed/uncancellable old request may still settle. */
export class PreviewRequestGate {
  private active: AbortController | null = null;
  begin(): AbortController {
    this.cancel();
    this.active = new AbortController();
    return this.active;
  }
  isCurrent(controller: AbortController): boolean {
    return this.active === controller && !controller.signal.aborted;
  }
  cancel(): void {
    this.active?.abort();
    this.active = null;
  }
}

/** Native PDF viewer defaults: give the document the width, not the thumbnail pane. */
export function pdfDocumentPreviewUrl(url: string): string {
  if (!url) return url;
  const hashIndex = url.indexOf('#');
  const base = hashIndex < 0 ? url : url.slice(0, hashIndex);
  const params = new URLSearchParams(hashIndex < 0 ? '' : url.slice(hashIndex + 1));
  // A saved numeric zoom would override FitH. Preserve page/destination and the
  // original query string, but let the page follow the available panel width.
  params.delete('zoom');
  params.set('navpanes', '0');
  params.set('pagemode', 'none');
  params.set('toolbar', '1');
  params.set('view', 'FitH');
  return `${base}#${params.toString()}`;
}
