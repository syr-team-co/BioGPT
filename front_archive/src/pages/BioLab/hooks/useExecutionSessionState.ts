import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction, MutableRefObject } from 'react';
import type { ExecutionSessionDetails, ExecutionSessionSummary, WorkerScopeRef } from '../BioLabTypes';
import { executionSessionWorkerIdentity } from '../WorkerChatStateUtils';
import { SessionReads } from '../SessionReads';
import { receiptCursor } from '../ReceiptCursor';
import {
  mergeExecutionSessionSnapshots,
  normalizeExecutionSessionDetails,
  normalizeExecutionSessionSummary,
} from '../BioLabRuntimeUtils';

interface UseExecutionSessionStateOptions {
  apiBaseUrl: string;
  currentFolder: string;
  toWorkerScopeRef: (workerLike: any) => WorkerScopeRef | null;
  setResolvedWorkerDbId: (workerLike: any, workerId: number) => void;
  onScopeMigrated?: (sourceScopeKey: string, targetRef: WorkerScopeRef) => void;
}

interface UseExecutionSessionStateResult {
  workerExecutionSessions: Record<string, ExecutionSessionSummary | null>;
  workerExecutionSessionDetails: Record<string, ExecutionSessionDetails | null>;
  workerExecutionSessionsRef: MutableRefObject<Record<string, ExecutionSessionSummary | null>>;
  workerExecutionSessionDetailsRef: MutableRefObject<Record<string, ExecutionSessionDetails | null>>;
  setWorkerExecutionSessions: Dispatch<SetStateAction<Record<string, ExecutionSessionSummary | null>>>;
  setWorkerExecutionSessionDetails: Dispatch<SetStateAction<Record<string, ExecutionSessionDetails | null>>>;
  resetExecutionSessionState: () => void;
  applyWorkerExecutionSession: (workerLike: any, rawSummary: any) => void;
  applyWorkerExecutionSessionDetails: (workerLike: any, rawDetails: any) => void;
  fetchWorkerExecutionSessionDetails: (workerLike: any, actionId?: string) => Promise<any>;
}

