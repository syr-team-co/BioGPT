import type {
  ContextTokenStats,
  ExecutionLog,
  ExecutionPlanStepSummary,
  ExecutionSessionCheckpointDetail,
  ExecutionSessionDetails,
  ExecutionSessionAction,
  ExecutionActionToolCall,
  ExecutionActionCodeProvenance,
  ExecutionActionOutputBundle,
  ExecutionActionPlanItem,
  ExecutionActionStagedNotebook,
  ExecutionSessionIncrementalTurn,
  ExecutionSessionStepDetail,
  ExecutionSessionSummary,
  Message,
  WorkerChatMessage,
  WorkerChatSessionState,
} from './BioLabTypes';

const EXECUTION_LOG_TYPES: ReadonlyArray<ExecutionLog['type']> = [
  'log',
  'code',
  'error',
  'done',
  'stdout',
  'stream_chunk',
  'tool_call_started',
  'tool_call_completed',
  'tool_call_failed',
];

export const normalizeExecutionLogType = (value: any): ExecutionLog['type'] => {
  const text = String(value || '').trim();
  return (EXECUTION_LOG_TYPES as readonly string[]).includes(text) ? (text as ExecutionLog['type']) : 'log';
};

export const normalizeExecutionLog = (value: any): ExecutionLog => ({
  type: normalizeExecutionLogType(value?.type),
  content: String(value?.content || ''),
  timestamp: String(value?.timestamp || ''),
});

export const normalizeContextTokenStats = (value: any): ContextTokenStats | null => {
  if (!value || typeof value !== 'object') return null;
  const current = Number(value.current || 0);
  const budget = Number(value.budget || 0);
  if (!Number.isFinite(current) || !Number.isFinite(budget) || budget <= 0) return null;
  const system = Number(value.system || 0);
  const messages = Number(value.messages || 0);
  const history = Number(value.history || 0);
  return {
    current,
    budget,
    ...(Number.isFinite(system) && system > 0 ? { system } : {}),
    ...(Number.isFinite(messages) && messages > 0 ? { messages } : {}),
    ...(Number.isFinite(history) && history > 0 ? { history } : {}),
    compacted: !!value.compacted,
  };
};

export const normalizeExecutionPlanStepSummary = (value: any): ExecutionPlanStepSummary | null => {
  if (!value || typeof value !== 'object') return null;
  const title = String(value.title || '').trim();
  if (!title) return null;
  const goal = String(value.goal || '').trim();
  const checkpointHint = String(value.checkpoint_hint || '').trim();
  return {
    title,
    ...(goal ? { goal } : {}),
    ...(checkpointHint ? { checkpoint_hint: checkpointHint } : {}),
  };
};

const normalizeSessionStepRef = (value: any) => {
  if (!value || typeof value !== 'object') return null;
  const next: { index?: number; title?: string; goal?: string } = {};
  if (value.index != null) {
    const index = Number(value.index || 0);
    if (Number.isFinite(index) && index > 0) next.index = index;
  }
  const title = String(value.title || '').trim();
  if (title) next.title = title;
  const goal = String(value.goal || '').trim();
  if (goal) next.goal = goal;
  return Object.keys(next).length > 0 ? next : null;
};

export interface ExecutionActionProjectionStatuses {
  lifecycleStatus: string;
  executionStatus: string;
  resultStatus: string;
}

/** Reconcile modern action axes with legacy Project Flow lifecycle fields. */
export const deriveExecutionActionProjectionStatuses = (value: any): ExecutionActionProjectionStatuses => {
  const actionStatus = String(value?.action_status || '').trim().toLowerCase();
  const workflowStatus = String(value?.status || '').trim().toLowerCase();
  const candidates = new Set([actionStatus, workflowStatus].filter(Boolean));
  const hasStatus = (...statuses: string[]) => statuses.some((status) => candidates.has(status));
  const lifecycleStatus = hasStatus('failed', 'error')
    ? 'failed'
    : hasStatus('cancelled', 'canceled')
      ? 'cancelled'
      : hasStatus('needs_attention')
        ? 'needs_attention'
        : hasStatus('completed', 'complete', 'success', 'succeeded', 'done')
          ? 'completed'
          : hasStatus('reviewing')
            ? 'reviewing'
            : hasStatus('running')
              ? 'running'
              : hasStatus('queued', 'confirmed')
                ? 'queued'
                : actionStatus || workflowStatus || 'awaiting_confirmation';
  const lifecycleExecutionStatus = lifecycleStatus === 'failed'
    ? 'failed'
    : lifecycleStatus === 'cancelled'
      ? 'cancelled'
      : ['completed', 'needs_attention', 'reviewing'].includes(lifecycleStatus)
        ? 'succeeded'
        : lifecycleStatus === 'running'
          ? 'running'
          : 'pending';
  const projectedExecutionStatus = String(value?.execution_status || '').trim().toLowerCase();
  // A terminal lifecycle is stronger than stale legacy pending state.
  const executionStatus = lifecycleExecutionStatus !== 'pending'
    ? lifecycleExecutionStatus
    : projectedExecutionStatus || lifecycleExecutionStatus;
  const digest = value?.result_digest && typeof value.result_digest === 'object'
    ? value.result_digest
    : {};
  const taskResult = value?.task_scientific_result && typeof value.task_scientific_result === 'object'
    ? value.task_scientific_result
    : {};
  const completionState = String(taskResult.completion_state || '').trim().toLowerCase();
  const goalStatus = String(
    digest.goal_status
    || taskResult.task_aim_status
    || (completionState === 'complete' ? 'met' : completionState === 'partial' ? 'partially_met' : ''),
  ).trim().toLowerCase();
  const reviewStatus = String(digest.review_status || '').trim().toLowerCase();
  const projectedResultStatus = String(value?.result_status || '').trim().toLowerCase();
  const hasReviewedContent = !!String(
    digest.direct_answer || taskResult.direct_answer || taskResult.answer || '',
  ).trim() || (Array.isArray(digest.key_observations) && digest.key_observations.length > 0);
  const resultStatus = goalStatus === 'met'
    ? 'conclusive'
    : goalStatus === 'partially_met'
      ? 'partial'
      : ['not_met', 'needs_review'].includes(goalStatus)
        ? 'needs_attention'
        : ['complete', 'completed', 'conclusive', 'success'].includes(reviewStatus)
          ? 'conclusive'
          : ['partial', 'partially_met'].includes(reviewStatus)
            ? 'partial'
            : ['needs_attention', 'needs_review', 'failed'].includes(reviewStatus)
              ? 'needs_attention'
              : projectedResultStatus && projectedResultStatus !== 'not_reviewed'
                ? projectedResultStatus
                : lifecycleStatus === 'reviewing'
                  ? 'reviewing'
                  : hasReviewedContent && executionStatus === 'succeeded'
                    ? 'conclusive'
                    : 'not_reviewed';
  return { lifecycleStatus, executionStatus, resultStatus };
};

const normalizeStringList = (raw: any): string[] => (
  Array.isArray(raw)
    ? raw.map((item) => String(item || '').trim()).filter(Boolean)
    : []
);

const normalizeExecutionActionPlan = (raw: any): ExecutionActionPlanItem[] => {
  const rows = Array.isArray(raw)
    ? raw
    : (raw && typeof raw === 'object' && Array.isArray(raw.steps) ? raw.steps : []);
  return rows
    .map((item: any, index: number) => {
      if (typeof item === 'string') {
        const title = item.trim();
        return title ? { title } : null;
      }
      if (!item || typeof item !== 'object') return null;
      const title = String(item.title || item.label || item.step || `Step ${index + 1}`).trim();
      const description = String(item.description || item.detail || '').trim();
      const goal = String(item.goal || item.objective || '').trim();
      if (!title && !description && !goal) return null;
      return {
        title: title || description || goal,
        ...(description ? { description } : {}),
        ...(goal ? { goal } : {}),
      };
    })
    .filter(Boolean) as ExecutionActionPlanItem[];
};

