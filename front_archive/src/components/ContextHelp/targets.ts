import { tips } from './catalog';

export type HelpTarget = { node: Element; key: string };
const mark = '[data-bio-help]';
const fallback = [
  ['.biolab-root .react-flow__edge-interaction', 'canvas.connection'],
  ['.biolab-root .react-flow__minimap', 'canvas.overview'],
] as const;

// Resolve an actual control, not its SVG icon, label or react-flow wrapper.
// Only authored IDs are eligible. Never use names, chat text or field values as help.
export function targetFor(target: EventTarget | null): HelpTarget | undefined {
  if (!(target instanceof Element)) return;
  const node = target.closest(mark);
  const parent = target.closest('[role="tab"], [role="menuitem"]');
  const source = node || parent?.querySelector(mark);
  const key = source?.getAttribute('data-bio-help');
  if (source && key && Object.hasOwnProperty.call(tips, key)) {
    return { key, node: parent?.contains(source) ? parent : source };
  }
  const checkbox = target.closest('.file-dir-tree .ant-tree-checkbox');
  if (checkbox) return { node: checkbox, key: 'files.directory' };
  if (target instanceof SVGElement) {
    for (const [selector, id] of fallback) {
      const hit = target.closest(selector);
      if (hit) return { node: hit, key: id };
    }
  }
}

export function isVisible(node: Element) {
  if (!node.isConnected || node.closest('[hidden], [inert], .ant-tabs-tabpane-hidden')) return false;
  const r = node.getBoundingClientRect();
  return (r.width > 0 || r.height > 0) && r.bottom > 0 && r.right > 0 &&
    r.left < window.innerWidth && r.top < window.innerHeight && getComputedStyle(node).visibility === 'visible';
}

export function helpPosition(anchor: Pick<DOMRect, 'top' | 'right' | 'bottom' | 'left'>,
  width: number, height: number, viewportWidth: number, viewportHeight: number) {
  const pad = 10;
  const fit = (x: number, length: number, limit: number) => Math.max(pad, Math.min(x, limit - length - pad));
  const left = fit((anchor.left + anchor.right - width) / 2, width, viewportWidth);
  if (anchor.bottom + height + 2 * pad <= viewportHeight) return { left, top: anchor.bottom + pad };
  if (anchor.top >= height + 2 * pad) return { left, top: anchor.top - height - pad };
  const top = fit((anchor.top + anchor.bottom - height) / 2, height, viewportHeight);
  return { top, left: fit(anchor.right + width + 2 * pad <= viewportWidth
    ? anchor.right + pad : anchor.left - width - pad, width, viewportWidth) };
}

export const tipsKey = 'biogpt.help.tips.v1';
export function tipsEnabled() {
  try { return localStorage.getItem(tipsKey) !== 'off'; } catch { return true; }
}
export function savePreference(enabled: boolean) {
  try { localStorage.setItem(tipsKey, enabled ? 'on' : 'off'); } catch { /* Tab-only preference. */ }
}
