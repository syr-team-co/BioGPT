import type { Node, NodeChange } from 'reactflow';

export type TaskPositions = Record<string, { x: number; y: number }>;

/**
 * Dagre inserts intermediate vertices for links that span many ranks. A shared
 * input reused down a long pipeline can turn a few hundred links into tens of
 * thousands of layout vertices. Bound that cost using a linear pass before
 * invoking Dagre. This is display geometry only; never change the task graph.
 */
export function layoutTaskGraph(
  ids: string[], edges: { source: string; target: string }[],
  width: number, height: number, normalLayout: () => TaskPositions,
): TaskPositions {
  const index = new Map(ids.map((id, i) => [id, i]));
  const children = ids.map(() => [] as number[]);
  const incoming = new Uint32Array(ids.length);
  const rank = new Uint32Array(ids.length);
  for (const { source, target } of edges) {
    const from = index.get(source), to = index.get(target);
    if (from === undefined || to === undefined) continue;
    children[from].push(to);
    incoming[to]++;
  }
  const queue: number[] = [];
  incoming.forEach((count, i) => { if (!count) queue.push(i); });
  for (let cursor = 0; cursor < queue.length; cursor++) {
    const source = queue[cursor];
    for (const target of children[source]) {
      rank[target] = Math.max(rank[target], rank[source] + 1);
      incoming[target]--;
      if (!incoming[target]) queue.push(target);
    }
  }

  const cyclic = queue.length !== ids.length;
  let spans = 0;
  let columns = 0;
  for (const i of queue) {
    columns = Math.max(columns, rank[i] + 1);
    for (const target of children[i]) spans += rank[target] - rank[i];
  }
  if (ids.length < 400 && spans < 1200 && (!cyclic || ids.length < 64)) {
    return normalLayout();
  }

  // A cyclic historical projection must still display every card. Keep the
  // unresolved group in a separate grid, without inventing a dependency order.
  const unresolvedRows = Math.ceil(Math.sqrt(ids.length - queue.length));
  let unresolved = 0;
  const counts: number[] = [];
  const rows = new Uint32Array(ids.length);
  let tallest = 0;
  for (let i = 0; i < ids.length; i++) {
    if (incoming[i]) rank[i] = columns + Math.floor(unresolved++ / unresolvedRows);
    rows[i] = counts[rank[i]] || 0;
    counts[rank[i]] = rows[i] + 1;
    tallest = Math.max(tallest, counts[rank[i]]);
  }
  const positions: TaskPositions = Object.create(null);
  ids.forEach((id, i) => {
    positions[id] = {
      x: 24 + rank[i] * (width + 80),
      y: 24 + (rows[i] + (tallest - counts[rank[i]]) / 2) * (height + 24),
    };
  });
  return positions;
}

/** Keep just the last geometry for one mounted canvas. Never cache card data. */
export function createTaskLayoutCache() {
  let previous: { key: string; positions: TaskPositions } | undefined;
  return (ids: string[], edges: { source: string; target: string }[], density: string,
    compute: () => TaskPositions) => {
    const key = JSON.stringify([density, ids, edges.map(e => [e.source, e.target])]);
    if (previous?.key !== key) previous = { key, positions: compute() };
    return previous.positions;
  };
}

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
