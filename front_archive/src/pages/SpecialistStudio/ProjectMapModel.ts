export type ProjectMapMilestoneStatus =
  | 'pending'
  | 'in_progress'
  | 'awaiting_user_acceptance'
  | 'completed';

export interface ProjectMapMilestone {
  milestone_id?: string;
  title: string;
  focused: boolean;
  status: ProjectMapMilestoneStatus;
  completion_claim?: {
    evidence?: string[];
    reason?: string;
    claimed_by?: string;
    claimed_at?: string;
  };
  completion_review?: {
    status?: 'accepted' | 'rejected' | string;
    reason?: string;
    reviewed_by?: string;
    reviewed_at?: string;
  };
}

export interface ProjectMap {
  map_version: number;
  direction: string;
  milestones: ProjectMapMilestone[];
}

export const emptyMap = (): ProjectMap => ({
  map_version: 0,
  direction: '',
  milestones: [],
});

const milestoneStatuses = new Set<ProjectMapMilestoneStatus>([
  'pending',
  'in_progress',
  'awaiting_user_acceptance',
  'completed',
]);

const normalizeMilestoneStatus = (value: unknown): ProjectMapMilestoneStatus => {
  const status = String(value || '').trim() as ProjectMapMilestoneStatus;
  return milestoneStatuses.has(status) ? status : 'pending';
};

export const normalizeMap = (value: any): ProjectMap => ({
  map_version: Number(value?.map_version || 0),
  direction: String(value?.direction || ''),
  milestones: Array.isArray(value?.milestones)
    ? value.milestones
      .map((item: any) => ({
        milestone_id: String(item?.milestone_id || item?.id || ''),
        title: String(item?.title || '').trim(),
        status: normalizeMilestoneStatus(item?.status),
        focused: item?.status !== 'completed' && (typeof item?.focused === 'boolean' ? item.focused : item?.status === 'in_progress'),
        ...(item?.completion_claim && typeof item.completion_claim === 'object'
          ? {
              completion_claim: {
                evidence: Array.isArray(item.completion_claim.evidence)
                  ? item.completion_claim.evidence
                    .map((entry: unknown) => String(entry || '').trim())
                    .filter(Boolean)
                  : [],
                reason: String(item.completion_claim.reason || '').trim(),
                claimed_by: String(item.completion_claim.claimed_by || '').trim(),
                claimed_at: String(item.completion_claim.claimed_at || '').trim(),
              },
            }
          : {}),
        ...(item?.completion_review && typeof item.completion_review === 'object'
          ? { completion_review: { ...item.completion_review } }
          : {}),
      }))
      .filter((item: ProjectMapMilestone) => item.title)
    : [],
});
