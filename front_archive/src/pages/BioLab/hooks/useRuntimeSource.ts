import { useCallback, useEffect, useRef, useState } from 'react';
import type { MutableRefObject } from 'react';

const TERMINAL_RUN_STATES = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED']);

const isRunInFlight = (runId: number | null, runState: string | null): boolean => {
  const normalized = String(runState || '').toUpperCase();
  return Number(runId || 0) > 0 && (normalized === '' || !TERMINAL_RUN_STATES.has(normalized));
};

type RuntimeSourceParams = {
  apiBaseUrl: string;
  currentFolder: string;
  currentRunId: number | null;
  currentRunState: string | null;
  currentRunIdRef: MutableRefObject<number | null>;
  currentRunStateRef: MutableRefObject<string | null>;
  lastRunIdRef: MutableRefObject<number | null>;
  workflowEventCursorRef: MutableRefObject<number>;
  scheduleRuntimeSync: (runId: number, opts?: { fetchArtifacts?: boolean; delayMs?: number }) => void;
  applyWorkflowEventDelta: (eventObj: any) => void;
  loadFiles: () => void;
  fetchRunArtifacts: (runId: number, silent?: boolean) => Promise<boolean>;
  setRunArtifacts: (items: any[]) => void;
};

export const useRuntimeSource = (params: RuntimeSourceParams) => {
  const {
    apiBaseUrl,
    currentFolder,
    currentRunId,
    currentRunState,
    currentRunIdRef,
    currentRunStateRef,
    lastRunIdRef,
    workflowEventCursorRef,
    scheduleRuntimeSync,
    applyWorkflowEventDelta,
    loadFiles,
    setRunArtifacts,
  } = params;

  const workflowEventSourceRef = useRef<EventSource | null>(null);
  const workflowEventReconnectTimerRef = useRef<number | null>(null);
  const workflowEventStreamAliveRef = useRef<boolean>(false);
  const scheduleRuntimeSyncRef = useRef(scheduleRuntimeSync);
  const applyWorkflowEventDeltaRef = useRef(applyWorkflowEventDelta);
  const loadFilesRef = useRef(loadFiles);
  const [workflowEventStreamAlive, setWorkflowEventStreamAlive] = useState(false);

  useEffect(() => {
    scheduleRuntimeSyncRef.current = scheduleRuntimeSync;
    applyWorkflowEventDeltaRef.current = applyWorkflowEventDelta;
    loadFilesRef.current = loadFiles;
  }, [applyWorkflowEventDelta, loadFiles, scheduleRuntimeSync]);

  const setWorkflowAlive = useCallback((alive: boolean) => {
    if (workflowEventStreamAliveRef.current === alive) return;
    workflowEventStreamAliveRef.current = alive;
    setWorkflowEventStreamAlive(alive);
  }, []);

  const clearRuntimeSources = useCallback(() => {
    if (workflowEventSourceRef.current) {
      workflowEventSourceRef.current.close();
      workflowEventSourceRef.current = null;
    }
    if (workflowEventReconnectTimerRef.current) {
      window.clearTimeout(workflowEventReconnectTimerRef.current);
      workflowEventReconnectTimerRef.current = null;
    }
    setWorkflowAlive(false);
    workflowEventCursorRef.current = 0;
    currentRunIdRef.current = null;
    currentRunStateRef.current = null;
  }, [currentRunIdRef, currentRunStateRef, setWorkflowAlive, workflowEventCursorRef]);

  useEffect(() => {
    currentRunStateRef.current = currentRunState;
  }, [currentRunState, currentRunStateRef]);

  useEffect(() => {
    currentRunIdRef.current = currentRunId;
    if (lastRunIdRef.current !== currentRunId) {
      workflowEventCursorRef.current = 0;
      lastRunIdRef.current = currentRunId;
    }
  }, [currentRunId, currentRunIdRef, lastRunIdRef, workflowEventCursorRef]);

  useEffect(() => {
    if (!currentFolder || !currentRunId) {
      setWorkflowAlive(false);
      if (workflowEventSourceRef.current) {
        workflowEventSourceRef.current.close();
        workflowEventSourceRef.current = null;
      }
      if (workflowEventReconnectTimerRef.current) {
        window.clearTimeout(workflowEventReconnectTimerRef.current);
        workflowEventReconnectTimerRef.current = null;
      }
      return;
    }

    let disposed = false;
    const runId = currentRunId;

    const closeStream = () => {
      if (workflowEventSourceRef.current) {
        workflowEventSourceRef.current.close();
        workflowEventSourceRef.current = null;
      }
    };

    const connect = () => {
      if (disposed) return;
      closeStream();
      const streamUrl = `${apiBaseUrl}/api/workflows/runs/${runId}/events/stream?after_id=${workflowEventCursorRef.current}`;
      const stream = new EventSource(streamUrl);
      workflowEventSourceRef.current = stream;

      stream.onmessage = (event) => {
        if (disposed) return;
        try {
          const payload = JSON.parse(event.data || '{}');
          const payloadType = String(payload?.type || '').toLowerCase();

          if (payloadType === 'connected') {
            setWorkflowAlive(true);
            scheduleRuntimeSyncRef.current(runId, { fetchArtifacts: false, delayMs: 80 });
            return;
          }

          if (payloadType === 'heartbeat') {
            const afterId = Number(payload?.after_id);
            if (Number.isFinite(afterId) && afterId > workflowEventCursorRef.current) {
              workflowEventCursorRef.current = afterId;
            }
            setWorkflowAlive(true);
            return;
          }

          if (payloadType === 'event' && payload?.event) {
            const evt = payload.event;
            const evtId = Number(evt?.id);
            if (Number.isFinite(evtId) && evtId > workflowEventCursorRef.current) {
              workflowEventCursorRef.current = evtId;
            }
            applyWorkflowEventDeltaRef.current(evt);
            const eventType = String(evt?.event_type || '').toUpperCase();
            if (eventType === 'NODE_SUCCEEDED') {
              loadFilesRef.current();
            }
            scheduleRuntimeSyncRef.current(runId, { fetchArtifacts: true, delayMs: 180 });
            return;
          }

          if (payloadType === 'error') {
            setWorkflowAlive(false);
          }
        } catch (err) {
          console.warn('Workflow events stream parse error', err);
        }
      };

      stream.onerror = () => {
        if (disposed) return;
        setWorkflowAlive(false);
        closeStream();
        if (!workflowEventReconnectTimerRef.current) {
          workflowEventReconnectTimerRef.current = window.setTimeout(() => {
            workflowEventReconnectTimerRef.current = null;
            connect();
          }, 1500);
        }
      };
    };

    // A hidden browser tab may throttle reconnect timers and EventSource
    // delivery. Reconnect and catch up immediately when the user returns so
    // the runtime view never depends on the tab having stayed foregrounded.
    const recoverOnVisible = () => {
      if (disposed || document.visibilityState !== 'visible') return;
      if (workflowEventReconnectTimerRef.current) {
        window.clearTimeout(workflowEventReconnectTimerRef.current);
        workflowEventReconnectTimerRef.current = null;
      }
      closeStream();
      scheduleRuntimeSyncRef.current(runId, { fetchArtifacts: true, delayMs: 0 });
      connect();
    };

    connect();
    document.addEventListener('visibilitychange', recoverOnVisible);
    window.addEventListener('focus', recoverOnVisible);
    return () => {
      disposed = true;
      document.removeEventListener('visibilitychange', recoverOnVisible);
      window.removeEventListener('focus', recoverOnVisible);
      setWorkflowAlive(false);
      closeStream();
      if (workflowEventReconnectTimerRef.current) {
        window.clearTimeout(workflowEventReconnectTimerRef.current);
        workflowEventReconnectTimerRef.current = null;
      }
    };
  }, [
    apiBaseUrl,
    currentFolder,
    currentRunId,
    setWorkflowAlive,
    workflowEventCursorRef,
  ]);

  useEffect(() => {
    if (!currentFolder || !currentRunId) {
      setRunArtifacts([]);
      return;
    }
    const inFlight = isRunInFlight(currentRunId, currentRunState);
    const runId = currentRunId;
    scheduleRuntimeSyncRef.current(runId, { fetchArtifacts: true, delayMs: 100 });
    // Completed runs only need one catch-up sync. Keeping a permanent graph +
    // artifacts poll on terminal runs made idle BioLab pages hammer the backend
    // and could surface transient "network connection" toasts.
    if (!inFlight || workflowEventStreamAlive) {
      return;
    }
    const intervalMs = 5000;
    const timer = window.setInterval(() => {
      scheduleRuntimeSyncRef.current(runId, { fetchArtifacts: true, delayMs: 100 });
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [
    currentFolder,
    currentRunId,
    currentRunState,
    setRunArtifacts,
    workflowEventStreamAlive,
  ]);

  return {
    workflowEventSourceRef,
    workflowEventReconnectTimerRef,
    workflowEventCursorRef,
    workflowEventStreamAliveRef,
    workflowEventStreamAlive,
    setWorkflowEventStreamAlive: setWorkflowAlive,
    clearRuntimeSources,
  };
};
