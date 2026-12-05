import type { Node, NodeChange } from 'reactflow';

export type TaskPositions = Record<string, { x: number; y: number }>;

/** Record movement immediately, not just mouse-up: polling can arrive mid-drag. */
export function rememberTaskPositions(positions: TaskPositions, changes: NodeChange[]) {
  for (const change of changes) {
    if (change.type === 'position' && change.position && change.dragging !== undefined) {
      positions[change.id] = { ...change.position };
    }
  }
}

export function refreshTaskNodes(previous: Node[], next: Node[], positions: TaskPositions): Node[] {
  const byId = new Map(previous.map(node => [node.id, node]));
  return next.map(node => {
    const old = byId.get(node.id);
    return {
      ...old,
      ...node,
      position: positions[node.id] ?? (old?.dragging ? old.position : node.position),
      dragging: old?.dragging,
      selected: old?.selected,
    };
  });
}