const normalizeExecutionActionCodeProvenance = (raw: any): ExecutionActionCodeProvenance | null => {
  if (!raw || typeof raw !== 'object') return null;
  const mode = String(raw.mode || '').trim();
  const references = Array.isArray(raw.references)
    ? raw.references
      .map((item: any) => {
        if (typeof item === 'string') {
          const locator = item.trim();
          return locator ? { locator } : null;
        }
        if (!item || typeof item !== 'object') return null;
        const title = String(item.title || item.name || item.summary || '').trim();
        const sourceType = String(item.source_type || item.type || '').trim();
        const locator = String(item.locator || item.location || item.path || item.url || item.source || '').trim();
        const version = String(item.version || item.commit || '').trim();
        const usedInCells = normalizeStringList(item.used_in_cells || item.used_cells || item.cell_ids);
        if (!title && !sourceType && !locator && !version) return null;
        return {
          ...(title ? { title } : {}),
          ...(sourceType ? { source_type: sourceType } : {}),
          ...(locator ? { locator } : {}),
          ...(version ? { version } : {}),
          ...(usedInCells.length > 0 ? { used_in_cells: usedInCells } : {}),
        };
      })
      .filter(Boolean)
    : [];
  if (!mode && references.length === 0) return null;
  return {
    ...(mode ? { mode } : {}),
    references,
  };
};

const normalizeExecutionActionNotebook = (raw: any): ExecutionActionStagedNotebook | null => {
  if (!raw || typeof raw !== 'object') return null;
  const cells = Array.isArray(raw.cells)
    ? raw.cells
      .map((item: any, index: number) => {
        if (!item || typeof item !== 'object') return null;
        const orderValue = Number(item.order ?? index + 1);
        const order = Number.isFinite(orderValue) && orderValue > 0 ? orderValue : index + 1;
        const cellId = String(item.cell_id || item.id || `cell-${order}`).trim();
        const purpose = String(item.purpose || item.description || item.title || '').trim();
        const language = String(item.language || raw.language || 'python').trim();
        const code = Array.isArray(item.code || item.source)
          ? (item.code || item.source).join('')
          : String(item.code ?? item.source ?? '');
        if (!cellId && !purpose && !code.trim()) return null;
        return {
          cell_id: cellId || `cell-${order}`,
          order,
          purpose,
          language: language || 'python',
          code,
          expected_outputs: normalizeStringList(item.expected_outputs),
        };
      })
      .filter(Boolean)
      .sort((left: any, right: any) => left.order - right.order)
    : [];
  const versionValue = Number(raw.version || raw.notebook_version || 0);
  const hash = String(raw.hash || raw.notebook_hash || '').trim();
  const path = String(raw.path || raw.notebook_path || '').trim();
  if (cells.length === 0 && !hash && !path) return null;
  return {
    ...(Number.isFinite(versionValue) && versionValue > 0 ? { version: versionValue } : {}),
    ...(hash ? { hash } : {}),
    ...(path ? { path } : {}),
    cells,
  };
};

const normalizeExecutionActionOutputBundle = (raw: any): ExecutionActionOutputBundle | null => {
  if (!raw || typeof raw !== 'object') return null;
  const rawFiles = Array.isArray(raw.files)
    ? raw.files
    : (Array.isArray(raw.artifacts) ? raw.artifacts : []);
  const files = rawFiles.length > 0
    ? rawFiles
      .map((item: any) => {
        if (typeof item === 'string') {
          const path = item.trim();
          return path ? { path } : null;
        }
        if (!item || typeof item !== 'object') return null;
        const path = String(item.path || item.relative_path || '').trim();
        if (!path) return null;
        const sizeBytes = Number(item.size_bytes || 0);
        return {
          path,
          ...(String(item.name || '').trim() ? { name: String(item.name).trim() } : {}),
          ...(String(item.relative_path || '').trim() ? { relative_path: String(item.relative_path).trim() } : {}),
          ...(String(item.directory || '').trim() ? { directory: String(item.directory).trim() } : {}),
          ...(String(item.media_type || '').trim() ? { media_type: String(item.media_type).trim() } : {}),
          ...(Number.isFinite(sizeBytes) && sizeBytes >= 0 ? { size_bytes: sizeBytes } : {}),
          ...(typeof item.previewable === 'boolean' ? { previewable: item.previewable } : {}),
        };
      })
      .filter(Boolean)
    : [];
  const rootPath = String(raw.root_path || '').trim();
  if (!rootPath && files.length === 0) return null;
  return {
    ...(rootPath ? { root_path: rootPath } : {}),
    ...(typeof raw.exists === 'boolean' ? { exists: raw.exists } : {}),
    ...(raw.file_count != null ? { file_count: Number(raw.file_count || 0) } : {}),
    ...(raw.directory_count != null ? { directory_count: Number(raw.directory_count || 0) } : {}),
    ...(raw.total_size_bytes != null ? { total_size_bytes: Number(raw.total_size_bytes || 0) } : {}),
    files,
    artifacts: files,
    directories: normalizeStringList(raw.directories),
    ...(typeof raw.truncated === 'boolean' ? { truncated: raw.truncated } : {}),
  };
};

const normalizeExecutionActionArtifactRefs = (raw: any) => (
  Array.isArray(raw)
    ? raw
      .filter((item: any) => item && typeof item === 'object')
      .map((item: any) => ({
        ...(String(item.input || '').trim() ? { input: String(item.input).trim() } : {}),
        ...(String(item.kind || '').trim() ? { kind: String(item.kind).trim() } : {}),
        ...(String(item.artifact_id || '').trim() ? { artifact_id: String(item.artifact_id).trim() } : {}),
        ...(String(item.path || '').trim() ? { path: String(item.path).trim() } : {}),
        ...(String(item.producer_action_id || '').trim()
          ? { producer_action_id: String(item.producer_action_id).trim() }
          : {}),
        ...(item.producer_execution_run_id ? { producer_execution_run_id: String(item.producer_execution_run_id) } : {}),
        ...(String(item.availability || '').trim()
          ? { availability: String(item.availability).trim() }
          : {}),
      }))
      .filter((item: any) => item.input || item.path || item.artifact_id)
    : []
);

const normalizeExecutionActionSkills = (raw: any) => (
  Array.isArray(raw)
    ? raw
      .map((item: any) => {
        const source = typeof item === 'string' ? { skill_id: item } : item;
        if (!source || typeof source !== 'object') return null;
        // HiRes plans identify a Skill by its catalog location, not necessarily
        // by a legacy skill_id. Keep it visible without inventing a binding.
        const skillId = String(source.skill_id || source.id || source.location || '').trim();
        if (!skillId) return null;
        return {
          skill_id: skillId,
          ...(source.location ? { location: String(source.location) } : {}),
          ...(source.read_evidence === true ? { read_evidence: true } : {}),
          ...(String(source.display_name || source.name || source.location || '').trim()
            ? { display_name: String(source.display_name || source.name || String(source.location).replace(/\\/g, '/').split('/').filter(Boolean).slice(-2, -1)[0] || source.location).trim() }
            : {}),
          ...(String(source.reason || '').trim() ? { reason: String(source.reason).trim() } : {}),
          ...(String(source.description || '').trim()
            ? { description: String(source.description).trim() }
            : {}),
          ...(String(source.source_kind || '').trim()
            ? { source_kind: String(source.source_kind).trim() }
            : {}),
          ...(String(source.source_slug || '').trim()
            ? { source_slug: String(source.source_slug).trim() }
            : {}),
        };
      })
      .filter(Boolean)
    : []
);

