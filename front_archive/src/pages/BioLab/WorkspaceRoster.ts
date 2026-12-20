import type { StrategyPlan } from './BioLabTypes';

export const chatDraftKey = (folder?: string, scope?: string, revision?: string) =>
  JSON.stringify([folder, scope, revision]);

// Team and the canvas composer must resolve the same bound project Specialist,
// even when an older project only has bindings on its tasks.
export function workspaceRoster(plan: (StrategyPlan & { worker_model?: string }) | null, getWorkerName: (type: string) => string) {
  const normalizeWorkerKey = (workerType?: string): string =>
    String(workerType || '').trim().toLowerCase().replace(/[\s._-]+/g, '');
  const toScopeKey = (item: any, fallbackType?: string) => {
    const rosterEntryId = String(item?.roster_entry_id || '').trim();
    if (rosterEntryId) return `roster:${rosterEntryId}`;
    const workerId = Number(item?.worker_id || 0);
    if (Number.isFinite(workerId) && workerId > 0) return `worker:${workerId}`;
    const safeType = String(item?.worker_type || fallbackType || '').trim().toLowerCase().replace(/[\s._-]+/g, '');
    return safeType ? `type:${safeType}` : '';
  };

  const resolveRosterWorkerId = (item: any): number => {
    const explicitWorkerId = Number(item?.worker_id || 0);
    if (Number.isFinite(explicitWorkerId) && explicitWorkerId > 0) return explicitWorkerId;

    const rosterEntryId = String(item?.roster_entry_id || '').trim();
    const nodes = Array.isArray(plan?.nodes) ? plan.nodes : [];
    if (rosterEntryId) {
      const matchedNode = nodes.find((node: any) =>
        String(node?.selected_roster_entry_id || '').trim() === rosterEntryId &&
        Number(node?.selected_worker_id || 0) > 0,
      );
      const matchedWorkerId = Number(matchedNode?.selected_worker_id || 0);
      if (Number.isFinite(matchedWorkerId) && matchedWorkerId > 0) return matchedWorkerId;
      // A different slot with the same capability is not the requested Specialist.
      if (plan?.authority === 'mapcore') return 0;
    }

    const workerType = normalizeWorkerKey(item?.worker_type || '');
    if (!workerType) return 0;
    const workerIds = new Set<number>();
    nodes.forEach((node: any) => {
      if (normalizeWorkerKey(node?.worker_type || '') !== workerType) return;
      const nodeWorkerId = Number(node?.selected_worker_id || 0);
      if (Number.isFinite(nodeWorkerId) && nodeWorkerId > 0) workerIds.add(nodeWorkerId);
    });
    return workerIds.size === 1 ? Array.from(workerIds)[0] : 0;
  };

  if (!plan) return [];
  // Modern projects may retain old cards after removing the last team member.
  if (plan.authority === 'mapcore' && plan.team_roster?.length === 0) return [];
  if (Array.isArray(plan.team_roster) && plan.team_roster.length > 0) {
    // Dedup: same worker_id → keep first occurrence; unbound → dedup by worker_type.
    // Some Project Flow updates bind task nodes before team_roster is refreshed; in that case
    // reconcile the roster slot from selected_roster_entry_id/selected_worker_id so it
    // no longer appears as a stale Pending Worker Slot.
    const seenWorkerIds = new Set<number>();
    const seenPendingTypes = new Set<string>();
    const result: any[] = [];
    plan.team_roster.forEach((item: any, index: number) => {
      const resolvedWorkerId = resolveRosterWorkerId(item);
      const normalizedItem = {
        ...(item || {}),
        ...(resolvedWorkerId > 0 ? { worker_id: resolvedWorkerId } : {}),
        model: String(item?.model || plan?.worker_model || '').trim() || undefined,
      };
      const wid = Number(normalizedItem?.worker_id || 0);
      const wtype = String(normalizedItem?.worker_type || '').trim().toLowerCase();
      if (wid > 0) {
        if (seenWorkerIds.has(wid)) return;
        seenWorkerIds.add(wid);
      } else {
        if (wtype && seenPendingTypes.has(wtype)) return;
        if (wtype) seenPendingTypes.add(wtype);
      }
      result.push({
        ...normalizedItem,
        __key: toScopeKey(normalizedItem) || `${normalizedItem?.worker_type || 'worker'}_${index}`,
      });
    });
    return result;
  }

  const workerSet = new Map<string, any>();
  (plan.nodes || []).forEach((node: any) => {
    const workerType = String(node?.worker_type || '').trim();
    if (!workerType) return;
    const selectedWorkerId = Number(node?.selected_worker_id || 0);
    const key = selectedWorkerId > 0 ? 'worker:' + selectedWorkerId : 'type:' + normalizeWorkerKey(workerType);
    const previous = workerSet.get(key) || {};
    workerSet.set(key, {
      worker_type: workerType,
      worker_name: node.selected_worker_name || previous.worker_name || getWorkerName(workerType),
      roster_entry_id: node.selected_roster_entry_id || previous.roster_entry_id,
      model: String(node?.model || plan?.worker_model || previous?.model || '').trim() || undefined,
      ...(selectedWorkerId > 0 ? { worker_id: selectedWorkerId } : previous?.worker_id ? { worker_id: previous.worker_id } : {}),
    });
  });
  return Array.from(workerSet.values()).map((worker) => ({
    ...worker,
    __key: toScopeKey(worker, worker.worker_type) || worker.worker_type,
  }));
}
