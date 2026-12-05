import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import { message } from 'antd';
import type { StrategyPlan, WorkerRecommendationEntry } from '../BioLabTypes';
import type { WorkerBindingDragState } from '../components/WorkerBindingModal';
import { readWorkerTeamResponse } from '../workerTeamResponse';

interface WorkerBindingRosterItem {
  roster_entry_id?: string;
  worker_type: string;
  worker_name?: string;
  persona_prompt?: string;
  worker_id?: number;
}

interface UseWorkerBindingOptions {
  currentFolder: string;
  currentPlan: StrategyPlan | null;
  currentRunId: number | null;
  apiBaseUrl: string;
  normalizeWorkerKey: (value: string) => string;
  buildWorkerScopeKey: (args: {
    workerType?: string;
    workerId?: number | null;
    rosterEntryId?: string | null;
    workerName?: string | null;
  }) => string;
  getWorkerDisplayName: (workerType: string) => string;
  setResolvedWorkerDbId: (workerLike: any, workerId: number) => void;
  setCurrentPlan: Dispatch<SetStateAction<StrategyPlan | null>>;
  refreshPlanAndHybrid: (folder: string) => Promise<any>;
}

export interface UseWorkerBindingResult {
  workerRecommendationLoading: boolean;
  workerRecommendations: WorkerRecommendationEntry[];
  workerBindingSelection: Record<string, number>;
  workerBindingModalOpen: boolean;
  workerBindingDrag: WorkerBindingDragState | null;
  workerBindingApplyLoading: boolean;
  showRecommendBanner: boolean;
  getWorkerBindingSelectionKey: (workerLike?: any) => string;
  setWorkerBindingModalOpen: Dispatch<SetStateAction<boolean>>;
  setWorkerBindingDrag: Dispatch<SetStateAction<WorkerBindingDragState | null>>;
  setShowRecommendBanner: Dispatch<SetStateAction<boolean>>;
  updateWorkerBindingSelection: (workerKey: string, workerId: number) => void;
  clearWorkerBindingSelection: (workerKey: string) => void;
  markWorkerBindingCreateFromTemplate: (workerKey: string) => void;
  resetWorkerBindingState: () => void;
  loadWorkerRecommendations: (planArg?: StrategyPlan | null, autoOpen?: boolean) => Promise<void>;
  handleOpenWorkerBindingModal: () => Promise<void>;
  handleApplyWorkerBindings: () => Promise<void>;
  handleAcceptRecommendation: (
    rosterEntryId: string,
    workerId: number,
    workerType: string,
    opts?: { createIfMissing?: boolean; workerName?: string; personaPrompt?: string },
  ) => Promise<void>;
  handleSkipRecommendation: (rosterEntryId: string, workerType?: string) => void;
}

const toPositiveWorkerId = (value: any): number => {
  const next = Number(value || 0);
  return Number.isFinite(next) && next > 0 ? next : 0;
};

const toTrimmedString = (value: any): string => String(value || '').trim();