export const normalizeExecutionSessionAction = (value: any): ExecutionSessionAction | null => {
  if (!value || typeof value !== 'object') return null;
  const actionId = String(value.action_id || '').trim();
  const title = String(value.title || '').trim();
  const instruction = String(value.instruction || '').trim();
  if (!actionId || !title || !instruction) return null;
  const strings = normalizeStringList;
  const rawProposal = value.proposal && typeof value.proposal === 'object' ? value.proposal : {};
  const specialistPlan = normalizeExecutionActionPlan(value.specialist_plan ?? rawProposal.specialist_plan);
  const hasPlannedSkillsContract = Array.isArray(value.planned_skills)
    || Array.isArray(rawProposal.planned_skills);
  const plannedSkills = normalizeExecutionActionSkills(value.planned_skills ?? rawProposal.planned_skills);
  const activatedSkills = normalizeExecutionActionSkills(value.activated_skills);
  const codeProvenance = normalizeExecutionActionCodeProvenance(value.code_provenance ?? rawProposal.code_provenance);
  const userReferences = Array.isArray(value.user_references)
    ? value.user_references
      .filter((item: any) => item && typeof item === 'object')
      .map((item: any) => ({
        reference_id: String(item.reference_id || item.attachment_id || '').trim(),
        origin: String(item.origin || '').trim() || undefined,
        source_message_id: String(item.source_message_id || '').trim() || undefined,
        source_chat_session_id: String(item.source_chat_session_id || '').trim() || undefined,
        purpose: String(item.purpose || '').trim() || undefined,
        source: String(item.source || (item.text ? 'pasted_text' : 'upload')).trim(),
        attachment_id: String(item.attachment_id || '').trim() || undefined,
        name: String(item.name || item.original_name || '').trim() || undefined,
        original_name: String(item.original_name || '').trim() || undefined,
        path: String(item.path || '').trim() || undefined,
        mounted_path: String(item.mounted_path || '').trim() || undefined,
        text: String(item.text || '').trim() || undefined,
        kind: String(item.kind || '').trim() || undefined,
        mime_type: String(item.mime_type || '').trim() || undefined,
        size_bytes: Number(item.size_bytes || 0) || undefined,
        sha256: String(item.sha256 || '').trim() || undefined,
      }))
      .filter((item: any) => item.reference_id && (item.text || (item.path && item.mounted_path)))
    : [];
  const stagedNotebook = normalizeExecutionActionNotebook(value.staged_notebook ?? rawProposal.staged_notebook);
  const toolCalls = Array.isArray(value.tool_calls)
    ? value.tool_calls
      .filter((item: any) => item && typeof item === 'object')
      .map((item: any, index: number) => ({
        call_id: String(item.call_id || item.tool_call_id || `call-${index + 1}`).trim(),
        sequence: Math.max(1, Number(item.sequence || index + 1)),
        tool: String(item.tool || item.name || 'unknown').trim() || 'unknown',
        args: item.args && typeof item.args === 'object' ? item.args : {},
        decision_summary: String(item.decision_summary || '').trim(),
        status: String(item.status || 'completed').trim(),
        exit_code: item.exit_code == null ? null : Number(item.exit_code),
        result: String(item.result || '').trim(),
        ...(item.skill_read && typeof item.skill_read === 'object' ? { skill_read: item.skill_read } : {}),
        started_at: item.started_at == null ? null : String(item.started_at || ''),
        completed_at: item.completed_at == null ? null : String(item.completed_at || ''),
      }))
      .filter((item: any) => item.call_id)
      .sort((left: any, right: any) => left.sequence - right.sequence)
    : [];
  const outputBundle = normalizeExecutionActionOutputBundle(value.output_bundle);
  const inputRefs = normalizeExecutionActionArtifactRefs(value.input_refs);
  const plannedOutputRefs = normalizeExecutionActionArtifactRefs(value.planned_output_refs);
  const actualOutputRefs = normalizeExecutionActionArtifactRefs(value.actual_output_refs);
  const rawExecution = value.execution && typeof value.execution === 'object' ? value.execution : {};
  const rawReview = value.review && typeof value.review === 'object' ? value.review : {};
  const executionStatus = String(value.execution_status || rawExecution.execution_status || '').trim();
  const resultStatus = String(value.result_status || rawReview.result_status || '').trim();
  const rawDigest = value.result_digest && typeof value.result_digest === 'object'
    ? value.result_digest
    : null;
  const resultDigest = rawDigest ? {
    schema_version: Number(rawDigest.schema_version || 1),
    result_id: String(rawDigest.result_id || '').trim(),
    action_id: String(rawDigest.action_id || actionId).trim(),
    review_status: String(rawDigest.review_status || '').trim(),
    direct_answer: String(rawDigest.direct_answer || rawDigest.conclusion || '').trim(),
    key_observations: strings(rawDigest.key_observations),
    evidence: Array.isArray(rawDigest.evidence)
      ? rawDigest.evidence
        .filter((item: any) => item && typeof item === 'object')
        .map((item: any) => ({
          claim: String(item.claim || '').trim(),
          source: String(item.source || '').trim(),
          selector: String(item.selector || '').trim(),
        }))
        .filter((item: any) => item.claim && item.source)
      : [],
    limitations: strings(rawDigest.limitations),
    goal_status: String(rawDigest.goal_status || 'needs_review').trim(),
    next_step: String(rawDigest.next_step || '').trim(),
    artifacts: strings(rawDigest.artifacts),
    reviewed_at: Number(rawDigest.reviewed_at || 0) || undefined,
  } : null;
  return {
    action_id: actionId,
    specialist_name: String(value.specialist_name || value.selected_worker_name || value.worker_name || value.worker_type || '').trim(),
    activity: value.activity?.run_id === value.execution_run_id ? value.activity : null,
    ...(value.authority === 'mapcore' ? { authority: 'mapcore' as const, project_id: String(value.project_id || ''),
      control_version: Number(value.control_version || 0), runtime_active: Boolean(value.runtime_active) } : {}),
    version: Math.max(1, Number(value.action_version || value.version || 1)),
    task_no: String(value.task_no || '').trim() || undefined,
    output_layout_version: Number(value.output_layout_version || 0) || undefined,
    output_dir: String(value.output_dir || outputBundle?.root_path || '').trim() || undefined,
    runtime_output_dir: String(value.runtime_output_dir || '').trim() || undefined,
    attempt_no: Math.max(1, Number(value.attempt_no || 1)),
    replaces_action_id: String(value.replaces_action_id || '').trim() || null,
    publication_status: String(value.publication_status || ''),
    publication_error: String(value.publication_error || ''),
    ...(value.execution_intent ? { execution_intent: value.execution_intent } : {}),
    ...(value.base_execution_run_id ? { base_execution_run_id: String(value.base_execution_run_id) } : {}),
    ...(value.change_summary ? { change_summary: String(value.change_summary) } : {}),
    ...(value.change_assessment ? { change_assessment: value.change_assessment } : {}),
    ...(value.replacement_of && typeof value.replacement_of === 'object'
      ? {
          replacement_of: {
            action_id: String(value.replacement_of.action_id || '').trim(),
            task_no: String(value.replacement_of.task_no || '').trim(),
            expected_action_version: Math.max(
              1,
              Number(value.replacement_of.expected_action_version || 1),
            ),
            status: String(value.replacement_of.status || '').trim(),
            output_dir: String(value.replacement_of.output_dir || '').trim(),
            attempt_no: Math.max(1, Number(value.replacement_of.attempt_no || 1)),
          },
        }
      : {}),
    status: String(value.action_status || value.status || 'awaiting_confirmation').trim(),
    title,
    instruction,
    execution_mode: String(value.execution_mode || (stagedNotebook ? 'frozen_notebook' : 'tool_loop')).trim(),
    dependency_resolution_version: Number(value.dependency_resolution_version || 0),
    action_hash: String(value.action_hash || '').trim() || undefined,
    inputs: strings(value.inputs),
    ...(Array.isArray(value.input_refs) ? { input_refs: inputRefs } : {}),
    dependencies: strings(value.dependencies),
    unmet_dependencies: strings(value.unmet_dependencies),
    dependency_status: String(value.dependency_status || 'ready').trim(),
    expected_outputs: strings(value.expected_outputs),
    ...(plannedOutputRefs.length > 0 ? { planned_output_refs: plannedOutputRefs } : {}),
    ...(actualOutputRefs.length > 0 ? { actual_output_refs: actualOutputRefs } : {}),
    completion_criteria: strings(value.completion_criteria),
    operations: value.operations,
    last_completed: value.last_completed,
    target_milestone_ids: strings(value.target_milestone_ids),
    invalid_target_milestone_ids: strings(value.invalid_target_milestone_ids),
    ...(value.project_map_completion_claim && typeof value.project_map_completion_claim === 'object'
      ? {
          project_map_completion_claim: {
            status: String(value.project_map_completion_claim.status || '').trim(),
            target_milestone_ids: strings(value.project_map_completion_claim.target_milestone_ids),
            claimed_milestone_ids: strings(value.project_map_completion_claim.claimed_milestone_ids),
            error: String(value.project_map_completion_claim.error || '').trim(),
          },
        }
      : {}),
    task_root_dir: value.task_root_dir || undefined,
    merged_into_action_id: value.merged_into_action_id || undefined,
    merged_sources: Array.isArray(value.merged_sources) ? value.merged_sources : [],
    merge_review_status: value.merge_review_status || undefined,
    execution_run_id: value.execution_run_id || undefined,
    plan_version: value.plan_version,
    delivery_version: value.delivery_version,
    draft_plan_version: value.draft_plan_version,
    has_pending_plan: Boolean(value.has_pending_plan),
    task_file_error: value.task_file_error || undefined,
    run_history: Array.isArray(value.run_history) ? value.run_history : [],
    graph_baseline: value.graph_baseline && Array.isArray(value.graph_baseline.dependencies) ? value.graph_baseline : null,
    ...(specialistPlan.length > 0 ? { specialist_plan: specialistPlan } : {}),
    ...(value.execution_semantics && typeof value.execution_semantics === 'object'
      ? { execution_semantics: value.execution_semantics } : {}),
    ...(Array.isArray(value.evidence_sources) ? { evidence_sources: value.evidence_sources } : {}),
    ...(value.handoff_summary && typeof value.handoff_summary === 'object'
      ? { handoff_summary: value.handoff_summary } : {}),
    ...(hasPlannedSkillsContract ? { planned_skills: plannedSkills } : {}),
    skill_warnings: normalizeStringList(value.skill_warnings),
    ...(activatedSkills.length > 0 ? { activated_skills: activatedSkills } : {}),
    ...(codeProvenance ? { code_provenance: codeProvenance } : {}),
    ...(userReferences.length > 0 ? { user_references: userReferences } : {}),
    ...(stagedNotebook ? { staged_notebook: stagedNotebook } : {}),
    ...(toolCalls.length > 0 ? { tool_calls: toolCalls } : {}),
    tool_call_count: Math.max(toolCalls.length, Number(value.tool_call_count || 0) || 0),
    ...(executionStatus ? { execution_status: executionStatus } : {}),
    ...(typeof value.pause_requested === 'boolean' ? { pause_requested: value.pause_requested } : {}),
    ...(typeof value.cancel_requested === 'boolean' ? { cancel_requested: value.cancel_requested } : {}),
    pause_state: value.pause_state,
    stop_requested_at: value.stop_requested_at,
    ...(resultStatus ? { result_status: resultStatus } : {}),
    ...(outputBundle ? { output_bundle: outputBundle } : {}),
    ...(
      specialistPlan.length > 0 || hasPlannedSkillsContract || codeProvenance || stagedNotebook
        ? {
            proposal: {
              specialist_plan: specialistPlan,
              planned_skills: plannedSkills,
              code_provenance: codeProvenance,
              staged_notebook: stagedNotebook,
            },
          }
        : {}
    ),
    ...(
      executionStatus || String(rawExecution.runtime_summary || '').trim()
        ? {
            execution: {
              ...(executionStatus ? { execution_status: executionStatus } : {}),
              ...(String(rawExecution.runtime_summary || '').trim()
                ? { runtime_summary: String(rawExecution.runtime_summary).trim() }
                : {}),
            },
          }
        : {}
    ),
    ...(
      resultStatus || String(rawReview.direct_answer || '').trim()
        ? {
            review: {
              ...(resultStatus ? { result_status: resultStatus } : {}),
              ...(String(rawReview.direct_answer || '').trim()
                ? { direct_answer: String(rawReview.direct_answer).trim() }
                : {}),
              key_findings: strings(rawReview.key_findings),
              key_observations: strings(rawReview.key_observations),
              limitations: strings(rawReview.limitations),
              ...(String(rawReview.next_step || '').trim()
                ? { next_step: String(rawReview.next_step).trim() }
                : {}),
            },
          }
        : {}
    ),
    risk_level: String(value.risk_level || 'standard').trim(),
    ...(value.resource_request && typeof value.resource_request === 'object'
      ? {
          resource_request: {
            resource_class: String(value.resource_request.resource_class || 'standard').trim(),
            slot_units: Math.max(1, Number(value.resource_request.slot_units || 1)),
            exclusive: Boolean(value.resource_request.exclusive),
          },
        }
      : {}),
    ...(String(value.runtime_slot_id || '').trim()
      ? { runtime_slot_id: String(value.runtime_slot_id).trim() }
      : {}),
    ...(String(value.queue_reason || '').trim()
      ? { queue_reason: String(value.queue_reason).trim() }
      : {}),
    confirmation_required: value.confirmation_required !== false,
    dispatch_id: value.dispatch_id == null ? null : String(value.dispatch_id || '').trim() || null,
    output_files: strings(value.output_files),
    notebook_path: value.notebook_path == null ? null : String(value.notebook_path || '').trim() || null,
    summary: String(value.summary || '').trim(),
    result_digest: resultDigest,
    error: String(value.error || '').trim(),
    ...(value.created_at != null ? { created_at: String(value.created_at || '') } : {}),
    ...(value.action_updated_at != null || value.updated_at != null
      ? { updated_at: String(value.action_updated_at || value.updated_at || '') } : {}),
    ...(value.confirmed_at != null ? { confirmed_at: String(value.confirmed_at || '') } : {}),
    ...(value.started_at != null ? { started_at: String(value.started_at || '') } : {}),
    ...(value.completed_at != null ? { completed_at: String(value.completed_at || '') } : {}),
  };
};

