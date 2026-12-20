import type { StrategyPlan, WorkerProfile } from './BioLabTypes';

export type SearchHit =
  | { kind: 'Task'; id: string; title: string; detail: string }
  | { kind: 'Specialist'; worker: WorkerProfile; title: string; detail: string }
  | { kind: 'Figure' | 'File'; title: string; detail: string };

export function findOnCanvas(plan: StrategyPlan | null | undefined, text: string): SearchHit[] {
  const query = text.toLowerCase().trim();
  if (!plan) return [];
  const workers: SearchHit[] = (plan.team_roster || []).flatMap(worker => {
    const title = worker.worker_name || worker.worker_type;
    if (!title || ![title, worker.worker_type].join(' ').toLowerCase().includes(query)) return [];
    return [{ kind: 'Specialist' as const, worker, title, detail: 'Open chat · ' + worker.worker_type }];
  });
  const tasks: SearchHit[] = plan.nodes.slice().reverse().flatMap(node => {
    const title = [node.task_no, node.task_title || node.label || node.id].filter(Boolean).join(' · ');
    const detail = [node.selected_worker_name || node.worker_type, node.action_status || node.status]
      .filter(Boolean).join(' · ');
    if (![title, detail, node.execution_summary, node.instruction, ...(node.inputs || []), ...(node.expected_outputs || [])]
      .join(' ').toLowerCase().includes(query)) return [];
    return [{ kind: 'Task' as const, id: node.id, title, detail }];
  });
  return [...workers.slice(0, 6), ...tasks.slice(0, 25)];
}
