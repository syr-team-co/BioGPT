import React, { useCallback, useRef } from 'react';
import type { MutableRefObject } from 'react';
import { authoritativeActionNodeStatus } from '../TaskLifecycleUtils';

type PlanSyncParams = {
  currentFolder: string;
  apiBaseUrl: string;
  setCurrentPlan: (updater: any) => void;
  setCurrentRunId: (id: number | null) => void;
  setCurrentRunState: (state: string | null) => void;
  setHybridNodeStates: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  setRunArtifacts: (items: any[]) => void;
  setNodeStatuses: (updater: any) => void;
  currentRunIdRef: MutableRefObject<number | null>;
  currentRunStateRef: MutableRefObject<string | null>;
  scheduleRuntimeSync: (runId: number, opts?: { fetchArtifacts?: boolean; delayMs?: number }) => void;
  fetchHybridGraphByRunId: (runId: number) => Promise<boolean>;
  fetchRunArtifacts: (runId: number, silent?: boolean) => Promise<boolean>;
};

export const usePlanSync = (params: PlanSyncParams) => {
  const {
    apiBaseUrl,
    setCurrentPlan,
    setCurrentRunId,
    setCurrentRunState,
    setHybridNodeStates,
    setRunArtifacts,
    setNodeStatuses,
    currentRunIdRef,
    currentRunStateRef,
    scheduleRuntimeSync,
    fetchHybridGraphByRunId,
    fetchRunArtifacts,
  } = params;

  const planRefreshTimerRef = useRef<number | null>(null);
  const active = useRef({ folder: params.currentFolder, project: '', revision: -1 });
  if (active.current.folder !== params.currentFolder) {
    active.current = { folder: params.currentFolder, project: '', revision: -1 };
  }

  const isTerminalRunState = useCallback((state?: string | null): boolean => {
    const normalized = String(state || '').toUpperCase();
    return normalized === 'SUCCEEDED' || normalized === 'FAILED' || normalized === 'CANCELLED';
  }, []);

  const isRunInFlight = useCallback((runId?: number | null, state?: string | null): boolean => {
    const id = Number(runId || 0);
    if (!Number.isFinite(id) || id <= 0) return false;
    const normalized = String(state || '').toUpperCase();
    if (!normalized) return true;
    return !isTerminalRunState(normalized);
  }, [isTerminalRunState]);

  const shouldUseRuntimeOnlySource = useCallback((): boolean => {
    return isRunInFlight(currentRunIdRef.current, currentRunStateRef.current);
  }, [currentRunIdRef, currentRunStateRef, isRunInFlight]);

  const syncStatusesFromPlan = useCallback((planData: any) => {
    if (planData?.projection === 'canvas' && planData.authority === 'mapcore') {
      const state = active.current;
      if (state.project === planData.project_id && state.revision > planData.map_revision) return false;
      state.project = planData.project_id;
      state.revision = planData.map_revision;
    }
    const newStatuses: Record<string, any> = {};
    const sessionActionIds = new Set<string>();
    // The backend plan endpoint reconciles persisted RUNNING nodes against the
    // dispatch registry/execution session before returning them. Restore active
    // states as well as terminal states so tab/page remounts reattach to the
    // existing background task instead of making it look runnable again.
    const authoritativeStatuses = new Set([
      'proposed',
      'accepted',
      'blocked',
      'running',
      'queued',
      'waiting approval',
      'waiting_approval',
      'success',
      'error',
      'cancelled',
      'failed',
    ]);
    if (Array.isArray(planData?.nodes)) {
      planData.nodes.forEach((node: any) => {
        const actionStatus = authoritativeActionNodeStatus(node);
        if (actionStatus !== undefined) sessionActionIds.add(node.id);
        const s = actionStatus ?? String(node?.status || '').toLowerCase();
        if (s && authoritativeStatuses.has(s)) {
          newStatuses[node.id] = s;
        }
      });
    }
    if (Object.keys(newStatuses).length > 0) {
      setNodeStatuses((prev: any) => ({ ...prev, ...newStatuses }));
      // Also clear any stale RUNNING/QUEUED in hybridNodeStates for nodes that
      // are now terminal.
      // hybridNodeStates has higher priority in mergedNodeStatuses, so without this the card
      // stays stuck showing "running" even after plan.json confirms the task is done.
      const terminalStatuses = new Set(['success', 'error', 'cancelled', 'failed']);
      setHybridNodeStates((prev) => {
        const next = { ...prev };
        let changed = false;
        Object.entries(newStatuses).forEach(([nodeId, status]) => {
          if (sessionActionIds.has(nodeId) && nodeId in next) {
            delete next[nodeId];
            changed = true;
            return;
          }
          if (!terminalStatuses.has(String(status))) return;
          if (next[nodeId] === 'RUNNING' || next[nodeId] === 'QUEUED') {
            delete next[nodeId];
            changed = true;
          }
        });
        return changed ? next : prev;
      });
    }
  }, [setNodeStatuses, setHybridNodeStates]);

  const fetchLatestHybridGraph = useCallback(async (folder: string): Promise<boolean> => {
    if (!folder) return false;
    try {
      const latestRes = await fetch(`${apiBaseUrl}/api/workflows/runs/latest?project_path=${encodeURIComponent(folder)}`);
      const latestData = await latestRes.json();
      if (latestData.code !== 200 || !latestData.data?.run_id) {
        setCurrentRunId(null);
        setCurrentRunState(null);
        setHybridNodeStates({});
        setRunArtifacts([]);
        return false;
      }

      const runId = Number(latestData.data.run_id);
      if (!Number.isFinite(runId)) {
        setCurrentRunId(null);
        setCurrentRunState(null);
        setHybridNodeStates({});
        setRunArtifacts([]);
        return false;
      }
      setCurrentRunId(runId);
      setCurrentRunState(latestData.data?.state || null);
      const graphOk = await fetchHybridGraphByRunId(runId);
      if (graphOk) {
        await fetchRunArtifacts(runId);
        return true;
      }
      return false;
    } catch (e) {
      console.warn('Hybrid graph fetch failed', e);
      return false;
    }
  }, [
    apiBaseUrl,
    fetchHybridGraphByRunId,
    fetchRunArtifacts,
    setCurrentRunId,
    setCurrentRunState,
    setHybridNodeStates,
    setRunArtifacts,
  ]);

  const refreshPlanAndHybrid = useCallback(async (folder: string) => {
    if (!folder) return;
    const activeRunId = Number(currentRunIdRef.current || 0);
    // Always fetch the latest plan so task cards/team roster stay up-to-date after project-flow updates.
    // WorkerCenter roster-only imports may legitimately have team_roster before any task nodes exist,
    // so do not require nodes.length > 0 before accepting the persisted plan.
    try {
      const scope = active.current;
      const planRes = await fetch(`${apiBaseUrl}/api/biolab/project-flow/plan?folder=${encodeURIComponent(folder)}&view=canvas`);
      const planData = await planRes.json();
      if (scope !== active.current || scope.folder !== folder) return;
      const latestPlan = planData?.data;
      const hasPlanNodes = Array.isArray(latestPlan?.nodes) && latestPlan.nodes.length > 0;
      const hasTeamRoster = Array.isArray(latestPlan?.team_roster) && latestPlan.team_roster.length > 0;
      const hasPersistedPlan = planData.code === 200 && latestPlan && (Array.isArray(latestPlan.nodes) || hasTeamRoster);
      if (hasPersistedPlan && latestPlan.authority === 'mapcore') {
        if (syncStatusesFromPlan(latestPlan) !== false) setCurrentPlan(latestPlan);
        return;
      }
      if (hasPersistedPlan) {
        setCurrentPlan(latestPlan);
      }
      if (shouldUseRuntimeOnlySource() && Number.isFinite(activeRunId) && activeRunId > 0) {
        scheduleRuntimeSync(activeRunId, { fetchArtifacts: true, delayMs: 80 });
      } else {
        // Fill from plan.json first so nodes from previous runs keep their status.
        // fetchLatestHybridGraph then overrides with live run state where available.
        if (hasPlanNodes) {
          syncStatusesFromPlan(latestPlan);
        }
        await fetchLatestHybridGraph(folder);
      }
    } catch (e) {
      console.warn('refreshPlanAndHybrid failed', e);
    }
  }, [
    apiBaseUrl,
    currentRunIdRef,
    fetchLatestHybridGraph,
    scheduleRuntimeSync,
    setCurrentPlan,
    shouldUseRuntimeOnlySource,
    syncStatusesFromPlan,
  ]);

  const schedulePlanRuntimeRefresh = useCallback((folder: string, delayMs: number = 180) => {
    if (!folder) return;
    if (planRefreshTimerRef.current) return;
    planRefreshTimerRef.current = window.setTimeout(() => {
      planRefreshTimerRef.current = null;
      const activeRunId = currentRunIdRef.current;
      if (activeRunId && Number(activeRunId) > 0) {
        scheduleRuntimeSync(Number(activeRunId), { fetchArtifacts: true, delayMs: 80 });
        return;
      }
      refreshPlanAndHybrid(folder);
    }, delayMs);
  }, [currentRunIdRef, refreshPlanAndHybrid, scheduleRuntimeSync]);

  const clearPlanRefreshTimer = useCallback(() => {
    if (planRefreshTimerRef.current) {
      window.clearTimeout(planRefreshTimerRef.current);
      planRefreshTimerRef.current = null;
    }
  }, []);

  return {
    planRefreshTimerRef,
    isTerminalRunState,
    isRunInFlight,
    shouldUseRuntimeOnlySource,
    syncStatusesFromPlan,
    fetchLatestHybridGraph,
    refreshPlanAndHybrid,
    schedulePlanRuntimeRefresh,
    clearPlanRefreshTimer,
  };
};
