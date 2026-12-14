export interface TaskSourceRef {
  producer_action_id?: string | null;
  producer_execution_run_id?: string | null;
}

export interface TaskSourceRun {
  execution_run_id: string;
  plan_version?: number;
  version?: number;
  attempt_no?: number;
  started_at?: string;
  source_action_id?: string;
  execution_intent?: string;
  base_execution_run_id?: string;
  input_refs?: TaskSourceRef[];
  dependencies?: string[];
}

export interface TaskGraphBaseline {
  dependencies: string[];
  plan_version?: number;
  execution_run_id?: string | null;
  basis?: string;
}

export interface TaskSourceNode {
  id: string;
  action_id?: string;
  dependencies?: string[];
  input_refs?: TaskSourceRef[];
  execution_run_id?: string;
  execution_intent?: string;
  base_execution_run_id?: string;
  run_history?: TaskSourceRun[];
  graph_baseline?: TaskGraphBaseline | null;
  merged_into_action_id?: string;
}

const inputSources = (source: { input_refs?: TaskSourceRef[]; dependencies?: string[] }) =>
  // An explicit empty input_refs list wins over stale resolver dependencies.
  Array.isArray(source.input_refs)
    ? source.input_refs.map((ref) => ref.producer_action_id || '')
    : source.dependencies || [];

function baselineSources(node: TaskSourceNode): string[] {
  if (node.graph_baseline) return node.graph_baseline.dependencies;
  // Compatibility with old projections: only the earliest trusted receipt, not
  // all previous versions or another task's imported/merged execution history.
  const first = [...(node.run_history || [])]
    .filter((run) => !run.source_action_id || run.source_action_id === (node.action_id || node.id))
    .sort((a, b) => (a.plan_version || a.version || 1) - (b.plan_version || b.version || 1)
      || (a.attempt_no || 1) - (b.attempt_no || 1)
      || (a.started_at || '').localeCompare(b.started_at || ''))[0];
  return first ? inputSources(first) : [];
}

/** One index per plan, never shared across projects. For display only. */
export function createTaskSourceResolver(allNodes: TaskSourceNode[]) {
  const byId = new Map(allNodes.map((item) => [item.id, item]));
  const roots = new Map<string, string>();
  const canonicalId = (id: string) => {
    if (roots.has(id)) return roots.get(id)!;
    if (!byId.get(id)?.merged_into_action_id) return id;
    const seen = new Set<string>();
    while (byId.get(id)?.merged_into_action_id) {
      if (roots.has(id)) {
        id = roots.get(id)!;
        break;
      }
      if (seen.has(id)) {
        // A corrupt cycle has no single root. Retain the old first-repeat
        // behavior for each entry point instead of merging unrelated cards.
        let inCycle = false;
        for (const member of seen) {
          if (member === id) inCycle = true;
          roots.set(member, inCycle ? member : id);
        }
        return id;
      }
      seen.add(id);
      id = byId.get(id)!.merged_into_action_id!;
    }
    for (const member of seen) roots.set(member, id);
    return id;
  };
  const merged = new Map<string, TaskSourceNode[]>();
  for (const item of allNodes) {
    const root = canonicalId(item.id);
    if (root === item.id) continue;
    if (!merged.has(root)) merged.set(root, []);
    merged.get(root)!.push(item);
  }
  return (node: TaskSourceNode, selectedRun?: TaskSourceRun | null): string[] => {
    const sources = new Set<string>();
    const add = (ids: string[]) => {
      for (const id of ids) if (id) sources.add(canonicalId(id));
    };
    add(baselineSources(node));
    add(inputSources(selectedRun || node));
    for (const member of merged.get(node.id) || []) {
      add(baselineSources(member));
      add(inputSources(member));
    }
    sources.delete(node.id);
    return Array.from(sources);
  };
}