export const normalizeExecutionSessionSummary = (value: any): ExecutionSessionSummary | null => {
  if (!value || typeof value !== 'object') return null;
  const sessionId = String(value.session_id || '').trim();
  if (!sessionId) return null;
  const stepsTotal = Number(value.steps_total || 0);
  const checkpointsTotal = Number(value.checkpoints_total || 0);
  const plannedStepsTotal = Number(value.planned_steps_total || 0);
  const plannedSteps = Array.isArray(value.planned_steps)
    ? value.planned_steps.map(normalizeExecutionPlanStepSummary).filter(Boolean) as ExecutionPlanStepSummary[]
    : [];
  const lastStep = value.last_step && typeof value.last_step === 'object'
    ? {
        ...(String(value.last_step.step_id || '').trim() ? { step_id: String(value.last_step.step_id).trim() } : {}),
        ...(String(value.last_step.title || '').trim() ? { title: String(value.last_step.title).trim() } : {}),
        ...(String(value.last_step.status || '').trim() ? { status: String(value.last_step.status).trim() } : {}),
        ...(String(value.last_step.summary || '').trim() ? { summary: String(value.last_step.summary).trim() } : {}),
      }
    : null;
  const lastCheckpoint = value.last_checkpoint && typeof value.last_checkpoint === 'object'
    ? {
        ...(String(value.last_checkpoint.checkpoint_id || '').trim() ? { checkpoint_id: String(value.last_checkpoint.checkpoint_id).trim() } : {}),
        ...(String(value.last_checkpoint.path || '').trim() ? { path: String(value.last_checkpoint.path).trim() } : {}),
        ...(String(value.last_checkpoint.output_path || '').trim() ? { output_path: String(value.last_checkpoint.output_path).trim() } : {}),
        ...(String(value.last_checkpoint.created_at || '').trim() ? { created_at: String(value.last_checkpoint.created_at).trim() } : {}),
      }
    : null;
  const lastDispatch = value.last_dispatch && typeof value.last_dispatch === 'object'
    ? {
        ...(String(value.last_dispatch.celery_id || '').trim() ? { celery_id: String(value.last_dispatch.celery_id).trim() } : {}),
        ...(value.last_dispatch.requested_at != null ? { requested_at: String(value.last_dispatch.requested_at || '') } : {}),
        ...(value.last_dispatch.reason != null ? { reason: String(value.last_dispatch.reason || '') } : {}),
        ...(value.last_dispatch.step_index != null ? { step_index: Number(value.last_dispatch.step_index || 0) } : {}),
        ...(value.last_dispatch.step_title != null ? { step_title: String(value.last_dispatch.step_title || '') } : {}),
        ...(value.last_dispatch.status != null ? { status: String(value.last_dispatch.status || '') } : {}),
      }
    : null;
  const server = value.server && typeof value.server === 'object'
    ? {
        ...(String(value.server.backend || '').trim() ? { backend: String(value.server.backend).trim() } : {}),
        ...(value.server.pid != null ? { pid: Number(value.server.pid || 0) } : {}),
        ...(typeof value.server.alive === 'boolean' ? { alive: value.server.alive } : {}),
        ...(String(value.server.runtime_dir || '').trim() ? { runtime_dir: String(value.server.runtime_dir).trim() } : {}),
        ...(String(value.server.log_path || '').trim() ? { log_path: String(value.server.log_path).trim() } : {}),
      }
    : null;
  const lastIncrementalTurn = value?.last_incremental_turn && typeof value.last_incremental_turn === 'object'
    ? {
        turn: Number(value.last_incremental_turn.turn || 0),
        phase: String(value.last_incremental_turn.phase || '').trim(),
        status: String(value.last_incremental_turn.status || '').trim(),
        ...(value.last_incremental_turn.step_index != null && Number(value.last_incremental_turn.step_index || 0) > 0
          ? { step_index: Number(value.last_incremental_turn.step_index || 0) }
          : {}),
        ...(String(value.last_incremental_turn.step_title || '').trim()
          ? { step_title: String(value.last_incremental_turn.step_title).trim() }
          : {}),
        ...(String(value.last_incremental_turn.error || '').trim()
          ? { error: String(value.last_incremental_turn.error).trim() }
          : {}),
        ...(String(value.last_incremental_turn.code || '').trim()
          ? { code: String(value.last_incremental_turn.code) }
          : {}),
        ...(String(value.last_incremental_turn.stdout || '').trim()
          ? { stdout: String(value.last_incremental_turn.stdout) }
          : {}),
      }
    : null;
  const normalizedActions = Array.isArray(value?.actions)
    ? value.actions
      .map(normalizeExecutionSessionAction)
      .filter(Boolean) as ExecutionSessionAction[]
    : [];
  const selectedActionId = String(value?.selected_action_id || '').trim();
  const normalizedCurrentAction = normalizeExecutionSessionAction(value?.current_action);
  const currentAction = normalizedCurrentAction
    || normalizedActions.find((action) => action.action_id === selectedActionId)
    || normalizedActions[normalizedActions.length - 1]
    || null;
  const actions = normalizedActions.length > 0
    ? normalizedActions
    : (currentAction ? [currentAction] : []);
  const runtimeSlots = Array.isArray(value?.runtime_slots)
    ? value.runtime_slots
      .filter((slot: any) => slot && typeof slot === 'object' && String(slot.slot_id || slot.run_id || '').trim() && String(slot.action_id || '').trim())
      .map((slot: any) => ({
        slot_id: String(slot.slot_id || slot.run_id).trim(),
        action_id: String(slot.action_id).trim(),
        execution_session_id: String(slot.execution_session_id || sessionId).trim(),
        specialist_instance_id: String(slot.specialist_instance_id || '').trim() || null,
        slot_units: Math.max(1, Number(slot.slot_units || 1)),
        status: String(slot.status || 'reserved').trim(),
        reserved_at: String(slot.reserved_at || '').trim() || null,
        started_at: String(slot.started_at || '').trim() || null,
        dispatch_id: String(slot.dispatch_id || '').trim() || null,
      }))
    : [];

  return {
    session_id: sessionId,
    ...(value.roster_entry_id ? { roster_entry_id: String(value.roster_entry_id) } : {}),
    ...(value.worker_name ? { worker_name: String(value.worker_name) } : {}),
    worker_id: Number(value.worker_id || 0),
    worker_type: String(value.worker_type || '').trim(),
    language: String(value.language || '').trim(),
    status: String(value.status || '').trim(),
    ...(value.current_step_id != null ? { current_step_id: String(value.current_step_id || '') } : {}),
    ...(value.last_activity_at != null ? { last_activity_at: String(value.last_activity_at || '') } : {}),
    ...(String(value.last_error || '').trim() ? { last_error: String(value.last_error).trim() } : {}),
    ...(actions.length > 0 ? { actions } : {}),
    ...(value.focused === true ? { focused: true } : {}),
    active_action_ids: Array.isArray(value?.active_action_ids)
      ? value.active_action_ids.map((item: any) => String(item || '').trim()).filter(Boolean)
      : actions
        .filter((action) => ['awaiting_confirmation', 'confirmed', 'queued_resources', 'queued', 'running', 'reviewing'].includes(String(action.status || '').trim().toLowerCase()))
        .map((action) => action.action_id),
    ...(selectedActionId ? { selected_action_id: selectedActionId } : {}),
    ...(Array.isArray(value.runtime_slots) ? { runtime_slots: runtimeSlots } : {}),
    runtime_slot_capacity: Math.max(1, Number(value?.runtime_slot_capacity || 2)),
    ...(currentAction ? { current_action: currentAction } : {}),
    steps_total: Number.isFinite(stepsTotal) ? stepsTotal : 0,
    checkpoints_total: Number.isFinite(checkpointsTotal) ? checkpointsTotal : 0,
    planned_steps_total: Number.isFinite(plannedStepsTotal) ? plannedStepsTotal : 0,
    planned_steps: plannedSteps.slice(0, 12),
    ...(String(value.plan_execution_mode || '').trim() ? { plan_execution_mode: String(value.plan_execution_mode).trim() } : {}),
    ...(normalizeSessionStepRef(value.active_planned_step) ? { active_planned_step: normalizeSessionStepRef(value.active_planned_step)! } : {}),
    ...(normalizeSessionStepRef(value.last_completed_planned_step) ? { last_completed_planned_step: normalizeSessionStepRef(value.last_completed_planned_step)! } : {}),
    ...(normalizeSessionStepRef(value.last_failed_planned_step) ? { last_failed_planned_step: normalizeSessionStepRef(value.last_failed_planned_step)! } : {}),
    ...(normalizeSessionStepRef(value.resume_recommended_step) ? { resume_recommended_step: normalizeSessionStepRef(value.resume_recommended_step)! } : {}),
    ...(lastDispatch && Object.keys(lastDispatch).length > 0 ? { last_dispatch: lastDispatch } : {}),
    ...(server && Object.keys(server).length > 0 ? { server } : {}),
    ...(value?.incremental_turn_counter != null ? { incremental_turn_counter: Number(value.incremental_turn_counter || 0) } : {}),
    ...(lastIncrementalTurn && lastIncrementalTurn.turn > 0 && lastIncrementalTurn.phase && lastIncrementalTurn.status
      ? { last_incremental_turn: lastIncrementalTurn }
      : {}),
    ...(lastStep && Object.keys(lastStep).length > 0 ? { last_step: lastStep } : {}),
    ...(lastCheckpoint && Object.keys(lastCheckpoint).length > 0 ? { last_checkpoint: lastCheckpoint } : {}),
  };
};

