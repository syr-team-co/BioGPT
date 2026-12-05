import { useCallback, useState } from 'react';
import type { MutableRefObject } from 'react';
import { message } from 'antd';

type WorkerMemorySnapshot = {
  workerId: number | null;
  packages: any[];
  experiencePack?: { filename?: string; content?: string };
  skillCards: any[];
  localSkills: any[];
  loading: boolean;
  loaded: boolean;
  error?: string;
};

export type WorkerIdentityRef = string | {
  scopeKey?: string;
  workerType?: string;
  workerId?: number | string | null;
  rosterEntryId?: string | null;
};

export const makeEmptyWorkerMemorySnapshot = (workerId: number | null = null): WorkerMemorySnapshot => ({
  workerId,
  packages: [],
  experiencePack: { filename: 'MEMORY.md', content: '' },
  skillCards: [],
  localSkills: [],
  loading: false,
  loaded: false,
  error: '',
});

export const useWorkerMemory = (params: {
  apiBaseUrl: string;
  currentPlan: any;
  graphWorkerIdMapRef: MutableRefObject<Record<string, number>>;
  workerDbIdMapRef: MutableRefObject<Record<string, number>>;
}) => {
  const { apiBaseUrl, currentPlan, graphWorkerIdMapRef, workerDbIdMapRef } = params;

  const [workerMemoryMap, setWorkerMemoryMap] = useState<Record<string, WorkerMemorySnapshot>>({});
  const [memoryDrawerWorkerKey, setMemoryDrawerWorkerKey] = useState<string | null>(null);
  const [memoryDrawerWorkerRef, setMemoryDrawerWorkerRef] = useState<WorkerIdentityRef | null>(null);

  const normalizeWorkerKey = useCallback((workerType?: string): string => (
    String(workerType || '').trim().toLowerCase().replace(/[\s._-]+/g, '')
  ), []);

  const getWorkerType = useCallback((workerRef?: WorkerIdentityRef | null): string => {
    if (typeof workerRef === 'string') return String(workerRef || '').trim();
    return String(workerRef?.workerType || '').trim();
  }, []);

  const getRosterEntryId = useCallback((workerRef?: WorkerIdentityRef | null): string => {
    if (!workerRef || typeof workerRef === 'string') return '';
    return String(workerRef?.rosterEntryId || '').trim();
  }, []);

  const buildWorkerScopeKey = useCallback((workerRef?: WorkerIdentityRef | null): string => {
    if (!workerRef) return '';
    if (typeof workerRef !== 'string') {
      const explicit = String(workerRef.scopeKey || '').trim();
      if (explicit) return explicit;
      const rosterEntryId = String(workerRef.rosterEntryId || '').trim();
      if (rosterEntryId) return `roster:${rosterEntryId}`;
      const workerId = Number(workerRef.workerId || 0);
      if (Number.isFinite(workerId) && workerId > 0) return `worker:${workerId}`;
    }
    const workerType = getWorkerType(workerRef);
    const workerKey = normalizeWorkerKey(workerType);
    return workerKey ? `type:${workerKey}` : '';
  }, [getWorkerType, normalizeWorkerKey]);

  const setResolvedWorkerDbId = useCallback((workerRef: WorkerIdentityRef, workerId: number) => {
    const scopeKey = buildWorkerScopeKey(workerRef);
    if (!scopeKey || !Number.isFinite(workerId) || workerId <= 0) return;
    workerDbIdMapRef.current[scopeKey] = workerId;
  }, [buildWorkerScopeKey, workerDbIdMapRef]);

  const resolveWorkerDbId = useCallback((workerRef: WorkerIdentityRef): number | null => {
    const scopeKey = buildWorkerScopeKey(workerRef);
    const workerType = getWorkerType(workerRef);
    const rosterEntryId = getRosterEntryId(workerRef);
    if (!scopeKey) return null;

    if (typeof workerRef !== 'string') {
      const explicitWorkerId = Number(workerRef?.workerId || 0);
      if (Number.isFinite(explicitWorkerId) && explicitWorkerId > 0) {
        setResolvedWorkerDbId(workerRef, explicitWorkerId);
        return explicitWorkerId;
      }
    }

    const cached = workerDbIdMapRef.current[scopeKey];
    if (typeof cached === 'number' && Number.isFinite(cached) && cached > 0) {
      return cached;
    }

    const planRosterRaw = currentPlan?.team_roster;
    const teamRoster = Array.isArray(planRosterRaw) ? planRosterRaw : [];
    const rosterMatches = teamRoster.filter((item: any) => {
      const entryId = String(item?.roster_entry_id || '').trim();
      if (rosterEntryId) return entryId === rosterEntryId;
      if (typeof workerRef !== 'string') {
        const explicitWorkerId = Number(workerRef?.workerId || 0);
        if (Number.isFinite(explicitWorkerId) && explicitWorkerId > 0) {
          return Number(item?.worker_id || 0) === explicitWorkerId;
        }
      }
      const rosterType = typeof item?.worker_type === 'string' ? item.worker_type : '';
      return normalizeWorkerKey(rosterType) === normalizeWorkerKey(workerType);
    });
    const rosterMatch =
      rosterEntryId ||
      (typeof workerRef !== 'string' && Number(workerRef?.workerId || 0) > 0)
        ? (rosterMatches[0] || null)
        : (rosterMatches.length === 1 ? rosterMatches[0] : null);
    const rosterWorkerId = Number(rosterMatch?.worker_id || 0);
    if (Number.isFinite(rosterWorkerId) && rosterWorkerId > 0) {
      setResolvedWorkerDbId(
        {
          scopeKey,
          workerType,
          rosterEntryId: rosterEntryId || String(rosterMatch?.roster_entry_id || '').trim(),
          workerId: rosterWorkerId,
        },
        rosterWorkerId,
      );
      return rosterWorkerId;
    }

    const snapshot = workerMemoryMap[scopeKey];
    const snapshotWorkerId = Number(snapshot?.workerId || 0);
    if (Number.isFinite(snapshotWorkerId) && snapshotWorkerId > 0) {
      setResolvedWorkerDbId(workerRef, snapshotWorkerId);
      return snapshotWorkerId;
    }

    const graphWorkerId = Number(graphWorkerIdMapRef.current[scopeKey] || 0);
    if (Number.isFinite(graphWorkerId) && graphWorkerId > 0) {
      setResolvedWorkerDbId(workerRef, graphWorkerId);
      return graphWorkerId;
    }
    return null;
  }, [
    buildWorkerScopeKey,
    currentPlan,
    getRosterEntryId,
    getWorkerType,
    graphWorkerIdMapRef,
    normalizeWorkerKey,
    setResolvedWorkerDbId,
    workerDbIdMapRef,
    workerMemoryMap,
  ]);

  const fetchWorkerMemory = useCallback(async (workerRef: WorkerIdentityRef, opts?: { force?: boolean }) => {
    const scopeKey = buildWorkerScopeKey(workerRef);
    const workerType = getWorkerType(workerRef);
    const workerId = resolveWorkerDbId(workerRef);
    const force = !!opts?.force;
    const existing = scopeKey ? workerMemoryMap[scopeKey] : undefined;
    if (
      !force &&
      existing?.loaded &&
      !existing?.loading &&
      existing?.workerId === workerId &&
      !existing?.error
    ) {
      return;
    }

    if (!scopeKey) return;

    if (!workerId) {
      setWorkerMemoryMap((prev) => ({
        ...prev,
        [scopeKey]: {
          ...(prev[scopeKey] || makeEmptyWorkerMemorySnapshot(null)),
          workerId: null,
          loaded: true,
          loading: false,
          error: `${workerType || 'Current Specialist'} does not have a usable Specialist ID yet. Run it once first.`,
        },
      }));
      return;
    }

    setWorkerMemoryMap((prev) => ({
      ...prev,
      [scopeKey]: {
        ...(prev[scopeKey] || makeEmptyWorkerMemorySnapshot(workerId)),
        workerId,
        loading: true,
        error: '',
      },
    }));

    try {
      const [pkgRes, packRes, skillCardsRes, skillsRes] = await Promise.all([
        fetch(`${apiBaseUrl}/api/worker/${workerId}/memory/packages?limit=100`),
        fetch(`${apiBaseUrl}/api/worker/${workerId}/memory/experience-pack`),
        fetch(`${apiBaseUrl}/api/worker/${workerId}/memory/skill-cards?limit=50`),
        fetch(`${apiBaseUrl}/api/worker/saved/${workerId}/skills`),
      ]);
      const [pkgData, packData, skillCardsData, skillsData] = await Promise.all([pkgRes.json(), packRes.json(), skillCardsRes.json(), skillsRes.json()]);

      const packages = pkgData?.code === 200 && Array.isArray(pkgData?.data) ? pkgData.data : [];
      const experiencePack = packData?.code === 200 && packData?.data ? packData.data : { filename: 'MEMORY.md', content: '' };
      const skillCards = skillCardsData?.code === 200 && Array.isArray(skillCardsData?.data) ? skillCardsData.data : [];
      const localSkills = skillsData?.code === 200 && Array.isArray(skillsData?.data) ? skillsData.data : [];
      const nextError = pkgData?.code === 200 && packData?.code === 200 && skillCardsData?.code === 200 && skillsData?.code === 200
        ? ''
        : 'Failed to load Specialist context.';

      setWorkerMemoryMap((prev) => ({
        ...prev,
        [scopeKey]: { workerId, packages, experiencePack, skillCards, localSkills, loading: false, loaded: true, error: nextError },
      }));
    } catch (e) {
      setWorkerMemoryMap((prev) => ({
        ...prev,
        [scopeKey]: {
          ...(prev[scopeKey] || makeEmptyWorkerMemorySnapshot(workerId)),
          workerId,
          loading: false,
          loaded: true,
          error: 'Network error while loading Specialist context.',
        },
      }));
    }
  }, [apiBaseUrl, buildWorkerScopeKey, getWorkerType, resolveWorkerDbId, workerMemoryMap]);

  const handleOpenWorkerMemory = useCallback(async (workerRef: WorkerIdentityRef) => {
    setMemoryDrawerWorkerKey(buildWorkerScopeKey(workerRef) || null);
    setMemoryDrawerWorkerRef(workerRef);
    await fetchWorkerMemory(workerRef, { force: true });
  }, [buildWorkerScopeKey, fetchWorkerMemory]);

  const handleCloseWorkerMemory = useCallback(() => {
    setMemoryDrawerWorkerKey(null);
    setMemoryDrawerWorkerRef(null);
  }, []);

  const handleRefreshWorkerMemory = useCallback(async (workerRef: WorkerIdentityRef) => {
    await fetchWorkerMemory(workerRef, { force: true });
  }, [fetchWorkerMemory]);

  const handleImportClawHubSkill = useCallback(async (
    workerRef: WorkerIdentityRef,
    payload: { input: string; tag?: string; version?: string; displayName?: string },
  ): Promise<boolean> => {
    const workerId = resolveWorkerDbId(workerRef);
    const input = String(payload?.input || '').trim();
    if (!workerId) {
      message.warning('This Specialist needs a saved Specialist ID before importing skills. Run it once first.');
      return false;
    }
    if (!input) {
      message.warning('Paste a ClawHub link, install command, prompt, or slug first.');
      return false;
    }
    try {
      const resp = await fetch(`${apiBaseUrl}/api/worker/saved/${workerId}/skills`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_type: 'clawhub',
          clawhub_ref: input,
          tag: String(payload?.tag || 'latest').trim() || 'latest',
          version: String(payload?.version || '').trim() || undefined,
          display_name: String(payload?.displayName || '').trim() || undefined,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data?.code !== 200) {
        message.error(data?.msg || 'Failed to import ClawHub skill.');
        return false;
      }
      const skillName = data?.data?.display_name || data?.data?.id || input;
      message.success(`Imported skill: ${skillName}`);
      await fetchWorkerMemory(workerRef, { force: true });
      return true;
    } catch (e) {
      message.error('Network error while importing ClawHub skill.');
      return false;
    }
  }, [apiBaseUrl, fetchWorkerMemory, resolveWorkerDbId]);

  const resetWorkerMemory = useCallback(() => {
    setWorkerMemoryMap({});
    setMemoryDrawerWorkerKey(null);
    setMemoryDrawerWorkerRef(null);
  }, []);

  return {
    normalizeWorkerKey,
    buildWorkerScopeKey,
    getWorkerType,
    setResolvedWorkerDbId,
    resolveWorkerDbId,
    workerMemoryMap,
    setWorkerMemoryMap,
    memoryDrawerWorkerKey,
    memoryDrawerWorkerRef,
    fetchWorkerMemory,
    handleOpenWorkerMemory,
    handleCloseWorkerMemory,
    handleRefreshWorkerMemory,
    handleImportClawHubSkill,
    resetWorkerMemory,
  };
};
