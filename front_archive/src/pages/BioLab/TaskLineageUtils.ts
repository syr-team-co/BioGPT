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

/** Fixed v1 baseline + this version's inputs. Display only, never scheduling. */
export function taskDisplaySources(node: TaskSourceNode, allNodes: TaskSourceNode[], selectedRun?: TaskSourceRun | null): string[] {
  const byId = new Map(allNodes.map((item) => [item.id, item]));
  const canonicalId = (id: string) => {
    const seen = new Set<string>();
    while (byId.get(id)?.merged_into_action_id && !seen.has(id)) {
      seen.add(id);
      id = byId.get(id)!.merged_into_action_id!;
    }
    return id;
  };
  const members = [node, ...allNodes.filter((item) => item.id !== node.id && canonicalId(item.id) === node.id)];
  const canonicalSources = (ids: string[]) => [...new Set(ids.filter(Boolean).map(canonicalId))].filter((id) => id !== node.id);
  return canonicalSources(members.flatMap((item) => [
    ...baselineSources(item),
    ...inputSources(item.id === node.id && selectedRun ? selectedRun : item),
  ]));
}