export const normalizeExecutionSessionDetails = (value: any): ExecutionSessionDetails | null => {
  const summary = normalizeExecutionSessionSummary(value);
  if (!summary) return null;
  const steps = Array.isArray(value?.steps)
    ? value.steps
        .filter((row: any) => row && typeof row === 'object')
        .map((row: any) => ({
          step_id: String(row.step_id || '').trim(),
          counter: Number(row.counter || 0),
          title: String(row.title || '').trim(),
          status: String(row.status || '').trim(),
          ...(String(row.summary || '').trim() ? { summary: String(row.summary).trim() } : {}),
          ...(String(row.error || '').trim() ? { error: String(row.error).trim() } : {}),
          ...(row.started_at != null ? { started_at: String(row.started_at || '') } : {}),
          ...(row.finished_at != null ? { finished_at: String(row.finished_at || '') } : {}),
          ...(row.checkpoint_id != null ? { checkpoint_id: String(row.checkpoint_id || '') } : {}),
        }))
        .filter((row: ExecutionSessionStepDetail) => !!row.step_id && !!row.title)
    : [];
  const checkpoints = Array.isArray(value?.checkpoints)
    ? value.checkpoints
        .filter((row: any) => row && typeof row === 'object')
        .map((row: any) => ({
          checkpoint_id: String(row.checkpoint_id || '').trim(),
          ...(String(row.label || '').trim() ? { label: String(row.label).trim() } : {}),
          ...(String(row.path || '').trim() ? { path: String(row.path).trim() } : {}),
          ...(String(row.output_path || '').trim() ? { output_path: String(row.output_path).trim() } : {}),
          ...(row.created_at != null ? { created_at: String(row.created_at || '') } : {}),
        }))
        .filter((row: ExecutionSessionCheckpointDetail) => !!row.checkpoint_id)
    : [];
  const loadedObjects = Array.isArray(value?.loaded_objects)
    ? value.loaded_objects.map((item: any) => String(item || '').trim()).filter(Boolean)
    : [];
  const incrementalTurns = Array.isArray(value?.incremental_turns)
    ? value.incremental_turns
        .filter((row: any) => row && typeof row === 'object')
        .map((row: any) => ({
          turn: Number(row.turn || 0),
          phase: String(row.phase || '').trim(),
          status: String(row.status || '').trim(),
          ...(row.step_index != null && Number(row.step_index || 0) > 0 ? { step_index: Number(row.step_index || 0) } : {}),
          ...(String(row.step_title || '').trim() ? { step_title: String(row.step_title).trim() } : {}),
          ...(String(row.error || '').trim() ? { error: String(row.error).trim() } : {}),
          ...(String(row.code || '').trim() ? { code: String(row.code) } : {}),
          ...(String(row.stdout || '').trim() ? { stdout: String(row.stdout) } : {}),
        }))
        .filter((row: ExecutionSessionIncrementalTurn) => row.turn > 0 && !!row.phase && !!row.status)
    : [];
  const lastIncrementalTurn = value?.last_incremental_turn && typeof value.last_incremental_turn === 'object'
    ? {
        turn: Number(value.last_incremental_turn.turn || 0),
        phase: String(value.last_incremental_turn.phase || '').trim(),
        status: String(value.last_incremental_turn.status || '').trim(),
        ...(value.last_incremental_turn.step_index != null && Number(value.last_incremental_turn.step_index || 0) > 0
          ? { step_index: Number(value.last_incremental_turn.step_index || 0) }
          : {}),
        ...(String(value.last_incremental_turn.step_title || '').trim()
          ? { step_title: String(value.last_incremental_turn.step_title).trim() }
          : {}),
        ...(String(value.last_incremental_turn.error || '').trim()
          ? { error: String(value.last_incremental_turn.error).trim() }
          : {}),
        ...(String(value.last_incremental_turn.code || '').trim()
          ? { code: String(value.last_incremental_turn.code) }
          : {}),
        ...(String(value.last_incremental_turn.stdout || '').trim()
          ? { stdout: String(value.last_incremental_turn.stdout) }
          : {}),
      }
    : null;
  const runtimeHeartbeat = value?.runtime_heartbeat && typeof value.runtime_heartbeat === 'object'
    ? {
        ...(value.runtime_heartbeat.updated_at != null ? { updated_at: Number(value.runtime_heartbeat.updated_at || 0) } : {}),
        ...(value.runtime_heartbeat.pid != null ? { pid: Number(value.runtime_heartbeat.pid || 0) } : {}),
        ...(String(value.runtime_heartbeat.status || '').trim() ? { status: String(value.runtime_heartbeat.status).trim() } : {}),
        ...(String(value.runtime_heartbeat.cwd || '').trim() ? { cwd: String(value.runtime_heartbeat.cwd).trim() } : {}),
        ...(String(value.runtime_heartbeat.python_version || '').trim() ? { python_version: String(value.runtime_heartbeat.python_version).trim() } : {}),
        ...(value.runtime_heartbeat.object_count != null ? { object_count: Number(value.runtime_heartbeat.object_count || 0) } : {}),
        ...(String(value.runtime_heartbeat.last_request_id || '').trim() ? { last_request_id: String(value.runtime_heartbeat.last_request_id).trim() } : {}),
        ...(String(value.runtime_heartbeat.last_error || '').trim() ? { last_error: String(value.runtime_heartbeat.last_error).trim() } : {}),
      }
    : null;
  const runtimeProbe = value?.runtime_probe && typeof value.runtime_probe === 'object'
    ? {
        ...(value.runtime_probe.cwd != null ? { cwd: String(value.runtime_probe.cwd || '') } : {}),
        ...(value.runtime_probe.python_version != null ? { python_version: String(value.runtime_probe.python_version || '') } : {}),
        ...(Array.isArray(value.runtime_probe.loaded_objects)
          ? { loaded_objects: value.runtime_probe.loaded_objects.map((item: any) => String(item || '').trim()).filter(Boolean) }
          : {}),
        ...(Array.isArray(value.runtime_probe.objects)
          ? {
              objects: value.runtime_probe.objects
                .filter((row: any) => row && typeof row === 'object')
                .map((row: any) => ({
                  ...(String(row.name || '').trim() ? { name: String(row.name).trim() } : {}),
                  ...(String(row.type || '').trim() ? { type: String(row.type).trim() } : {}),
                  ...(String(row.summary || '').trim() ? { summary: String(row.summary).trim() } : {}),
                  ...(row.size != null ? { size: Number(row.size || 0) } : {}),
                  ...(row.shape != null ? { shape: row.shape } : {}),
                  ...(Array.isArray(row.preview_lines)
                    ? { preview_lines: row.preview_lines.map((line: any) => String(line || '')) }
                    : {}),
                })),
            }
          : {}),
      }
    : null;

  return {
    ...summary,
    ...(value?.created_at != null ? { created_at: String(value.created_at || '') } : {}),
    ...(value?.updated_at != null ? { updated_at: String(value.updated_at || '') } : {}),
    ...(String(value?.working_dir || '').trim() ? { working_dir: String(value.working_dir).trim() } : {}),
    ...(String(value?.runtime_mode || '').trim() ? { runtime_mode: String(value.runtime_mode).trim() } : {}),
    loaded_objects: loadedObjects,
    ...(value?.incremental_turn_counter != null ? { incremental_turn_counter: Number(value.incremental_turn_counter || 0) } : {}),
    ...(lastIncrementalTurn && lastIncrementalTurn.turn > 0 && lastIncrementalTurn.phase && lastIncrementalTurn.status
      ? { last_incremental_turn: lastIncrementalTurn }
      : {}),
    ...(incrementalTurns.length > 0 ? { incremental_turns: incrementalTurns } : {}),
    ...(runtimeHeartbeat ? { runtime_heartbeat: runtimeHeartbeat } : {}),
    ...(runtimeProbe ? { runtime_probe: runtimeProbe } : {}),
    ...(String(value?.runtime_probe_warning || '').trim() ? { runtime_probe_warning: String(value.runtime_probe_warning).trim() } : {}),
    steps,
    checkpoints,
  };
};

