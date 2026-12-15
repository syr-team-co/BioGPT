import React, { useMemo } from 'react';
import { Avatar, Button, Popover, Tag, Tooltip } from 'antd';
import {
  AlertOutlined,
  BranchesOutlined,
  CaretRightOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  LoadingOutlined,
  PlusOutlined,
  ProjectOutlined,
  RobotOutlined,
  SyncOutlined,
  TeamOutlined,
} from '@ant-design/icons';
import type {
  ExecutionSessionDetails,
  ExecutionSessionSummary,
  WorkerMemorySnapshot,
} from '../BioLabTypes';

export interface WorkerRosterProps {
  plan: any;
  nodeStatuses: Record<string, string>;
  getWorkerName: (workerType: string) => string;
  onSaveWorker: (worker: any, mode: 'recipe' | 'snapshot') => void;
  onOpenWorkerBinding?: () => void;
  onOpenConversationBindings?: () => void;
  onAddFromCenter?: () => void;
  savedWorkerTypes?: string[];
  activeWorker: string | null;
  onWorkerSelect: (worker: any) => void;
  onWorkerOpenChat: (worker: any) => void;
  onOpenProjectMap?: (worker: any) => void;
  onSyncWorker?: (worker: any) => void;
  syncingWorkerKey?: string | null;
  workerProfileSyncStatusMap?: Record<string, any>;
  onRemoveWorker?: (worker: any) => void;
  removingWorkerKey?: string | null;
  workerMemoryMap: Record<string, WorkerMemorySnapshot | null>;
  workerExecutionSessions: Record<string, ExecutionSessionSummary | null>;
  workerExecutionSessionDetails: Record<string, ExecutionSessionDetails | null>;
  onOpenWorkerMemory: (worker: any) => void;
  onRefreshWorkerMemory: (worker: any) => void;
  onTrainWorker?: (worker: any) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  renderWorkerDetails: (worker: any) => React.ReactNode;
  renderBindingTag: (value?: string) => React.ReactNode;
}