export function useWorkerBinding({
  currentFolder,
  currentPlan,
  currentRunId,
  apiBaseUrl,
  normalizeWorkerKey,
  buildWorkerScopeKey,
  getWorkerDisplayName,
  setResolvedWorkerDbId,
  setCurrentPlan,
  refreshPlanAndHybrid,
}: UseWorkerBindingOptions): UseWorkerBindingResult {
  const [workerRecommendationLoading, setWorkerRecommendationLoading] = useState(false);
  const [workerRecommendations, setWorkerRecommendations] = useState<WorkerRecommendationEntry[]>([]);
  const [workerBindingSelection, setWorkerBindingSelection] = useState<Record<string, number>>({});
  const [workerBindingModalOpen, setWorkerBindingModalOpen] = useState(false);
  const [workerBindingDrag, setWorkerBindingDrag] = useState<WorkerBindingDragState | null>(null);
  const [workerBindingApplyLoading, setWorkerBindingApplyLoading] = useState(false);
  const [workerBindingAutoPromptedFolder, setWorkerBindingAutoPromptedFolder] = useState('');
  const [showRecommendBanner, setShowRecommendBanner] = useState(false);
  const loadRequestSeqRef = useRef(0);
  const applyRequestSeqRef = useRef(0);
  const currentPlanRef = useRef<typeof currentPlan>(currentPlan);
  currentPlanRef.current = currentPlan;
  const getWorkerDisplayNameRef = useRef(getWorkerDisplayName);
  getWorkerDisplayNameRef.current = getWorkerDisplayName;

  const getWorkerBindingSelectionKey = useCallback((workerLike?: any): string => {
    const rosterEntryId = toTrimmedString(workerLike?.roster_entry_id || workerLike?.rosterEntryId);
    if (rosterEntryId) return `roster:${rosterEntryId}`;

    const workerId = toPositiveWorkerId(workerLike?.worker_id || workerLike?.workerId);
    if (workerId > 0) return `worker:${workerId}`;

    const workerType = toTrimmedString(workerLike?.worker_type || workerLike?.workerType);
    return workerType ? `type:${normalizeWorkerKey(workerType)}` : '';
  }, [normalizeWorkerKey]);

  const applyResolvedWorker = useCallback((entry: WorkerRecommendationEntry, workerId: number) => {
    if (workerId <= 0) return;
    const rosterEntryId = toTrimmedString(entry?.roster_entry_id);
    setResolvedWorkerDbId({
      scopeKey: rosterEntryId
        ? buildWorkerScopeKey({ workerType: entry.worker_type, workerId, rosterEntryId })
        : buildWorkerScopeKey({ workerType: entry.worker_type, workerId }),
      workerType: entry.worker_type,
      workerId,
      rosterEntryId: rosterEntryId || undefined,
    }, workerId);
  }, [buildWorkerScopeKey, setResolvedWorkerDbId]);

  const resolveEntrySelection = useCallback((entry: WorkerRecommendationEntry, previousSelection: number): number => {
    const currentId = toPositiveWorkerId(entry?.current_worker_id);
    const recommendedId = toPositiveWorkerId(entry?.recommended_worker_id);
    const candidateIds = new Set(
      Array.isArray(entry?.candidates)
        ? entry.candidates
            .map((candidate) => toPositiveWorkerId(candidate?.id))
            .filter((candidateId) => candidateId > 0)
        : [],
    );

    if (previousSelection > 0) {
      if (candidateIds.has(previousSelection) || previousSelection === currentId || previousSelection === recommendedId) {
        return previousSelection;
      }
    }
    if (previousSelection === -1 && entry?.can_create_from_template) {
      return -1;
    }
    if (currentId > 0) return currentId;
    if (recommendedId > 0) return recommendedId;
    const firstCandidateId = Array.from(candidateIds)[0] || 0;
    if (firstCandidateId > 0) return firstCandidateId;
    if (entry?.can_create_from_template) return -1;
    return 0;
  }, []);

  const updateWorkerBindingSelection = useCallback((workerKey: string, workerId: number) => {
    if (!workerKey) return;
    setWorkerBindingSelection((prev) => ({ ...prev, [workerKey]: workerId }));
  }, []);

  const clearWorkerBindingSelection = useCallback((workerKey: string) => {
    if (!workerKey) return;
    setWorkerBindingSelection((prev) => {
      const next = { ...prev };
      delete next[workerKey];
      return next;
    });
  }, []);

  const markWorkerBindingCreateFromTemplate = useCallback((workerKey: string) => {
    if (!workerKey) return;
    updateWorkerBindingSelection(workerKey, -1);
  }, [updateWorkerBindingSelection]);

  const resetWorkerBindingState = useCallback(() => {
    setWorkerRecommendations([]);
    setWorkerBindingSelection({});
    setWorkerBindingModalOpen(false);
    setWorkerBindingApplyLoading(false);
    setWorkerRecommendationLoading(false);
    setWorkerBindingAutoPromptedFolder('');
    setWorkerBindingDrag(null);
    setShowRecommendBanner(false);
    loadRequestSeqRef.current += 1;
    applyRequestSeqRef.current += 1;
  }, []);

  const buildWorkerRosterForBinding = useCallback((planArg: StrategyPlan | null): WorkerBindingRosterItem[] => {
    if (!planArg) return [];

    // Preserve distinct roster entries. WorkerCenter can add multiple saved
    // workers with the same or similar worker_type, and collapsing by type makes
    // one worker appear to overwrite another in the binding UI.
    const nodes = Array.isArray(planArg.nodes) ? planArg.nodes : [];
    const resolveRosterWorkerId = (item: WorkerBindingRosterItem): number => {
      const explicitWorkerId = toPositiveWorkerId(item.worker_id);
      if (explicitWorkerId > 0) return explicitWorkerId;

      const rosterEntryId = toTrimmedString(item.roster_entry_id);
      if (rosterEntryId) {
        const matchedNode = nodes.find((node: any) =>
          toTrimmedString(node?.selected_roster_entry_id) === rosterEntryId &&
          toPositiveWorkerId(node?.selected_worker_id) > 0,
        );
        const matchedWorkerId = toPositiveWorkerId(matchedNode?.selected_worker_id);
        if (matchedWorkerId > 0) return matchedWorkerId;
      }

      const typeKey = normalizeWorkerKey(item.worker_type || '');
      if (!typeKey) return 0;
      const workerIds = new Set<number>();
      nodes.forEach((node: any) => {
        if (normalizeWorkerKey(node?.worker_type || '') !== typeKey) return;
        const nodeWorkerId = toPositiveWorkerId(node?.selected_worker_id);
        if (nodeWorkerId > 0) workerIds.add(nodeWorkerId);
      });
      return workerIds.size === 1 ? Array.from(workerIds)[0] : 0;
    };

    const byIdentity = new Map<string, WorkerBindingRosterItem>();
    const register = (item: WorkerBindingRosterItem) => {
      const workerType = toTrimmedString(item.worker_type);
      if (!workerType) return;
      const typeKey = normalizeWorkerKey(workerType);
      if (!typeKey) return;
      const rosterEntryId = toTrimmedString(item.roster_entry_id);
      const workerId = resolveRosterWorkerId(item);
      const identity = rosterEntryId || (workerId > 0 ? `worker:${workerId}` : `type:${typeKey}`);
      if (!identity) return;
      const existing = byIdentity.get(identity);
      byIdentity.set(identity, {
        ...(existing || {}),
        ...(rosterEntryId ? { roster_entry_id: rosterEntryId } : {}),
        worker_type: workerType,
        worker_name: toTrimmedString(item.worker_name) || existing?.worker_name || undefined,
        persona_prompt: toTrimmedString(item.persona_prompt) || existing?.persona_prompt || undefined,
        ...(workerId > 0 ? { worker_id: workerId } : existing?.worker_id ? { worker_id: existing.worker_id } : {}),
      });
    };

    const rosterRaw = Array.isArray(planArg.team_roster) ? planArg.team_roster : [];
    rosterRaw.forEach((item: any) => {
      register({
        roster_entry_id: item?.roster_entry_id,
        worker_type: item?.worker_type,
        worker_name: item?.worker_name,
        persona_prompt: item?.persona_prompt,
        worker_id: item?.worker_id,
      });
    });
    nodes.forEach((node: any) => {
      const workerType = toTrimmedString(node?.worker_type);
      if (!workerType) return;
      register({
        roster_entry_id: node?.selected_roster_entry_id,
        worker_type: workerType,
        worker_name: getWorkerDisplayNameRef.current(workerType),
        persona_prompt: `You are a helpful expert in ${workerType}.`,
        worker_id: node?.selected_worker_id,
      });
    });

    return Array.from(byIdentity.values());
  }, [normalizeWorkerKey]);

  const loadWorkerRecommendations = useCallback(async (planArg?: StrategyPlan | null, autoOpen: boolean = false) => {
    const activePlan = planArg || currentPlanRef.current;
    if (!currentFolder || !activePlan) return;

    const roster = buildWorkerRosterForBinding(activePlan);
    if (roster.length === 0) {
      setWorkerRecommendations([]);
      setWorkerBindingSelection({});
      if (autoOpen) setWorkerBindingModalOpen(false);
      return;
    }

    const requestId = ++loadRequestSeqRef.current;
    setWorkerRecommendationLoading(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/recommend`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          top_k: 5,
        }),
      });
      const data = await res.json();
      if (requestId !== loadRequestSeqRef.current) return;
      if (data?.code !== 200) {
        message.error(data?.msg || 'Failed to load Specialist recommendations.');
        return;
      }

      if (data?.data?.plan && Array.isArray(data.data.plan.nodes) && data.data.plan.nodes.length > 0) {
        setCurrentPlan(data.data.plan);
      }

      const recs: WorkerRecommendationEntry[] = Array.isArray(data?.data?.recommendations)
        ? data.data.recommendations
        : [];
      setWorkerRecommendations(recs);
      setWorkerBindingSelection((prev) => {
        const next: Record<string, number> = {};
        recs.forEach((entry) => {
          const key = getWorkerBindingSelectionKey({
            worker_type: entry?.worker_type,
            roster_entry_id: entry?.roster_entry_id,
            worker_id: entry?.current_worker_id || entry?.recommended_worker_id || entry?.candidates?.[0]?.id,
          });
          if (!key) return;
          const selected = resolveEntrySelection(entry, Number(prev[key] || 0));
          if (selected !== 0) {
            next[key] = selected;
          }
          if (selected > 0) {
            applyResolvedWorker(entry, selected);
          }
        });
        return next;
      });

      if (autoOpen) {
        const hasActionable = recs.some(
          (rec) => toPositiveWorkerId(rec.current_worker_id) <= 0 &&
            (toPositiveWorkerId(rec.recommended_worker_id) > 0 || !!rec.can_create_from_template),
        );
        setShowRecommendBanner(hasActionable);
      }
    } catch {
      if (requestId === loadRequestSeqRef.current) {
        message.error('Network error while loading Specialist recommendations.');
      }
    } finally {
      if (requestId === loadRequestSeqRef.current) {
        setWorkerRecommendationLoading(false);
      }
    }
  }, [
    apiBaseUrl,
    applyResolvedWorker,
    buildWorkerRosterForBinding,
    currentFolder,
    getWorkerBindingSelectionKey,
    resolveEntrySelection,
    setCurrentPlan,
  ]);

  const handleOpenWorkerBindingModal = useCallback(async () => {
    if (workerRecommendationLoading || workerBindingApplyLoading) return;
    setShowRecommendBanner(false);
    // Open immediately and let the modal render its loading state. Waiting for
    // /api/worker/recommend first makes the Change binding dropdown feel broken
    // whenever the backend is slow or building recommendations.
    setWorkerBindingModalOpen(true);
    await loadWorkerRecommendations(undefined, false);
  }, [loadWorkerRecommendations, workerBindingApplyLoading, workerRecommendationLoading]);

  const handleApplyWorkerBindings = useCallback(async () => {
    if (workerBindingApplyLoading) return;
    if (!currentFolder) {
      message.warning('Select a project folder first.');
      return;
    }
    if (workerRecommendations.length === 0) {
      message.warning('There are no Specialist recommendations to apply.');
      return;
    }

    const selections: Array<{
      roster_entry_id?: string;
      worker_type: string;
      worker_id: number;
      create_if_missing?: boolean;
      worker_name?: string;
      persona_prompt?: string;
    }> = [];

    workerRecommendations.forEach((entry) => {
      const workerType = toTrimmedString(entry?.worker_type);
      if (!workerType) return;

      const rosterEntryId = toTrimmedString(entry?.roster_entry_id);
      const key = getWorkerBindingSelectionKey({
        worker_type: workerType,
        roster_entry_id: rosterEntryId,
        worker_id: entry?.current_worker_id || entry?.recommended_worker_id || entry?.candidates?.[0]?.id,
      });
      const selectedWorkerId = toPositiveWorkerId(workerBindingSelection[key]);

      if (selectedWorkerId > 0) {
        selections.push({
          ...(rosterEntryId ? { roster_entry_id: rosterEntryId } : {}),
          worker_type: workerType,
          worker_id: selectedWorkerId,
        });
        return;
      }

      if (Number(workerBindingSelection[key] || 0) === -1 && entry?.can_create_from_template) {
        selections.push({
          ...(rosterEntryId ? { roster_entry_id: rosterEntryId } : {}),
          worker_type: workerType,
          worker_id: 0,
          create_if_missing: true,
          worker_name: toTrimmedString(entry?.plan_worker?.worker_name) || `Worker_${workerType}`,
          persona_prompt: toTrimmedString(entry?.plan_worker?.persona_prompt) || `You are a helpful expert in ${workerType}.`,
        });
      }
    });

    if (selections.length === 0) {
      message.warning('Select at least one Specialist binding.');
      return;
    }

    const requestId = ++applyRequestSeqRef.current;
    setWorkerBindingApplyLoading(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/bind_team`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          run_id: currentRunId || undefined,
          selections,
        }),
      });
      const data = await readWorkerTeamResponse(res);
      if (requestId !== applyRequestSeqRef.current) return;

      selections.forEach((item) => {
        const workerId = toPositiveWorkerId(item.worker_id);
        if (workerId > 0) {
          setResolvedWorkerDbId({
            scopeKey: buildWorkerScopeKey({
              workerType: item.worker_type,
              workerId,
              rosterEntryId: item?.roster_entry_id,
            }),
            workerType: item.worker_type,
            workerId,
            rosterEntryId: item?.roster_entry_id,
          }, workerId);
        }
      });

      if (data?.data?.plan && Array.isArray(data.data.plan.nodes) && data.data.plan.nodes.length > 0) {
        setCurrentPlan(data.data.plan);
      }

      setWorkerBindingModalOpen(false);
      setWorkerBindingDrag(null);

      const appliedCount = Number(data?.data?.applied || selections.length);
      const createdCount = Number(data?.data?.created_worker_count || 0);
      message.success(
        createdCount > 0
          ? `Applied ${appliedCount} worker bindings and created ${createdCount} workers.`
          : `Applied ${appliedCount} worker bindings.`,
      );
      await refreshPlanAndHybrid(currentFolder);
    } catch {
      if (requestId === applyRequestSeqRef.current) {
        message.error('Network error while applying Specialist bindings.');
      }
    } finally {
      if (requestId === applyRequestSeqRef.current) {
        setWorkerBindingApplyLoading(false);
      }
    }
  }, [
    apiBaseUrl,
    buildWorkerScopeKey,
    currentFolder,
    currentRunId,
    getWorkerBindingSelectionKey,
    refreshPlanAndHybrid,
    setCurrentPlan,
    setResolvedWorkerDbId,
    workerBindingApplyLoading,
    workerBindingSelection,
    workerRecommendations,
  ]);

  useEffect(() => {
    const plan = currentPlanRef.current;
    if (!currentFolder || !plan) return;
    if (workerBindingModalOpen || showRecommendBanner || workerRecommendationLoading || workerBindingApplyLoading) return;

    const roster = buildWorkerRosterForBinding(plan);
    if (roster.length === 0) return;

    const hasUnbound = roster.some((item) => toPositiveWorkerId(item?.worker_id) <= 0);
    if (!hasUnbound) return;

    const promptSignature = `${currentFolder}|${roster
      .map((item) => `${normalizeWorkerKey(item.worker_type)}:${toPositiveWorkerId(item?.worker_id)}`)
      .sort()
      .join(',')}`;
    if (workerBindingAutoPromptedFolder === promptSignature) return;

    setWorkerBindingAutoPromptedFolder(promptSignature);
    void loadWorkerRecommendations(undefined, true);
  }, [
    buildWorkerRosterForBinding,
    currentFolder,
    currentPlan,
    loadWorkerRecommendations,
    normalizeWorkerKey,
    showRecommendBanner,
    workerBindingApplyLoading,
    workerBindingAutoPromptedFolder,
    workerBindingModalOpen,
    workerRecommendationLoading,
  ]);

  const handleAcceptRecommendation = useCallback(async (
    rosterEntryId: string,
    workerId: number,
    workerType: string,
    opts?: { createIfMissing?: boolean; workerName?: string; personaPrompt?: string },
  ) => {
    if (!currentFolder || workerBindingApplyLoading) return;
    const normalizedWorkerId = toPositiveWorkerId(workerId);
    const shouldCreate = !!opts?.createIfMissing && normalizedWorkerId <= 0;
    if (!workerType || (!normalizedWorkerId && !shouldCreate)) {
      message.warning('No actionable Specialist recommendation is available.');
      return;
    }

    const requestId = ++applyRequestSeqRef.current;
    setWorkerBindingApplyLoading(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/bind_team`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_folder: currentFolder,
          run_id: currentRunId || undefined,
          selections: [{
            ...(rosterEntryId ? { roster_entry_id: rosterEntryId } : {}),
            worker_type: workerType,
            worker_id: normalizedWorkerId,
            ...(shouldCreate ? {
              create_if_missing: true,
              worker_name: toTrimmedString(opts?.workerName) || `Worker_${workerType}`,
              persona_prompt: toTrimmedString(opts?.personaPrompt) || `You are a helpful expert in ${workerType}.`,
            } : {}),
          }],
        }),
      });
      const data = await readWorkerTeamResponse(res);
      if (requestId !== applyRequestSeqRef.current) return;
      if (data?.data?.plan && Array.isArray(data.data.plan.nodes) && data.data.plan.nodes.length > 0) setCurrentPlan(data.data.plan);
      if (normalizedWorkerId > 0) {
        setResolvedWorkerDbId({
          scopeKey: buildWorkerScopeKey({
            workerType,
            workerId: normalizedWorkerId,
            rosterEntryId: rosterEntryId || undefined,
          }),
          workerType,
          workerId: normalizedWorkerId,
          rosterEntryId: rosterEntryId || undefined,
        }, normalizedWorkerId);
      }
      message.success(normalizedWorkerId > 0 ? `Specialist #${normalizedWorkerId} bound.` : 'Created and bound a new Specialist.');
      setWorkerRecommendations((prev) => {
        const next = prev.filter((r) => {
          if (rosterEntryId) return r.roster_entry_id !== rosterEntryId;
          return normalizeWorkerKey(r.worker_type) !== normalizeWorkerKey(workerType);
        });
        const stillHas = next.some(
          (rec) => toPositiveWorkerId(rec.current_worker_id) <= 0 &&
            (toPositiveWorkerId(rec.recommended_worker_id) > 0 || !!rec.can_create_from_template),
        );
        if (!stillHas) setShowRecommendBanner(false);
        return next;
      });
      await refreshPlanAndHybrid(currentFolder);
    } catch {
      if (requestId === applyRequestSeqRef.current) {
        message.error('Network error while binding Specialist.');
      }
    } finally {
      if (requestId === applyRequestSeqRef.current) {
        setWorkerBindingApplyLoading(false);
      }
    }
  }, [
    apiBaseUrl,
    buildWorkerScopeKey,
    currentFolder,
    currentRunId,
    normalizeWorkerKey,
    refreshPlanAndHybrid,
    setCurrentPlan,
    setResolvedWorkerDbId,
    workerBindingApplyLoading,
  ]);

  const handleSkipRecommendation = useCallback((rosterEntryId: string, workerType?: string) => {
    setWorkerRecommendations((prev) => {
      const next = prev.filter((r) => {
        if (rosterEntryId) return r.roster_entry_id !== rosterEntryId;
        return normalizeWorkerKey(r.worker_type) !== normalizeWorkerKey(workerType || '');
      });
      const stillHas = next.some(
        (rec) => toPositiveWorkerId(rec.current_worker_id) <= 0 &&
          (toPositiveWorkerId(rec.recommended_worker_id) > 0 || !!rec.can_create_from_template),
      );
      if (!stillHas) setShowRecommendBanner(false);
      return next;
    });
  }, [normalizeWorkerKey]);

  return {
    workerRecommendationLoading,
    workerRecommendations,
    workerBindingSelection,
    workerBindingModalOpen,
    workerBindingDrag,
    workerBindingApplyLoading,
    showRecommendBanner,
    getWorkerBindingSelectionKey,
    setWorkerBindingModalOpen,
    setWorkerBindingDrag,
    setShowRecommendBanner,
    updateWorkerBindingSelection,
    clearWorkerBindingSelection,
    markWorkerBindingCreateFromTemplate,
    resetWorkerBindingState,
    loadWorkerRecommendations,
    handleOpenWorkerBindingModal,
    handleApplyWorkerBindings,
    handleAcceptRecommendation,
    handleSkipRecommendation,
  };
}