const actionLifecycleRank: Record<string, number> = {
  awaiting_confirmation: 0,
  confirmed: 1,
  queued_resources: 2,
  queued: 2,
  running: 3,
  reviewing: 4,
  completed: 5,
  needs_attention: 5,
  failed: 5,
  cancelled: 5,
};

const actionExecutionRank: Record<string, number> = {
  pending: 0,
  running: 1,
  succeeded: 2,
  failed: 2,
  cancelled: 2,
};

const actionResultRank: Record<string, number> = {
  not_reviewed: 0,
  reviewing: 1,
  conclusive: 2,
  partial: 2,
  needs_attention: 2,
};

const toolCallStatusRank: Record<string, number> = {
  running: 0,
  completed: 1,
  failed: 1,
};

const pickForwardStatus = (
  previous: string | null | undefined,
  incoming: string | null | undefined,
  ranks: Record<string, number>,
): string => {
  const previousStatus = String(previous || '').trim().toLowerCase();
  const incomingStatus = String(incoming || '').trim().toLowerCase();
  if (!previousStatus) return incomingStatus;
  if (!incomingStatus) return previousStatus;
  return (ranks[incomingStatus] ?? 0) >= (ranks[previousStatus] ?? 0)
    ? incomingStatus
    : previousStatus;
};

