import type { Edge } from 'reactflow';

export type TaskLink = { id: string; source: string; target: string };
export type TaskLinkDirection = 'input' | 'output';

/** Check endpoints, not an edge ID or a previous selection's styling. */
export function taskLinkDirection(
  link: Pick<TaskLink, 'source' | 'target'>,
  selectedId?: string | null,
): TaskLinkDirection | undefined {
  if (!selectedId || link.source === link.target) return undefined;
  if (link.target === selectedId) return 'input';
  if (link.source === selectedId) return 'output';
  return undefined;
}

/** Direct, already-recorded map links only; never infer dependencies from prose. */
export function taskDependencyFocus(links: TaskLink[], selectedId: string | null) {
  const inputs = new Set<string>();
  const outputs = new Set<string>();
  const directions = new Map<string, TaskLinkDirection>();
  if (selectedId) for (const link of links) {
    const direction = taskLinkDirection(link, selectedId);
    if (direction === 'input') {
      inputs.add(link.source);
      directions.set(link.id, 'input');
    } else if (direction === 'output') {
      outputs.add(link.target);
      directions.set(link.id, 'output');
    }
  }
  return { inputs, outputs, directions };
}

export const TASK_LINK_COLORS = { input: '#2563eb', output: '#0d9488' } as const;

/** Ordinary links by default; navigation is exclusively a selected-card overlay. */
export function taskDependencyEdges(edges: Edge[], selectedId: string | null): Edge[] {
  const isPlain = (edge: Edge) => edge.type === 'smoothstep' && edge.animated === false
    && !edge.zIndex && !edge.data?.direction && !edge.data?.focusedTaskId;
  if (!selectedId && edges.every(isPlain)) return edges;
  return edges.map(edge => {
    const direction = taskLinkDirection(edge, selectedId);
    // Preserve stable React Flow props on unrelated branches.
    if (!direction && isPlain(edge)) return edge;
    const { direction: _oldDirection, focusedTaskId: _oldFocus, ...data } = edge.data || {};
    if (!direction) return { ...edge, type: 'smoothstep', animated: false, zIndex: 0, data };
    return { ...edge, type: 'taskDependency', animated: false, zIndex: 5,
      data: { ...data, direction, focusedTaskId: selectedId },
      ariaLabel: `${edge.ariaLabel || ''} · ${direction === 'input' ? 'Input source' : 'Uses this output'}`,
      style: { ...edge.style, stroke: TASK_LINK_COLORS[direction], opacity: 1 },
    };
  });
}

/** Keep navigation signs legible and evenly spaced at every canvas zoom. */
export function taskLinkMotion(pathLength: number, zoom: number) {
  const safeZoom = Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
  const screenLength = Math.max(1, Number.isFinite(pathLength) ? pathLength * safeZoom : 1);
  const count = Math.min(512, Math.max(1, Math.floor(screenLength / 5)));
  return {
    scale: 2 / safeZoom,
    count,
    pulseDuration: 1.4,
    pulseDelay: screenLength / count / 80,
  };
}

/** A bright band travels towards increasing path-sample indices, without moving signs. */
export function taskLinkOpacity(elapsedSeconds: number, index: number, motion: ReturnType<typeof taskLinkMotion>) {
  const duration = motion.pulseDuration;
  const time = elapsedSeconds + duration * 0.35 - index * motion.pulseDelay;
  const phase = ((time % duration) + duration) % duration / duration;
  const strength = phase <= 0.12 || phase >= 0.64 ? 0
    : phase < 0.28 ? (phase - 0.12) / 0.16
    : phase <= 0.44 ? 1 : (0.64 - phase) / 0.2;
  return 0.06 + 0.94 * strength;
}
