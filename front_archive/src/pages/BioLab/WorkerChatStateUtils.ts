import type { StrategyNode, WorkerProfile, WorkerScopeRef } from './BioLabTypes';

// Pending-only lifecycle text. It is not a saved assistant reply, tool result,
// or evidence that a card exists; terminal messages use actual response content.
export function specialistChatRunProgressText(run: {
  partialContent?: string; activityMessage?: string; activityStep?: number;
  startedAt?: string; status: string;
}, now = Date.now()): string {
  if (run.partialContent) return run.partialContent;
  const message = run.activityMessage
    || (run.status === 'queued' ? 'Queued for Specialist…' : 'Specialist is thinking…');
  const started = Date.parse(run.startedAt || '');
  const elapsed = Number.isFinite(started) ? Math.max(0, Math.floor((now - started) / 1000)) : null;
  return [run.activityStep ? `Round ${run.activityStep}` : '', message,
    elapsed !== null ? `${elapsed}s elapsed` : ''].filter(Boolean).join(' · ');
}

// Old Session payloads omit roster identity. Never downgrade a project-member
// scope to a library Worker scope merely because a read omitted that field.
export function executionSessionWorkerIdentity(worker: any, session: any = {}): WorkerScopeRef | null {
  const workerType = String(session.worker_type || worker?.worker_type || worker?.workerType || '').trim();
  const rosterEntryId = String(session.roster_entry_id || worker?.roster_entry_id || worker?.rosterEntryId || '').trim();
  const workerId = Number(session.worker_id || worker?.worker_id || worker?.workerId || 0) || undefined;
  const explicit = String(worker?.scopeKey || worker?.sourceScopeKey || '').trim();
  const scopeKey = rosterEntryId ? `roster:${rosterEntryId}` : explicit || (workerId ? `worker:${workerId}` : '');
  if (!workerType || !scopeKey) return null;
  return {
    scopeKey, workerType, workerId, rosterEntryId: rosterEntryId || undefined,
    workerName: String(session.worker_name || worker?.worker_name || worker?.workerName || '').trim() || undefined,
  };
}

// Click, polling and the Tool Calls panel must use the same structured identity.
// A saved session is authoritative even when the project has no roster, or the
// worker has since been added to the roster under a different membership.
export function taskWorkerIdentity(
  card: Pick<StrategyNode, 'worker_type' | 'selected_worker_id' | 'selected_worker_name' | 'selected_roster_entry_id' | 'execution_session_id'>,
  assigned?: Pick<WorkerProfile, 'worker_id' | 'worker_name' | 'worker_type' | 'roster_entry_id'> | null,
): WorkerScopeRef | null {
  const sessionId = card.execution_session_id?.trim();
  const fallback = sessionId ? null : assigned;
  const identity = executionSessionWorkerIdentity({
    workerType: card.worker_type || assigned?.worker_type,
    workerId: card.selected_worker_id || fallback?.worker_id,
    workerName: card.selected_worker_name || assigned?.worker_name,
    rosterEntryId: card.selected_roster_entry_id || fallback?.roster_entry_id,
  });
  if (!sessionId) return identity;
  return {
    ...(identity || { scopeKey: `session:${sessionId}`, workerType: card.worker_type }),
    executionSessionId: sessionId,
  };
}

export class ChatHistoryRequests {
  private pending = new Map<string, AbortController>();
  private loaded = new Map<string, number>();
  begin(key: string, force = false): AbortController | null {
    if (this.pending.has(key) || (!force && Date.now() - (this.loaded.get(key) || 0) < 30_000)) return null;
    const request = new AbortController();
    this.pending.set(key, request);
    return request;
  }
  isCurrent(key: string, request: AbortController) { return this.pending.get(key) === request; }
  finish(key: string, request: AbortController, succeeded: boolean) {
    if (!this.isCurrent(key, request)) return;
    this.pending.delete(key);
    if (succeeded) this.loaded.set(key, Date.now());
  }
  cancel(key: string) {
    this.pending.get(key)?.abort();
    this.pending.delete(key);
  }
  reset() {
    this.pending.forEach((request) => request.abort());
    this.pending.clear();
    this.loaded.clear();
  }
}

/** A failed turn can still have a verified explanation and durable receipts. */
export const specialistChatFailureText = (rawRun: any, error?: string): string => {
  const content = rawRun?.result?.content;
  return typeof content === 'string' && content.trim()
    ? content.trim()
    : `Specialist reply failed: ${error || 'Unknown error'}`;
};