const snapshotTime = (value: string | null | undefined): number => {
  const raw = String(value || '').trim();
  if (!raw) return 0;
  const numeric = Number(raw);
  if (Number.isFinite(numeric) && numeric > 0) return numeric;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : 0;
};

const mergeToolCalls = (
  previous: ExecutionActionToolCall[] | null | undefined,
  incoming: ExecutionActionToolCall[] | null | undefined,
): ExecutionActionToolCall[] => {
  const calls = new Map<string, ExecutionActionToolCall>();
  (previous || []).forEach((call) => {
    calls.set(String(call.call_id || `sequence:${call.sequence}`), call);
  });
  (incoming || []).forEach((call) => {
    const key = String(call.call_id || `sequence:${call.sequence}`);
    const existing = calls.get(key);
    if (!existing) {
      calls.set(key, call);
      return;
    }
    calls.set(key, {
      ...existing,
      ...call,
      status: pickForwardStatus(existing.status, call.status, toolCallStatusRank),
      result: String(call.result || '').length >= String(existing.result || '').length
        ? call.result
        : existing.result,
      exit_code: call.exit_code ?? existing.exit_code,
      started_at: call.started_at || existing.started_at,
      completed_at: call.completed_at || existing.completed_at,
    });
  });
  return [...calls.values()].sort((left, right) => (
    Number(left.sequence || 0) - Number(right.sequence || 0)
  ));
};

/** Reconcile lifecycle independently of payload size; never carry evidence across runs. */
export const reconcileExecutionActionSnapshots = (
  previous: ExecutionSessionAction | null | undefined,
  incoming: ExecutionSessionAction | null | undefined,
): ExecutionSessionAction | null => {
  if (!previous) return incoming || null;
  if (!incoming) return previous;
  if (previous.action_id === incoming.action_id) {
    if (Number(incoming.version || 0) < Number(previous.version || 0)) return previous;
    if (Number(incoming.version || 0) > Number(previous.version || 0)) return incoming;
    const previousRun = String(previous.execution_run_id || previous.dispatch_id || '');
    const incomingRun = String(incoming.execution_run_id || incoming.dispatch_id || '');
    const actionTime = (action: ExecutionSessionAction) => Math.max(
      ...[action.updated_at, action.completed_at, action.started_at, action.confirmed_at, action.created_at]
        .map(snapshotTime),
    );
    if (previousRun !== incomingRun) {
      // An awaiting-confirmation snapshot may predate run allocation. It has no
      // authority to erase the run or copy prior results into a new attempt.
      if (!previousRun) return incoming;
      if (!incomingRun) return previous;
      const attemptDelta = Number(incoming.attempt_no || 0) - Number(previous.attempt_no || 0);
      if (attemptDelta) return attemptDelta > 0 ? incoming : previous;
      return actionTime(incoming) >= actionTime(previous) ? incoming : previous;
    }
    const newer = actionTime(incoming) >= actionTime(previous) ? incoming : previous;
    const older = newer === incoming ? previous : incoming;
    return {
      ...older,
      ...newer,
      status: pickForwardStatus(older.status, newer.status, actionLifecycleRank),
      execution_status: pickForwardStatus(
        older.execution_status,
        newer.execution_status,
        actionExecutionRank,
      ),
      result_status: pickForwardStatus(older.result_status, newer.result_status, actionResultRank),
      tool_calls: mergeToolCalls(older.tool_calls, newer.tool_calls),
      output_files: [...new Set([...(previous.output_files || []), ...(incoming.output_files || [])])],
      result_digest: {
        ...(older.result_digest || {}),
        ...(newer.result_digest || {}),
      },
      summary: newer.summary || older.summary,
      error: newer.error || older.error,
    };
  }

  const previousCreatedAt = snapshotTime(previous.created_at);
  const incomingCreatedAt = snapshotTime(incoming.created_at);
  if (previousCreatedAt && incomingCreatedAt && previousCreatedAt > incomingCreatedAt) {
    return previous;
  }
  return incoming;
};

const mergeDetailRows = <T extends Record<string, any>>(
  previous: T[] | null | undefined,
  incoming: T[] | null | undefined,
  identity: (row: T) => string,
): T[] => {
  const rows = new Map<string, T>();
  (previous || []).forEach((row) => rows.set(identity(row), row));
  (incoming || []).forEach((row) => {
    const key = identity(row);
    rows.set(key, rows.has(key) ? { ...rows.get(key)!, ...row } : row);
  });
  return [...rows.values()];
};

/**
 * Merge a delayed HTTP snapshot with newer realtime Session state.
 * Snapshots for the same action/run retain evidence and forward lifecycle;
 * a new plan version or execution run replaces the prior run's evidence.
 */