export function useExecutionSessionState({
  apiBaseUrl,
  currentFolder,
  toWorkerScopeRef,
  setResolvedWorkerDbId,
  onScopeMigrated,
}: UseExecutionSessionStateOptions): UseExecutionSessionStateResult {
  const [workerExecutionSessions, setWorkerExecutionSessions] = useState<Record<string, ExecutionSessionSummary | null>>({});
  const [workerExecutionSessionDetails, setWorkerExecutionSessionDetails] = useState<Record<string, ExecutionSessionDetails | null>>({});
  const [reads] = useState(() => new SessionReads());
  useEffect(() => () => reads.cancel(), [reads, currentFolder]);
  const workerExecutionSessionsRef = useRef<Record<string, ExecutionSessionSummary | null>>({});
  const workerExecutionSessionDetailsRef = useRef<Record<string, ExecutionSessionDetails | null>>({});

  useEffect(() => {
    workerExecutionSessionsRef.current = workerExecutionSessions;
  }, [workerExecutionSessions]);

  useEffect(() => {
    workerExecutionSessionDetailsRef.current = workerExecutionSessionDetails;
  }, [workerExecutionSessionDetails]);

  const resetExecutionSessionState = useCallback(() => {
    setWorkerExecutionSessions({});
    setWorkerExecutionSessionDetails({});
    reads.cancel();
  }, [reads]);

  const resolveExecutionSessionWorkerRef = useCallback((workerLike: any, rawSession?: any): WorkerScopeRef | null => {
    return executionSessionWorkerIdentity(workerLike, rawSession) || toWorkerScopeRef(workerLike);
  }, [toWorkerScopeRef]);

  const migrateExecutionSessionScope = useCallback((
    sourceScopeKey: string | null | undefined,
    targetRef: WorkerScopeRef,
    nextSummary?: ExecutionSessionSummary | null,
    nextDetails?: ExecutionSessionDetails | null,
  ) => {
    const safeSourceScopeKey = String(sourceScopeKey || '').trim();
    const targetScopeKey = String(targetRef?.scopeKey || '').trim();
    if (!targetScopeKey) return;

    if (targetRef.workerId && targetRef.workerId > 0) {
      setResolvedWorkerDbId({
        scopeKey: targetScopeKey,
        workerType: targetRef.workerType,
        workerId: targetRef.workerId,
        rosterEntryId: targetRef.rosterEntryId,
      }, targetRef.workerId);
    }

    setWorkerExecutionSessions((prev) => {
      let baseSummary = prev[targetScopeKey] ?? null;
      if (safeSourceScopeKey && safeSourceScopeKey !== targetScopeKey && prev[safeSourceScopeKey]) {
        baseSummary = mergeExecutionSessionSnapshots(baseSummary, prev[safeSourceScopeKey]!);
      }
      if (nextSummary) {
        baseSummary = mergeExecutionSessionSnapshots(baseSummary, nextSummary);
      }
      const next = { ...prev };
      if (safeSourceScopeKey && safeSourceScopeKey !== targetScopeKey) {
        delete next[safeSourceScopeKey];
      }
      if (baseSummary) {
        next[targetScopeKey] = baseSummary;
      } else if (!nextSummary && !next[targetScopeKey]) {
        return prev;
      }
      return next;
    });

    setWorkerExecutionSessionDetails((prev) => {
      let baseDetails = prev[targetScopeKey] ?? null;
      if (safeSourceScopeKey && safeSourceScopeKey !== targetScopeKey && prev[safeSourceScopeKey]) {
        baseDetails = mergeExecutionSessionSnapshots(baseDetails, prev[safeSourceScopeKey]!);
      }
      if (nextDetails) {
        baseDetails = mergeExecutionSessionSnapshots(baseDetails, nextDetails);
      }
      const next = { ...prev };
      if (safeSourceScopeKey && safeSourceScopeKey !== targetScopeKey) {
        delete next[safeSourceScopeKey];
      }
      if (baseDetails) {
        next[targetScopeKey] = baseDetails;
      }
      return next;
    });

    if (safeSourceScopeKey && safeSourceScopeKey !== targetScopeKey) {
      onScopeMigrated?.(safeSourceScopeKey, targetRef);
    }
  }, [onScopeMigrated, setResolvedWorkerDbId]);

  const applyWorkerExecutionSession = useCallback((workerLike: any, rawSummary: any) => {
    const normalized = normalizeExecutionSessionSummary(rawSummary);
    if (!normalized) return;
    const workerRef = resolveExecutionSessionWorkerRef(workerLike, normalized);
    if (!workerRef?.scopeKey) return;
    const sourceScopeKey = String(workerLike?.sourceScopeKey || workerLike?.scopeKey || '').trim();
    migrateExecutionSessionScope(sourceScopeKey, workerRef, normalized, undefined);
  }, [migrateExecutionSessionScope, resolveExecutionSessionWorkerRef]);

  const applyWorkerExecutionSessionDetails = useCallback((workerLike: any, rawDetails: any) => {
    const normalized = normalizeExecutionSessionDetails(rawDetails);
    if (!normalized) return;
    const workerRef = resolveExecutionSessionWorkerRef(workerLike, normalized);
    if (!workerRef?.scopeKey) return;
    const sourceScopeKey = String(workerLike?.sourceScopeKey || workerLike?.scopeKey || '').trim();
    // Details extends Summary — pass it as both so the summary map stays consistent
    const asSummary: ExecutionSessionSummary = normalized;
    migrateExecutionSessionScope(sourceScopeKey, workerRef, asSummary, normalized);
  }, [migrateExecutionSessionScope, resolveExecutionSessionWorkerRef]);

  const fetchWorkerExecutionSessionDetails = useCallback(async (workerLike: any, actionId = '') => {
    const workerRef = toWorkerScopeRef(workerLike);
    if (!workerRef?.scopeKey || !currentFolder) return null;
    const sessionId = actionId && workerRef.executionSessionId;
    return reads.request(workerRef.scopeKey, JSON.stringify([currentFolder, sessionId, actionId]), async signal => {
      const params = new URLSearchParams({
        folder: currentFolder,
        worker_type: workerRef.workerType,
      });
      const cursor = receiptCursor(workerExecutionSessionDetailsRef.current[workerRef.scopeKey], sessionId || '', actionId);
      if (cursor) Object.entries(cursor.params).forEach(([k, v]) => params.set(k, v));
      if (actionId) {
        params.set('view', 'selected');
        params.set('action_id', actionId);
        if (sessionId) params.set('execution_session_id', sessionId);
      }
      if (workerRef.workerName) params.set('worker_name', workerRef.workerName);
      if (workerRef.rosterEntryId) params.set('roster_entry_id', workerRef.rosterEntryId);
      if (workerRef.workerId && workerRef.workerId > 0) params.set('worker_id', String(workerRef.workerId));
      const controller = new AbortController();
      const cancel = () => controller.abort();
      signal.addEventListener('abort', cancel, { once: true });
      const timeout = window.setTimeout(() => controller.abort(), 20000);
      try {
        const res = await fetch(`${apiBaseUrl}/api/worker/execution-session/actions?${params.toString()}`, { signal: controller.signal });
        signal.throwIfAborted();
        if (!res.ok) {
          if (res.status === 404) {
            setWorkerExecutionSessions((prev) => {
              const next = { ...prev };
              delete next[workerRef.scopeKey];
              return next;
            });
            setWorkerExecutionSessionDetails((prev) => {
              const next = { ...prev };
              delete next[workerRef.scopeKey];
              return next;
            });
            return null;
          }
          throw new Error(`Failed to load Action Session (${res.status}).`);
        }
        const json = await res.json();
        signal.throwIfAborted();
        if (Number(json?.code || 0) !== 200) {
          throw new Error(String(json?.msg || 'Failed to load Action Session.'));
        }
        const data = json?.data || null;
        if (data?.execution_session) {
          cursor?.restore(data.execution_session);
          applyWorkerExecutionSessionDetails({
            sourceScopeKey: workerRef.scopeKey,
            workerType: workerRef.workerType,
            workerId: Number(data?.worker_id || workerRef.workerId || 0) || undefined,
            rosterEntryId: String(data?.roster_entry_id || workerRef.rosterEntryId || '').trim() || undefined,
            workerName: String(data?.worker_name || workerRef.workerName || '').trim() || undefined,
          }, data.execution_session);
        }
        return data;
      } finally {
        window.clearTimeout(timeout);
        signal.removeEventListener('abort', cancel);
      }
    });
  }, [apiBaseUrl, applyWorkerExecutionSessionDetails, currentFolder, reads, toWorkerScopeRef]);

  return {
    workerExecutionSessions,
    workerExecutionSessionDetails,
    workerExecutionSessionsRef,
    workerExecutionSessionDetailsRef,
    setWorkerExecutionSessions,
    setWorkerExecutionSessionDetails,
    resetExecutionSessionState,
    applyWorkerExecutionSession,
    applyWorkerExecutionSessionDetails,
    fetchWorkerExecutionSessionDetails,
  };
}
