import { useEffect, useRef } from 'react';
import type { ExecutionSessionAction, ExecutionSessionDetails, ExecutionSessionSummary, WorkerScopeRef } from '../BioLabTypes';
import type { MutableRefObject } from 'react';
import { shouldRefreshExecutionDetails } from '../ExecutionSessionPollingPolicy';

interface UseExecutionSessionPollingOptions {
  currentFolder: string;
  terminalCollapsed: boolean;
  consoleWorkerRef: WorkerScopeRef | null;
  selectedAction?: ExecutionSessionAction | null;
  workerExecutionSessionsRef: MutableRefObject<Record<string, ExecutionSessionSummary | null>>;
  workerExecutionSessionDetailsRef: MutableRefObject<Record<string, ExecutionSessionDetails | null>>;
  fetchWorkerExecutionSessionDetails: (workerLike: any, actionId?: string) => Promise<any>;
}

export function useExecutionSessionPolling(options: UseExecutionSessionPollingOptions): void {
  const latest = useRef(options);
  latest.current = options;
  const scope = options.consoleWorkerRef?.scopeKey || '';
  // Only Details owns this read. A different task/run under the SAME Specialist
  // must fetch once, even when paused/completed or the Session still says idle.
  useEffect(() => {
    if (!options.currentFolder || options.terminalCollapsed || !scope) return;
    let stopped = false;
    let inFlight = false;
    const tick = async (force = false) => {
      if (stopped || inFlight || document.visibilityState === 'hidden') return;
      const current = latest.current;
      if (current.consoleWorkerRef?.scopeKey !== scope) return;
      const summary = current.workerExecutionSessionsRef.current[scope];
      const details = current.workerExecutionSessionDetailsRef.current[scope];
      if (!force && !shouldRefreshExecutionDetails(current.selectedAction, summary, details)) return;
      inFlight = true;
      try { await current.fetchWorkerExecutionSessionDetails(current.consoleWorkerRef, current.selectedAction?.action_id); }
      catch { /* Keep the last snapshot; retry on the bounded timer. */ }
      finally { inFlight = false; }
    };
    void tick(true);
    const timer = window.setInterval(() => void tick(), 4000);
    const recover = () => { void tick(true); };
    document.addEventListener('visibilitychange', recover);
    window.addEventListener('focus', recover);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', recover);
      window.removeEventListener('focus', recover);
    };
  }, [options.currentFolder, options.terminalCollapsed, scope, options.consoleWorkerRef?.executionSessionId,
    options.selectedAction?.action_id, options.selectedAction?.execution_run_id,
    options.selectedAction?.status, options.selectedAction?.pause_state]);
}