export const mergeExecutionSessionSnapshots = <T extends ExecutionSessionSummary>(
  previous: T | null | undefined,
  incoming: T,
): T => {
  if (!previous || previous.session_id !== incoming.session_id) return incoming;

  const previousAction = previous.current_action || null;
  const incomingAction = incoming.current_action || null;
  const actionRows = new Map<string, ExecutionSessionAction>();
  const mergeActionRow = (action: ExecutionSessionAction | null | undefined) => {
    if (!action?.action_id) return;
    const existing = actionRows.get(action.action_id);
    actionRows.set(
      action.action_id,
      existing ? reconcileExecutionActionSnapshots(existing, action)! : action,
    );
  };
  (previous.actions || []).forEach(mergeActionRow);
  mergeActionRow(previousAction);
  (incoming.actions || []).forEach(mergeActionRow);
  mergeActionRow(incomingAction);
  const selectedActionId = String(
    incoming.selected_action_id
    || incomingAction?.action_id
    || previous.selected_action_id
    || previousAction?.action_id
    || '',
  ).trim();
  const mergedAction = actionRows.get(selectedActionId)
    || incomingAction
    || previousAction;
  const mergedActions = [...actionRows.values()].sort((left, right) => (
    snapshotTime(left.created_at) - snapshotTime(right.created_at)
  ));
  const mergedActionIsTerminal = new Set([
    'completed',
    'needs_attention',
    'failed',
    'cancelled',
  ]).has(String(mergedAction?.status || '').trim().toLowerCase());
  const previousDetails = previous as unknown as Partial<ExecutionSessionDetails>;
  const incomingDetails = incoming as unknown as Partial<ExecutionSessionDetails>;
  const merged: Record<string, any> = {
    ...previous,
    ...incoming,
    status: mergedActionIsTerminal
      ? (incoming.status || previous.status)
      : mergedAction && previousAction && incomingAction
        ? pickForwardStatus(previous.status, incoming.status, actionLifecycleRank)
      : (incoming.status || previous.status),
    current_action: mergedAction,
    actions: mergedActions,
    active_action_ids: incoming.focused ? incoming.active_action_ids : mergedActions
      .filter((action) => ['awaiting_confirmation', 'confirmed', 'queued_resources', 'queued', 'running', 'reviewing'].includes(String(action.status || '').trim().toLowerCase()))
      .map((action) => action.action_id),
    selected_action_id: selectedActionId || undefined,
    runtime_slots: snapshotTime(incoming.last_activity_at) >= snapshotTime(previous.last_activity_at)
      ? (incoming.runtime_slots || previous.runtime_slots || [])
      : (previous.runtime_slots || incoming.runtime_slots || []),
    runtime_slot_capacity: Math.max(
      Number(previous.runtime_slot_capacity || 0),
      Number(incoming.runtime_slot_capacity || 0),
      1,
    ),
    steps_total: Math.max(Number(previous.steps_total || 0), Number(incoming.steps_total || 0)),
    checkpoints_total: Math.max(Number(previous.checkpoints_total || 0), Number(incoming.checkpoints_total || 0)),
    planned_steps_total: Math.max(Number(previous.planned_steps_total || 0), Number(incoming.planned_steps_total || 0)),
    planned_steps: (incoming.planned_steps || []).length >= (previous.planned_steps || []).length
      ? incoming.planned_steps
      : previous.planned_steps,
    last_activity_at: snapshotTime(incoming.last_activity_at) >= snapshotTime(previous.last_activity_at)
      ? incoming.last_activity_at
      : previous.last_activity_at,
  };

  if (previousDetails.steps || incomingDetails.steps) {
    merged.steps = mergeDetailRows(
      previousDetails.steps,
      incomingDetails.steps,
      (row) => String(row.step_id || ''),
    );
  }
  if (previousDetails.checkpoints || incomingDetails.checkpoints) {
    merged.checkpoints = mergeDetailRows(
      previousDetails.checkpoints,
      incomingDetails.checkpoints,
      (row) => String(row.checkpoint_id || ''),
    );
  }
  return merged as T;
};

/** Preserve local/runtime chat rows while a delayed history response arrives. */
export const mergeWorkerChatMessages = (
  persisted: WorkerChatMessage[] | null | undefined,
  live: WorkerChatMessage[] | null | undefined,
): WorkerChatMessage[] => {
  const rows = new Map<string, { message: WorkerChatMessage; order: number }>();
  [...(persisted || []), ...(live || [])].forEach((message, order) => {
    const id = String(message.id || '').trim();
    if (!id) return;
    const existing = rows.get(id);
    rows.set(id, {
      message: existing ? { ...existing.message, ...message } : message,
      order: existing?.order ?? order,
    });
  });
  return [...rows.values()]
    .sort((left, right) => (
      Number(left.message.timestamp || 0) - Number(right.message.timestamp || 0)
      || left.order - right.order
    ))
    .map((row) => row.message);
};

export const createMessage = (entry: Message): Message => entry;

export const makeEmptyWorkerChatSession = (): WorkerChatSessionState => ({
  messages: [],
  assignedTasks: [],
  scriptSnippet: '',
  contextTokens: null,
  loading: false,
  sending: false,
  activeRun: null,
  loaded: false,
  error: '',
});

export const summarizeWorkerRuntimeChatEvent = (
  payload: any,
): { stage: 'coding' | 'running' | 'success' | 'error' | 'info'; content: string; messageType?: 'chat' | 'runtime'; dedupe?: boolean } | null => {
  const logType = String(payload?.type || '').trim().toLowerCase();
  const rawContent = String(payload?.content || '').trim();
  const lowerContent = rawContent.toLowerCase();
  const eventType = String(payload?.event_type || payload?.data?.event_type || '').trim().toLowerCase();
  if (logType === 'task_deleted' || eventType === 'task_deleted') {
    return {
      stage: 'info',
      content: rawContent || 'Task deleted by user. Treat the task card as inactive unless the user restores or replans it.',
      messageType: 'runtime',
      dedupe: false,
    };
  }
  if (logType === 'stream_chunk') {
    try {
      const parsed = JSON.parse(rawContent);
      const actionType = String(parsed?.action_type || '').trim().toLowerCase();
      if (actionType === 'complete_task') {
        const finalSummary = String(parsed?.final_summary || parsed?.thought || '').trim();
        if (finalSummary) return { stage: 'success', content: finalSummary, messageType: 'chat' };
      }
    } catch {
      // Ignore partial/non-JSON stream chunks; they are console material, not chat copy.
    }
    return null;
  }
  if (logType === 'done') return null;
  if (logType === 'error') return { stage: 'error', content: rawContent ? `Execution failed: ${rawContent}` : 'Execution failed.' };
  if (logType !== 'log') return null;
  if (lowerContent.includes('generating execution plan')) return { stage: 'coding', content: 'Generating code...' };
  if (/^running\s+/i.test(rawContent)) return { stage: 'running', content: rawContent.endsWith('...') ? rawContent : `${rawContent}...` };
  if (/^attempt\s+\d+\/\d+/i.test(rawContent)) return { stage: 'info', content: rawContent };
  if (lowerContent.includes('package install failed') || lowerContent.includes('package already present') || lowerContent.includes('install')) {
    return { stage: 'info', content: rawContent };
  }
  return null;
};

export const compressScriptSnippet = (rawText: string, maxLines = 40, maxChars = 2600): string => {
  const text = String(rawText || '').trim();
  if (!text) return '';
  const lines = text.split('\n');
  const clippedLines = lines.slice(0, maxLines);
  let clipped = clippedLines.join('\n');
  if (clipped.length > maxChars) {
    clipped = `${clipped.slice(0, maxChars).trimEnd()}\n...`;
  }
  const omitted = Math.max(0, lines.length - clippedLines.length);
  if (omitted > 0) {
    clipped = `${clipped}\n# ... (${omitted} more lines omitted)`;
  }
  return clipped;
};

export const inferConsoleBlockTitle = (rawCode: string): string => {
  const lines = String(rawCode || '')
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => !!line && !line.startsWith('#'));
  const firstLine = lines[0] || '';
  if (!firstLine) return 'Console Block';
  return firstLine.length > 72 ? `${firstLine.slice(0, 72).trimEnd()}...` : firstLine;
};