const WorkerRoster = ({
  plan,
  nodeStatuses,
  getWorkerName,
  onAddFromCenter,
  onOpenConversationBindings,
  activeWorker,
  onWorkerSelect,
  onWorkerOpenChat,
  onOpenProjectMap,
  onSyncWorker,
  syncingWorkerKey,
  workerProfileSyncStatusMap,
  onRemoveWorker,
  removingWorkerKey,
  workerMemoryMap,
  workerExecutionSessions,
  workerExecutionSessionDetails,
  collapsed,
  onToggleCollapse,
  renderWorkerDetails,
}: WorkerRosterProps) => {
  const normalizeWorkerKey = (workerType?: string): string =>
    String(workerType || '').trim().toLowerCase().replace(/[\s._-]+/g, '');

  const workerStatusOrder: Record<string, number> = {
    working: 0,
    alert: 1,
    standby: 2,
    success: 3,
  };

  const getWorkers = () => {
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
      const key = normalizeWorkerKey(workerType);
      const selectedWorkerId = Number(node?.selected_worker_id || 0);
      const previous = workerSet.get(key) || {};
      workerSet.set(key, {
        worker_type: workerType,
        worker_name: getWorkerName(workerType),
        model: String(node?.model || plan?.worker_model || previous?.model || '').trim() || undefined,
        ...(selectedWorkerId > 0 ? { worker_id: selectedWorkerId } : previous?.worker_id ? { worker_id: previous.worker_id } : {}),
      });
    });
    return Array.from(workerSet.values()).map((worker) => ({
      ...worker,
      __key: toScopeKey(worker, worker.worker_type) || worker.worker_type,
    }));
  };

  const workers = useMemo(
    () => getWorkers(),
    [plan, getWorkerName],
  );
  const recruitedWorkers = useMemo(
    () => workers.filter((worker: any) => Number(worker?.worker_id || 0) > 0),
    [workers],
  );
  const isUniqueWorkerType = (workerType?: string) => {
    const normalizedType = normalizeWorkerKey(workerType || '');
    if (!normalizedType || !Array.isArray(plan?.team_roster)) return false;
    const matched = plan.team_roster.filter((item: any) => normalizeWorkerKey(item?.worker_type || '') === normalizedType);
    return matched.length === 1;
  };

  const getWorkerStatus = (worker: any) => {
    const scopeKey = String(worker?.__key || '').trim();
    const sessionStatus = String(workerExecutionSessions?.[scopeKey]?.status || '').trim().toLowerCase();
    if (sessionStatus === 'running' || sessionStatus === 'queued') return 'working';
    if (sessionStatus === 'failed' || sessionStatus === 'error') return 'alert';
    if (sessionStatus === 'interrupted' || sessionStatus === 'cancelled' || sessionStatus === 'canceled') return 'standby';

    const rosterEntryId = String(worker?.roster_entry_id || '').trim();
    const workerType = String(worker?.worker_type || '').trim();
    const workerId = Number(worker?.worker_id || 0);
    const allowTypeFallback = isUniqueWorkerType(workerType);
    const myNodes = (plan?.nodes || []).filter((node: any) => {
      if (rosterEntryId) {
        return String(node?.selected_roster_entry_id || '').trim() === rosterEntryId;
      }
      if (workerId > 0 && Number(node?.selected_worker_id || 0) > 0) {
        return Number(node?.selected_worker_id || 0) === workerId;
      }
      if (!allowTypeFallback) return false;
      return normalizeWorkerKey(node?.worker_type || '') === normalizeWorkerKey(workerType);
    }) || [];

    const getNodeState = (node: any) => String(
      nodeStatuses[node.id] || node.hybrid_state || node.status || '',
    ).trim().toLowerCase();
    if (myNodes.some((node: any) => ['running', 'queued', 'waiting_approval'].includes(getNodeState(node)))) return 'working';
    if (myNodes.some((node: any) => ['error', 'failed', 'blocked'].includes(getNodeState(node)))) return 'alert';
    const allDone = myNodes.length > 0 && myNodes.every((node: any) => ['success', 'done', 'completed'].includes(getNodeState(node)));
    if (allDone) return 'success';
    return 'standby';
  };

  const sortedRecruitedWorkers = useMemo(() => {
    return [...recruitedWorkers].sort((left: any, right: any) => {
      const leftKey = String(left?.__key || '');
      const rightKey = String(right?.__key || '');
      const leftActive = activeWorker === leftKey ? 1 : 0;
      const rightActive = activeWorker === rightKey ? 1 : 0;
      if (leftActive !== rightActive) return rightActive - leftActive;

      const leftStatus = getWorkerStatus(left);
      const rightStatus = getWorkerStatus(right);
      const leftRank = workerStatusOrder[leftStatus] ?? 99;
      const rightRank = workerStatusOrder[rightStatus] ?? 99;
      if (leftRank !== rightRank) return leftRank - rightRank;

      return String(left?.worker_name || left?.worker_type || '').localeCompare(
        String(right?.worker_name || right?.worker_type || ''),
        undefined,
        { sensitivity: 'base' },
      );
    });
  }, [activeWorker, recruitedWorkers, nodeStatuses, plan, workerExecutionSessions]);

  return (
    <div className={`graph-section execution-graph-container ${collapsed ? 'is-collapsed' : ''}`} style={{ height: '100%', minHeight: 0 }}>
      <div className="graph-header" style={{ background: '#ffffff', minHeight: 34, padding: '5px 10px' }}>
        <h3 style={{ fontSize: 13, lineHeight: '18px', margin: 0 }}>
          <TeamOutlined style={{ marginRight: 6, color: '#f59e0b', fontSize: 13 }} /> Project Specialist Team
        </h3>
        <div className="legend" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
          <Tooltip title={collapsed ? 'Expand panel' : 'Collapse panel'}>
            <Button
              type="text"
              size="small"
              icon={<CaretRightOutlined rotate={collapsed ? 0 : 90} />}
              onClick={onToggleCollapse}
            />
          </Tooltip>
          <Button
            data-bio-help="canvas.add"
            size="small"
            icon={<PlusOutlined />}
            onClick={() => onAddFromCenter?.()}
            disabled={!onAddFromCenter}
          >
            Add Specialist
          </Button>
          <Button
            data-bio-help="canvas.bindings"
            size="small"
            icon={<BranchesOutlined />}
            onClick={() => onOpenConversationBindings?.()}
            disabled={!onOpenConversationBindings}
          >
            Conversation Bindings
          </Button>
        </div>
      </div>

      {!collapsed && (
        <div
          className="graph-canvas"
          style={{
            padding: '10px 12px 16px',
            background: '#f8fafc',
            display: 'flex',
            flexWrap: 'wrap',
            gap: '10px',
            alignContent: 'flex-start',
            minHeight: 0,
            height: '100%',
            flex: 1,
            overflowY: 'auto',
            overflowX: 'hidden',
            overscrollBehaviorY: 'contain',
          }}
        >
          {!plan ? (
            <div style={{ width: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', color: '#94a3b8', marginTop: 40 }}>
              <div style={{ fontSize: 48, marginBottom: 16, opacity: 0.5 }}>...</div>
              <span style={{ fontSize: 14, fontWeight: 500 }}>No Specialists have been added to this project yet.</span>
            </div>
          ) : (
            <>
              {recruitedWorkers.length === 0 ? (
                <div style={{ width: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', color: '#94a3b8', marginTop: 40 }}>
                  <div style={{ fontSize: 40, marginBottom: 12, opacity: 0.5 }}>...</div>
                  <span style={{ fontSize: 13, fontWeight: 500 }}>No project Specialists yet.</span>
                  <span style={{ fontSize: 12 }}>Add a reusable profile from Specialist Hub to make it available for tasks.</span>
                </div>
              ) : sortedRecruitedWorkers.map((workerProfile: any) => {
                const workerType = String(workerProfile?.worker_type || '').trim();
                const rosterKey = String(workerProfile?.__key || workerType);
                const status = getWorkerStatus(workerProfile);
                const displayName = workerProfile?.worker_name || getWorkerName(workerType);
                const isActive = activeWorker === rosterKey;
                const specialistInstanceId = String(workerProfile?.specialist_instance_id || '').trim();
                const profileSyncStatus = specialistInstanceId
                  ? workerProfileSyncStatusMap?.[specialistInstanceId]
                  : null;
                const profileUpdateParts = profileSyncStatus
                  ? [
                      profileSyncStatus.config_update_available ? 'Config' : '',
                      profileSyncStatus.skills_update_available ? 'Skills' : '',
                      profileSyncStatus.environment_update_available ? 'Packages' : '',
                    ].filter(Boolean)
                  : [];
                const projectModifiedParts = profileSyncStatus
                  ? [
                      profileSyncStatus.project_config_modified ? 'Config' : '',
                      profileSyncStatus.project_skills_modified ? 'Skills' : '',
                      profileSyncStatus.environment_modified ? 'Environment' : '',
                    ].filter(Boolean)
                  : [];
                const profileStatusLabel = profileSyncStatus?.loading
                  ? 'Checking Profile…'
                  : profileSyncStatus?.error
                    ? 'Profile status unavailable'
                    : projectModifiedParts.length > 0
                      ? `Specialist modified: ${projectModifiedParts.join(', ')}`
                    : profileUpdateParts.length > 0
                      ? `Update: ${profileUpdateParts.join(', ')}`
                      : profileSyncStatus?.instance_id
                        ? (profileSyncStatus?.latest_environment_version_id
                            ? 'Profile up to date'
                            : 'Config / Skills up to date')
                        : 'Profile not checked';
                const profileStatusColor = profileSyncStatus?.error
                  ? 'default'
                  : projectModifiedParts.length > 0
                    ? 'magenta'
                  : profileUpdateParts.length > 0
                    ? 'orange'
                    : profileSyncStatus?.instance_id
                      ? 'success'
                      : 'default';
                const lastProfileSyncAt = String(profileSyncStatus?.last_sync_at || '').trim();
                const lastProfileSyncLabel = lastProfileSyncAt
                  ? new Date(lastProfileSyncAt).toLocaleString()
                  : '';

                const normalizedWorkerProfile = {
                  ...workerProfile,
                  scopeKey: rosterKey,
                  roster_entry_id: String(workerProfile?.roster_entry_id || '').trim() || undefined,
                  worker_id: Number(workerProfile?.worker_id || 0) || undefined,
                  worker_type: workerType,
                  worker_name: displayName,
                  persona_prompt: workerProfile?.persona_prompt || 'Standard Specialist',
                  skills: Array.isArray(workerProfile?.skills) ? workerProfile.skills : [],
                  status: status === 'working' ? 'busy' : 'idle',
                  execution_session: workerExecutionSessions?.[rosterKey] || null,
                  execution_session_details: workerExecutionSessionDetails?.[rosterKey] || null,
                };

                let borderColor = isActive ? '#38bdf8' : '#d0d7e2';
                let bgColor = '#ffffff';
                let statusTag: React.ReactNode = null;
                let avatarColor = '#d9d9d9';

                if (status === 'working') {
                  borderColor = '#0ea5e9';
                  bgColor = 'rgba(14, 165, 233, 0.1)';
                  statusTag = <Tag icon={<LoadingOutlined spin />} color="processing" style={{ marginInlineEnd: 0 }}>Running</Tag>;
                  avatarColor = '#0ea5e9';
                } else if (status === 'alert') {
                  borderColor = '#ef4444';
                  bgColor = 'rgba(239, 68, 68, 0.1)';
                  statusTag = <Tag icon={<AlertOutlined />} color="error" style={{ marginInlineEnd: 0 }}>Error</Tag>;
                  avatarColor = '#ef4444';
                } else if (status === 'success') {
                  statusTag = <Tag icon={<CheckCircleOutlined />} color="success" style={{ marginInlineEnd: 0 }}>Completed</Tag>;
                  avatarColor = '#10b981';
                }

                const memorySnapshot: WorkerMemorySnapshot = workerMemoryMap?.[rosterKey] || {
                  workerId: null,
                  packages: [],
                  skillCards: [],
                  localSkills: [],
                  loading: false,
                  loaded: false,
                  error: '',
                };
                const resolvedWorkerId = Number(memorySnapshot.workerId || workerProfile?.worker_id || 0) || 0;
                const hasResolvedWorkerId = resolvedWorkerId > 0;
                const previewPkgs = (memorySnapshot.packages || []).slice(0, 2);
                const packageCount = (memorySnapshot.packages || []).length;
                const memoryHint = hasResolvedWorkerId && packageCount > 0 ? `Packages ${packageCount}` : '';

                return (
                  <Popover
                    key={rosterKey}
                    content={renderWorkerDetails({
                      ...normalizedWorkerProfile,
                      worker_name: displayName,
                      status: status === 'working' ? 'busy' : 'idle',
                    })}
                    title={displayName}
                    trigger="hover"
                  >
                    <div
                      onClick={() => {
                        onWorkerSelect(normalizedWorkerProfile);
                      }}
                      style={{
                        width: 172,
                        height: 'auto',
                        minHeight: 96,
                        border: `1px solid ${borderColor}`,
                        background: bgColor,
                        borderRadius: 10,
                        padding: 9,
                        display: 'flex',
                        flexDirection: 'column',
                        justifyContent: 'space-between',
                        boxShadow: isActive ? '0 0 0 2px rgba(56, 189, 248, 0.2)' : '0 8px 20px rgba(15, 23, 42, 0.08)',
                        transition: 'all 0.3s',
                        cursor: 'pointer',
                        transform: isActive ? 'translateY(-2px)' : 'none',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8, marginBottom: 6 }}>
                        <Avatar size={32} style={{ backgroundColor: avatarColor, verticalAlign: 'middle', flexShrink: 0 }}>
                          S
                        </Avatar>
                        <div style={{ display: 'flex', flexDirection: 'column', overflow: 'hidden', minWidth: 0, flex: 1 }}>
                          <div
                            style={{
                              fontWeight: 'bold',
                              fontSize: 12,
                              color: '#333333',
                              overflow: 'hidden',
                              display: '-webkit-box',
                              WebkitLineClamp: 2,
                              WebkitBoxOrient: 'vertical',
                              lineHeight: 1.2,
                            }}
                            title={displayName}
                          >
                            {displayName}
                          </div>
                          <div style={{ fontSize: 9, color: '#999999' }}>
                            Profile ID: {hasResolvedWorkerId ? String(resolvedWorkerId) : 'Pending'}
                          </div>
                        </div>
                      </div>

                      <div style={{ height: 1, background: 'rgba(0,0,0,0.08)', marginBottom: 5 }} />

                      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                        {statusTag ? <div style={{ marginBottom: 1 }}>{statusTag}</div> : null}
                        {!hasResolvedWorkerId ? (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
                            <Tag color="default" style={{ marginInlineEnd: 0, fontSize: 10, paddingInline: 5, lineHeight: '18px' }}>Unbound</Tag>
                          </div>
                        ) : null}

                        {specialistInstanceId ? (
                          <Tooltip
                            title={
                              profileSyncStatus?.error
                                ? String(profileSyncStatus.error)
                                : projectModifiedParts.length > 0
                                  ? `Project-local changes: ${projectModifiedParts.join(', ')}. Click Review changes to save or discard them.`
                                : profileUpdateParts.length > 0
                                  ? `Different from Specialist Center: ${profileUpdateParts.join(', ')}`
                                  : profileSyncStatus?.instance_id
                                    ? 'Compared with the current Specialist Center Profile.'
                                    : 'Waiting for Profile comparison.'
                            }
                          >
                            <Tag
                              icon={profileSyncStatus?.loading ? <LoadingOutlined spin /> : <SyncOutlined />}
                              color={profileStatusColor}
                              style={{ marginInlineEnd: 0, fontSize: 9, lineHeight: '18px', maxWidth: '100%' }}
                            >
                              {profileStatusLabel}
                            </Tag>
                          </Tooltip>
                        ) : null}
                        {lastProfileSyncLabel ? (
                          <div style={{ fontSize: 9, color: '#94a3b8', lineHeight: 1.2 }}>
                            Last sync: {lastProfileSyncLabel}
                          </div>
                        ) : null}

                        {previewPkgs.length > 0 && (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
                            {previewPkgs.map((pkg) => (
                              <Tag key={`${pkg.type}:${pkg.name}`} color="default" style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: '18px' }}>
                                {pkg.name}
                              </Tag>
                            ))}
                          </div>
                        )}

                        {memoryHint ? (
                          <div
                            style={{
                              fontSize: 10,
                              color: '#64748b',
                              marginBottom: 1,
                              lineHeight: 1.3,
                              display: '-webkit-box',
                              WebkitLineClamp: 1,
                              WebkitBoxOrient: 'vertical',
                              overflow: 'hidden',
                            }}
                          >
                            {memoryHint}
                          </div>
                        ) : null}

                        <Button
                          size="small"
                          data-bio-help="canvas.chat"
                          icon={<RobotOutlined />}
                          onClick={(event) => {
                            event.stopPropagation();
                            onWorkerSelect(normalizedWorkerProfile);
                            onWorkerOpenChat(normalizedWorkerProfile);
                          }}
                          style={{ width: '100%', fontSize: 11, height: 28 }}
                        >
                          Chat
                        </Button>
                        <Button
                          size="small"
                          data-bio-help="canvas.map"
                          icon={<ProjectOutlined />}
                          disabled={!String(workerProfile?.specialist_instance_id || '').trim()}
                          onClick={(event) => {
                            event.stopPropagation();
                            onWorkerSelect(normalizedWorkerProfile);
                            onOpenProjectMap?.(normalizedWorkerProfile);
                          }}
                          style={{ width: '100%', fontSize: 11, height: 28 }}
                        >
                          Project Map
                        </Button>
                        <Button
                          size="small"
                          data-bio-help="canvas.sync"
                          icon={<SyncOutlined />}
                          disabled={
                            !onSyncWorker ||
                            status === 'working' ||
                            !specialistInstanceId
                          }
                          loading={syncingWorkerKey === rosterKey}
                          onClick={(event) => {
                            event.stopPropagation();
                            onSyncWorker?.(normalizedWorkerProfile);
                          }}
                          style={{ width: '100%', fontSize: 11, height: 28 }}
                        >
                          {projectModifiedParts.length > 0 ? 'Review changes' : 'Sync latest'}
                        </Button>
                        <Button
                          size="small"
                          danger
                          data-bio-help="canvas.remove"
                          icon={<DeleteOutlined />}
                          disabled={!onRemoveWorker || status === 'working'}
                          loading={removingWorkerKey === rosterKey}
                          onClick={(event) => {
                            event.stopPropagation();
                            onRemoveWorker?.(normalizedWorkerProfile);
                          }}
                          style={{ width: '100%', fontSize: 11, height: 28 }}
                        >
                          Remove from project
                        </Button>
                      </div>
                    </div>
                  </Popover>
                );
              })}
            </>
          )}
        </div>
      )}
    </div>
  );
};

export default WorkerRoster;
