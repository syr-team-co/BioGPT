import { useCallback, useState } from 'react';
import { message } from 'antd';
import type { WorkerScopeRef } from '../BioLabTypes';

interface UseExecutionSessionActionsOptions {
  toWorkerScopeRef: (workerLike: any) => WorkerScopeRef | null;
  fetchWorkerExecutionSessionDetails: (workerLike: any, actionId?: string) => Promise<any>;
  onSessionMissing?: (scopeKey: string) => void;
}

interface UseExecutionSessionActionsResult {
  workerSessionActionLoading: Record<string, string>;
  resetExecutionSessionActionState: () => void;
  refreshWorkerExecutionSession: (
    workerLike: any,
    options?: { silent?: boolean; actionId?: string },
  ) => Promise<any>;
}

const getErrorMessage = (err: unknown): string => {
  if (err instanceof Error && err.message) return err.message;
  if (typeof err === 'string' && err.trim()) return err;
  return 'Failed to refresh Action Session.';
};

export function useExecutionSessionActions({
  toWorkerScopeRef,
  fetchWorkerExecutionSessionDetails,
  onSessionMissing,
}: UseExecutionSessionActionsOptions): UseExecutionSessionActionsResult {
  const [workerSessionActionLoading, setWorkerSessionActionLoading] = useState<Record<string, string>>({});

  const resetExecutionSessionActionState = useCallback(() => {
    setWorkerSessionActionLoading({});
  }, []);

  const refreshWorkerExecutionSession = useCallback(async (
    workerLike: any,
    options?: { silent?: boolean; actionId?: string },
  ) => {
    const workerRef = toWorkerScopeRef(workerLike);
    if (!workerRef?.scopeKey) return null;
    const scopeKey = workerRef.scopeKey;
    setWorkerSessionActionLoading((prev) => ({ ...prev, [scopeKey]: 'refresh' }));
    try {
      const data = await fetchWorkerExecutionSessionDetails(workerRef, options?.actionId);
      if (!data) {
        onSessionMissing?.(scopeKey);
        if (!options?.silent) message.info('This Specialist has no Action Session yet.');
        return null;
      }
      if (!options?.silent) message.success('Action Session refreshed.');
      return data;
    } catch (err: unknown) {
      if (err instanceof Error && err.name === 'AbortError') return null;
      if (!options?.silent) message.error(getErrorMessage(err));
      return null;
    } finally {
      setWorkerSessionActionLoading((prev) => {
        const next = { ...prev };
        delete next[scopeKey];
        return next;
      });
    }
  }, [fetchWorkerExecutionSessionDetails, onSessionMissing, toWorkerScopeRef]);

  return {
    workerSessionActionLoading,
    resetExecutionSessionActionState,
    refreshWorkerExecutionSession,
  };
}
