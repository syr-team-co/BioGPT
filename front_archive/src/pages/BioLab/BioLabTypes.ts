export interface ContextTokenStats {
  current: number;
  budget: number;
  system?: number;
  messages?: number;
  history?: number;
  compacted?: boolean;
}

export interface ExecutionLog {
  type:
    | "log"
    | "code"
    | "error"
    | "done"
    | "stdout"
    | "stderr"
    | "stream_chunk"
    | "react_thought"
    | "react_code"
    | "react_result"
    | "tool_call_started"
    | "tool_call_completed"
    | "tool_call_failed";
  content: string;
  timestamp: string;
}

export interface ReactCell {
  turnNumber: number;
  title: string;
  thought: string;
  code: string;
  filename: string;
  stdout: string;
  stderr: string;
  error: string;
  traceback: string;
  status: "running" | "success" | "error";
}

export interface ExecutionConsoleEntry {
  id: string;
  role: "input" | "output" | "error" | "system";
  timestamp: string;
  title?: string;
  code?: string;
  stdout?: string;
  stderr?: string;
  error?: string;
  traceback?: string;
  objects?: Array<{
    name?: string;
    type?: string;
    summary?: string;
    preview_lines?: string[];
  }>;
}

export interface ExecutionPlanStepSummary {
  title: string;
  goal?: string;
  checkpoint_hint?: string;
}

export interface ExecutionSessionIncrementalTurn {
  turn: number;
  phase: string;
  status: string;
  step_index?: number;
  step_title?: string;
  error?: string;
  code?: string;
  stdout?: string;
}

export interface ExecutionActionPlanItem {
  title: string;
  description?: string;
  goal?: string;
}

export interface ExecutionActionCodeReference {
  title?: string;
  source_type?: string;
  locator?: string;
  version?: string;
  used_in_cells?: string[];
}

export interface ExecutionActionCodeProvenance {
  mode?: 'self_written' | 'referenced' | string;
  references?: ExecutionActionCodeReference[];
}

export interface ExecutionActionUserReference {
  reference_id: string;
  origin?: 'chat' | string;
  source_message_id?: string;
  source_chat_session_id?: string;
  purpose?: string;
  source?: 'upload' | 'pasted_text' | string;
  attachment_id?: string;
  name?: string;
  original_name?: string;
  path?: string;
  mounted_path?: string;
  text?: string;
  kind?: string;
  mime_type?: string;
  size_bytes?: number;
  sha256?: string;
}

export interface ExecutionActionNotebookCell {
  cell_id: string;
  order: number;
  purpose: string;
  language: string;
  code: string;
  expected_outputs?: string[];
}

export interface ExecutionActionStagedNotebook {
  version?: number;
  hash?: string;
  path?: string;
  cells: ExecutionActionNotebookCell[];
}

export interface ExecutionActionOutputFile {
  name?: string;
  path: string;
  relative_path?: string;
  directory?: string;
  media_type?: string;
  size_bytes?: number;
  previewable?: boolean;
}

export interface ExecutionActionOutputBundle {
  root_path?: string;
  exists?: boolean;
  file_count?: number;
  directory_count?: number;
  total_size_bytes?: number;
  files?: ExecutionActionOutputFile[];
  artifacts?: Array<ExecutionActionOutputFile | string>;
  directories?: string[];
  truncated?: boolean;
}

export interface ExecutionActionArtifactRef {
  input?: string;
  kind?: 'task_output' | 'project_input' | string;
  artifact_id?: string | null;
  path?: string | null;
  producer_action_id?: string | null;
  producer_execution_run_id?: string | null;
  availability?: 'planned' | 'produced' | 'available' | 'missing' | 'unavailable' | 'external' | string;
}

export interface ExecutionActionToolCall {
  skill_read?: { skill_id: string; display_name?: string; location?: string; read_complete?: boolean };
  call_id: string;
  sequence: number;
  tool: string;
  args: Record<string, any>;
  decision_summary?: string;
  status: 'running' | 'completed' | 'failed' | string;
  exit_code?: number | null;
  result?: string;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface ExecutionSessionAction {
  specialist_name?: string;
  activity?: {
    run_id: string;
    latest_call?: { call_id: string; sequence: number; tool: string; status: string; description?: string; exit_code?: number | null };
    last_completed_call?: { call_id: string; sequence: number; tool: string; status: string; description?: string; exit_code?: number | null };
  } | null;
  operations?: Array<'first_run' | 'append' | 'modify' | 'remove'>;
  last_completed?: { summary?: string; execution_run_id?: string };
  authority?: 'mapcore';
  project_id?: string;
  control_version?: number;
  runtime_active?: boolean;
  publication_status?: string;
  publication_error?: string;
  merged_into_action_id?: string;
  merged_sources?: Array<{ action_id: string; task_no: string }>;
  merge_review_status?: string;
  skill_warnings?: string[];
  task_root_dir?: string;
  execution_run_id?: string;
  execution_intent?: 'rerun' | 'resume' | 'revise';
  base_execution_run_id?: string;
  change_summary?: string;
  change_assessment?: import('./TaskRevisionUtils').TaskChangeAssessment;
  plan_version?: number;
  delivery_version?: number;
  draft_plan_version?: number;
  graph_baseline?: import('./TaskLineageUtils').TaskGraphBaseline | null;
  has_pending_plan?: boolean;
  task_file_error?: string;
  run_history?: Array<{ execution_run_id: string; source_action_id?: string; source_task_no?: string; attempt_no?: number; plan_version?: number; delivery_version?: number; version?: number; execution_intent?: string; status: string; result_status?: string; outputs_discarded?: boolean; output_dir?: string; summary?: string; change_summary?: string; created_at?: string; started_at?: string; completed_at?: string }>;
  action_id: string;
  version: number;
  task_no?: string;
  output_layout_version?: number;
  output_dir?: string;
  runtime_output_dir?: string;
  attempt_no?: number;
  replaces_action_id?: string | null;
  replacement_of?: {
    action_id: string;
    task_no: string;
    expected_action_version: number;
    status?: string;
    output_dir?: string;
    attempt_no?: number;
  } | null;
  status: 'awaiting_confirmation' | 'confirmed' | 'queued_resources' | 'queued' | 'running' | 'reviewing' | 'completed' | 'needs_attention' | 'failed' | 'cancelled' | string;
  title: string;
  instruction: string;
  execution_mode?: 'tool_loop' | 'frozen_notebook' | string;
  dependency_resolution_version?: number;
  action_hash?: string;
  inputs: string[];
  input_refs?: ExecutionActionArtifactRef[];
  dependencies?: string[];
  unmet_dependencies?: string[];
  dependency_status?: 'ready' | 'waiting_upstream' | string;
  expected_outputs: string[];
  planned_output_refs?: ExecutionActionArtifactRef[];
  actual_output_refs?: ExecutionActionArtifactRef[];
  completion_criteria: string[];
  target_milestone_ids?: string[];
  invalid_target_milestone_ids?: string[];
  project_map_completion_claim?: {
    status?: string;
    target_milestone_ids?: string[];
    claimed_milestone_ids?: string[];
    error?: string;
  } | null;
  specialist_plan?: ExecutionActionPlanItem[];
  execution_semantics?: {
    requirements: Array<{ text: string; source_quote?: string }>;
    advisory_steps: string[];
    assumptions: Array<{ text: string; check?: string }>;
    allowed_adjustments: string[];
  };
  evidence_sources?: Array<Record<string, unknown>>;
  handoff_summary?: { fact_count?: number; digest?: string };
  planned_skills?: ExecutionActionSkillBinding[];
  activated_skills?: ExecutionActionSkillBinding[];
  code_provenance?: ExecutionActionCodeProvenance | null;
  user_references?: ExecutionActionUserReference[];
  staged_notebook?: ExecutionActionStagedNotebook | null;
  tool_calls?: ExecutionActionToolCall[];
  tool_call_count?: number;
  execution_status?: 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled' | string;
  result_status?: 'not_reviewed' | 'conclusive' | 'partial' | 'needs_attention' | string;
  output_bundle?: ExecutionActionOutputBundle | null;
  proposal?: {
    specialist_plan?: ExecutionActionPlanItem[];
    planned_skills?: ExecutionActionSkillBinding[];
    code_provenance?: ExecutionActionCodeProvenance | null;
    staged_notebook?: ExecutionActionStagedNotebook | null;
  } | null;
  execution?: {
    execution_status?: string;
    runtime_summary?: string;
  } | null;
  review?: {
    result_status?: string;
    direct_answer?: string;
    key_findings?: string[];
    key_observations?: string[];
    limitations?: string[];
    next_step?: string;
  } | null;
  risk_level: 'readonly' | 'standard' | 'mutating' | 'high' | string;
  resource_request?: {
    resource_class?: string;
    slot_units?: number;
    exclusive?: boolean;
  } | null;
  runtime_slot_id?: string | null;
  pause_requested?: boolean;
  cancel_requested?: boolean;
  pause_state?: 'running' | 'pausing' | 'paused' | 'releasing' | string;
  stop_requested_at?: string;
  pause_updated_at?: string | null;
  queue_reason?: string;
  confirmation_required?: boolean;
  dispatch_id?: string | null;
  output_files: string[];
  notebook_path?: string | null;
  summary?: string;
  result_digest?: {
    schema_version?: number;
    result_id?: string;
    action_id?: string;
    review_status?: string;
    direct_answer?: string;
    key_observations?: string[];
    evidence?: Array<{ claim?: string; source?: string; selector?: string }>;
    limitations?: string[];
    goal_status?: 'met' | 'partially_met' | 'not_met' | 'needs_review' | string;
    next_step?: string;
    artifacts?: string[];
    reviewed_at?: number;
  } | null;
  error?: string;
  created_at?: string | null;
  updated_at?: string | null;
  confirmed_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface ExecutionActionSkillBinding {
  location?: string;
  read_evidence?: boolean;
  skill_id: string;
  display_name?: string;
  reason?: string;
  description?: string;
  source_kind?: string;
  source_slug?: string;
}

export interface ExecutionRuntimeSlot {
  slot_id: string;
  action_id: string;
  execution_session_id?: string;
  specialist_instance_id?: string | null;
  slot_units: number;
  status: 'reserved' | 'running' | string;
  reserved_at?: string | null;
  started_at?: string | null;
  dispatch_id?: string | null;
}

export interface ExecutionSessionSummary {
  session_id: string;
  roster_entry_id?: string;
  worker_name?: string;
  task_id?: string | null;
  worker_id: number;
  worker_type: string;
  language: string;
  status: string;
  current_step_id?: string | null;
  last_activity_at?: string | null;
  last_error?: string;
  actions?: ExecutionSessionAction[];
  active_action_ids?: string[];
  selected_action_id?: string | null;
  runtime_slots?: ExecutionRuntimeSlot[];
  runtime_slot_capacity?: number;
  current_action?: ExecutionSessionAction | null;
  steps_total: number;
  checkpoints_total: number;
  planned_steps_total: number;
  planned_steps: ExecutionPlanStepSummary[];
  plan_execution_mode?: string;
  kernel_backend?: string | null;
  runtime_mode?: string | null;
  kernel_name?: string | null;
  active_planned_step?: {
    index?: number;
    title?: string;
    goal?: string;
  } | null;
  last_completed_planned_step?: {
    index?: number;
    title?: string;
    goal?: string;
  } | null;
  last_failed_planned_step?: {
    index?: number;
    title?: string;
    goal?: string;
  } | null;
  resume_recommended_step?: {
    index?: number;
    title?: string;
    goal?: string;
  } | null;
  last_dispatch?: {
    celery_id?: string | null;
    requested_at?: string | null;
    reason?: string | null;
    step_index?: number | null;
    step_title?: string | null;
    status?: string | null;
  } | null;
  server?: {
    backend?: string;
    pid?: number | null;
    alive?: boolean | null;
    runtime_dir?: string;
    log_path?: string;
  } | null;
  incremental_turn_counter?: number | null;
  last_incremental_turn?: ExecutionSessionIncrementalTurn | null;
  last_step?: {
    step_id?: string;
    title?: string;
    status?: string;
    summary?: string;
  } | null;
  last_checkpoint?: {
    checkpoint_id?: string;
    path?: string;
    output_path?: string;
    created_at?: string;
  } | null;
}

export interface ExecutionSessionStepDetail {
  step_id: string;
  counter: number;
  title: string;
  status: string;
  summary?: string;
  error?: string;
  started_at?: string | null;
  finished_at?: string | null;
  checkpoint_id?: string | null;
}

export interface ExecutionSessionCheckpointDetail {
  checkpoint_id: string;
  label?: string;
  path?: string;
  output_path?: string;
  created_at?: string | null;
}

export interface ExecutionSessionDetails extends ExecutionSessionSummary {
  created_at?: string | null;
  updated_at?: string | null;
  working_dir?: string;
  runtime_mode?: string;
  loaded_objects: string[];
  incremental_turn_counter?: number | null;
  last_incremental_turn?: ExecutionSessionIncrementalTurn | null;
  incremental_turns?: ExecutionSessionIncrementalTurn[];
  runtime_heartbeat?: {
    updated_at?: number;
    pid?: number;
    status?: string;
    cwd?: string;
    python_version?: string;
    object_count?: number;
    last_request_id?: string;
    last_error?: string;
  } | null;
  runtime_probe?: {
    cwd?: string | null;
    python_version?: string | null;
    loaded_objects?: string[];
    objects?: Array<{
      name?: string;
      type?: string;
      summary?: string;
      size?: number;
      shape?: any;
      preview_lines?: string[];
    }>;
  } | null;
  runtime_probe_warning?: string;
  steps: ExecutionSessionStepDetail[];
  checkpoints: ExecutionSessionCheckpointDetail[];
}

export interface ToolCallInfo {
  name: string;
  arguments: Record<string, any>;
  status: "calling" | "done";
  result?: string;
}

export interface SharePackFileRef {
  metaSource: string;
  importPackId?: string;
  sourceSha256?: string;
}

export interface Message {
  id: string;
  role: "boss" | "worker" | "system_notice";
  workerType?: string;
  workerName?: string;
  workerScopeKey?: string;
  content: string;
  timestamp: number;
  logs?: ExecutionLog[];
  toolCalls?: ToolCallInfo[];
  referencedTask?: TaskCardReference | null;
  taskId?: string;
  taskEvent?: "dispatched" | "completed" | "failed";
  /** Only set when role === 'system_notice' and notice_type === 'compaction' */
  compactionMeta?: {
    compactedCount: number;
    tokensBefore: number | string;
    tokensAfter: number | string;
  };
}

export interface TaskCardReference {
  node_id: string;
  label: string;
  status?: string;
  worker_type?: string;
  worker_name?: string;
  summary?: string;
  instruction?: string;
}

export interface WorkerProfile {
  worker_type: string;
  roster_entry_id?: string;
  worker_id?: number | string;
  worker_name?: string;
  persona_prompt: string;
  skills: string[];
  model?: string;
  status?: string;
  binding_source?: string;
  execution_session?: ExecutionSessionSummary | null;
  execution_session_details?: ExecutionSessionDetails | null;
}

export interface WorkerScopeRef {
  scopeKey: string;
  workerType: string;
  rosterEntryId?: string;
  workerId?: number;
  workerName?: string;
  bindingSource?: string;
  personaPrompt?: string;
}

export interface TaskInputManifestItem {
  id?: string;
  label?: string;
  kind?: 'file' | 'directory' | 'upstream_artifact' | 'data_requirement' | 'scientific_finding' | 'project_context';
  role?: string;
  source?: string;
  path?: string;
  producer_task_id?: string;
  finding_id?: string;
  required?: boolean;
  status?: 'found' | 'missing' | 'deferred' | 'declared';
  exists?: boolean | null;
  reason?: string;
}

export interface TaskInputManifest {
  schema_version?: number;
  task_id?: string;
  status?: 'ready' | 'partial' | 'missing';
  resolution_mode?: 'preview' | 'frozen' | 'reconstructed';
  items?: TaskInputManifestItem[];
  resolved_at?: number;
  frozen_at?: number;
  reconstruction_note?: string;
}

export interface TaskScientificResult {
  schema_version?: number;
  task_id?: string;
  task_uid?: string;
  task_no?: string;
  task_title?: string;
  question?: string;
  answer?: string;
  completion_state?: 'complete' | 'partial';
  completion_label?: string;
  completed_work_summary?: string;
  completed_work?: Array<{
    label?: string;
    path?: string;
  }>;
  artifact_count?: number;
  remaining_work_summary?: string;
  result_type?: 'analysis_result' | 'task_observation' | 'scientific_assessment' | 'technical_prerequisite';
  verdict?: 'pending_review' | 'supports' | 'challenges' | 'inconclusive' | 'new_finding' | 'technical_prerequisite';
  verdict_label?: string;
  evidence?: Array<{
    kind?: 'statement' | 'artifact';
    summary?: string;
    label?: string;
    path?: string;
    source_task_id?: string;
  }>;
  limitations?: string[];
  artifacts?: string[];
  finding_impact?: {
    finding_id?: string;
    relation?: 'supports' | 'challenges' | 'context' | 'new_candidate' | 'none';
    summary?: string;
  };
  next_action?: string;
  execution_summary?: string;
  completed_at?: number;
}

export interface StrategyNode {
  id: string;
  deleted?: boolean;
  type?: string;
  action_id?: string;
  action_version?: number;
  action_status?: string;
  pause_state?: string;
  pause_requested?: boolean;
  cancel_requested?: boolean;
  stop_requested_at?: string;
  delivery_version?: number;
  execution_session_id?: string;
  risk_level?: string;
  confirmation_required?: boolean;
  task_uid?: string;
  task_no?: string;
  task_title?: string;
  task_identity_version?: number;
  label: string;
  node_type?: string;
  worker_type: string;
  selected_roster_entry_id?: string;
  selected_worker_id?: number | string;
  selected_worker_name?: string;
  binding_locked?: boolean;
  instruction: string;
  inputs: string[];
  dependencies: string[];
  remediation?: {
    relation?: string;
    source_task_id?: string;
    source_task_uid?: string;
    source_task_no?: string;
    source_task_title?: string;
    source_review_id?: string;
    source_key?: string;
    gap_type?: string;
    task_aim_status?: string;
    depth?: number;
    status?: string;
  };
  step_name?: string;
  tool?: string;
  reasoning?: string;
  description?: string;
  code?: string;
  scientific_question?: string;
  objective?: string;
  method_hint?: string;
  completion_criteria?: string[];
  specialist_plan?: Array<ExecutionActionPlanItem | string>;
  planned_skills?: ExecutionActionSkillBinding[];
  activated_skills?: ExecutionActionSkillBinding[];
  code_provenance?: ExecutionActionCodeProvenance | null;
  staged_notebook?: ExecutionActionStagedNotebook | null;
  notebook_hash?: string | null;
  confirmed_notebook_hash?: string | null;
  execution_status?: string;
  result_status?: string;
  output_bundle?: ExecutionActionOutputBundle | null;
  result_digest?: ExecutionSessionAction['result_digest'];
  block_conditions?: string[];
  /**
   * Scientific planning state in the task DAG. This is intentionally separate
   * from `status`, which remains the execution/runtime state.
   */
  graph_state?: 'ready' | 'current' | 'candidate' | 'conditional' | 'blocked' | 'superseded' | 'completed';
  read_only?: boolean;
  start_condition?: string;
  skip_condition?: string;
  candidate_order?: number;
  certainty?: number;
  required_packages?: CapabilityRequirement[];
  required_skills?: CapabilityRequirement[];
  required_tools?: CapabilityRequirement[];
  capability_preflight?: CapabilityPreflight;
  runtime_dependency_setup?: RuntimeDependencySetup;
  contract_version?: number;
  contract_revision?: number;
  planner_mode?: {
    role?: string;
    source?: string;
    can_execute?: boolean;
    user_confirmation_required?: boolean;
  };
  execution_mode?: {
    role?: string;
    preflight_required?: boolean;
    can_execute_after_user_confirmation?: boolean;
  };
  outputs?: string[];
  expected_outputs?: string[];
  output_dir?: string;
  status?: "proposed" | "accepted" | "idle" | "queued" | "running" | "success" | "done" | "error" | "blocked" | "cancelled" | "skipped";
  error_log?: string;
  execution_summary?: string;
  finding_summary?: FindingTaskUpdate;
  resolved_input_manifest?: TaskInputManifest;
  task_scientific_result?: TaskScientificResult;
  reference_links?: WorkflowReferenceLink[];
  hybrid_state?: string;
  sci_navi?: {
    mode?: string;
    session_id?: string;
    task_card_id?: string;
    contract_version?: number;
    contract_revision?: number;
  };
  user_confirmed?: boolean;
  confirmed_task_card_contract?: Record<string, any>;
}

export interface StrategyPlan {
  authority?: 'mapcore' | 'legacy';
  plan_name: string;
  team_roster?: WorkerProfile[];
  nodes: StrategyNode[];
  finding_summary?: FindingSummary;
  scientific_findings?: ScientificFindingsLedger;
  sci_navi?: SciNaviPlanState;
}

export interface SciNaviTaskCard {
  id: string;
  task_uid?: string;
  task_no?: string;
  task_title?: string;
  label?: string;
  status?: string;
  contract_version?: number;
  contract_revision?: number;
  scientific_question?: string;
  objective?: string;
  method_hint?: string;
  instruction?: string;
  completion_criteria?: string[];
  block_conditions?: string[];
  expected_outputs?: string[];
  inputs?: string[];
  remediation?: StrategyNode['remediation'];
  resolved_input_manifest?: TaskInputManifest;
  required_packages?: CapabilityRequirement[];
  required_skills?: CapabilityRequirement[];
  required_tools?: CapabilityRequirement[];
  capability_preflight?: CapabilityPreflight;
  runtime_dependency_setup?: RuntimeDependencySetup;
  target_worker?: {
    worker_type?: string;
    worker_id?: number;
    roster_entry_id?: string;
    worker_name?: string;
  };
  reference_links?: WorkflowReferenceLink[];
}

export interface WorkflowReferenceLink {
  reference_id?: string;
  workflow_id?: string;
  workflow_step_id?: string;
  relation?: string;
  adaptation_note?: string;
}

export interface WorkflowReferenceSummary {
  reference_id?: string;
  workflow_id?: string;
  version?: number;
  title?: string;
  goal?: string;
  import_mode?: 'method_reference' | 'protocol_constraint' | 'comparison';
  status?: string;
  selected_step_count?: number;
  mapping_counts?: Record<string, number>;
  imported_at?: string;
  snapshot_hash?: string;
}

export interface CapabilityRequirement {
  name: string;
  required?: boolean;
  reason?: string;
  language?: 'python' | 'r';
  version?: string;
}

export interface CapabilityCheckResult extends CapabilityRequirement {
  kind?: 'package' | 'skill' | 'tool';
  status?: 'found' | 'missing' | 'unknown';
  available_version?: string;
  path?: string;
  matched_skill_id?: string;
  source?: string;
  auto_installable?: boolean;
}

export interface CapabilityPreflight {
  schema_version?: number;
  status?: 'ready' | 'ready_after_install' | 'missing' | 'unknown';
  blocking?: boolean;
  checked_at?: number;
  check_mode?: 'inventory' | 'runtime';
  target_worker_id?: number;
  target_worker_name?: string;
  results?: CapabilityCheckResult[];
  missing_required?: string[];
  blocking_required?: string[];
  auto_install_packages?: CapabilityRequirement[];
  unknown?: string[];
  recommendations?: string[];
  runtime_error?: string;
}

export interface RuntimeDependencySetup {
  schema_version?: number;
  status?: 'scheduled' | 'installing' | 'ready' | 'failed' | string;
  task_id?: string;
  worker_id?: number;
  worker_name?: string;
  source_image?: string | null;
  installed_packages?: CapabilityRequirement[];
  skipped_packages?: CapabilityRequirement[];
  error?: string;
  started_at?: number;
  completed_at?: number;
  image_promotion?: {
    status?: 'pending' | 'saving' | 'saved' | 'skipped' | 'failed' | 'not_required' | string;
    source_image?: string | null;
    image_id?: string;
    requested_at?: number | null;
    resolved_at?: number;
    error?: string;
  };
}

export interface SciNaviReportDocument {
  report_id: string;
  version: number;
  version_label: string;
  title: string;
  path: string;
  media_type?: string;
  size_bytes?: number;
  sha256?: string;
  generated_at?: number;
  source_sync_key?: string;
  section_count?: number;
  referenced_finding_ids?: string[];
  referenced_workflow_ids?: string[];
}

export type ProjectObjectiveStatus =
  | 'proposed'
  | 'active'
  | 'needs_validation'
  | 'completed'
  | 'blocked'
  | 'revision_required'
  | 'unknown';

export interface ProjectObjectiveCriterionCheck {
  criterion?: string;
  status?: 'met' | 'partial' | 'unmet' | 'unknown';
  evidence_refs?: string[];
  note?: string;
}

export interface ProjectObjectiveDefinition {
  statement?: string;
  confirmation_status?: 'proposed' | 'confirmed' | 'revised' | 'legacy_inferred';
  completion_criteria?: string[];
  required_evidence?: string[];
  quality_requirements?: string[];
  scope_constraints?: string[];
  confirmed_at?: number;
}

export interface ProjectObjectiveAssessment {
  status?: ProjectObjectiveStatus;
  status_label?: string;
  rationale?: string;
  completion_percent?: number;
  criteria_checks?: ProjectObjectiveCriterionCheck[];
  unmet_criteria?: string[];
  assessed_at?: number;
}

export interface ProjectReviewSourceSummary {
  status?: 'ready' | 'partial' | 'missing' | 'stale' | 'unknown';
  count?: number;
  summary?: string;
  updated_at?: number;
}

export interface SciNaviProjectReview {
  schema_version?: number;
  review_id?: string;
  updated_at?: number;
  research_intent?: string;
  current_objective?: ProjectObjectiveDefinition;
  objective_assessment?: ProjectObjectiveAssessment;
  objective_history?: Array<{
    statement?: string;
    status?: ProjectObjectiveStatus;
    archived_at?: number;
    reason?: string;
  }>;
  source_revision?: number;
  source_sync_key?: string;
  reviewed_task_ids?: string[];
  reviewed_tasks?: Array<{
    task_id?: string;
    task_uid?: string;
    task_no?: string;
    task_title?: string;
  }>;
  task_assessments?: Array<{
    task_id?: string;
    task_uid?: string;
    task_no?: string;
    task_title?: string;
    task_aim_status?: 'met' | 'partial' | 'not_met' | 'inconclusive' | string;
    direct_answer?: string;
    evidence_refs?: string[];
    limitations?: string[];
    project_contribution?: string;
    finding_recommendation?: 'create_candidate' | 'update' | 'none' | string;
  }>;
  project_understanding?: string;
  key_results?: string[];
  evidence_gaps?: string[];
  known_limitations?: string[];
  recommended_action?: string;
  sources?: {
    data?: ProjectReviewSourceSummary;
    results?: ProjectReviewSourceSummary;
    execution?: ProjectReviewSourceSummary;
    logs?: ProjectReviewSourceSummary;
  };
  recent_changes?: Array<{
    type?: 'data' | 'result' | 'execution' | 'log' | 'judgment' | 'dag' | 'objective';
    summary?: string;
    task_id?: string;
    created_at?: number;
  }>;
}

export interface SciNaviTaskRoadmapItem {
  candidate_id?: string;
  label?: string;
  scientific_question?: string;
  objective?: string;
  rationale?: string;
  start_condition?: string;
  skip_condition?: string;
  dependencies?: string[];
  completion_criteria?: string[];
  expected_outputs?: string[];
  order?: number;
  certainty?: number;
  state?: 'completed' | 'current' | 'ready' | 'candidate' | 'conditional' | 'blocked' | 'superseded' | 'upcoming' | string;
}

export interface SciNaviPlanState {
  active_session_id?: string;
  sci_navi_worker?: {
    worker_scope_key?: string;
    worker_id?: number;
    worker_type?: string;
    worker_name?: string;
    roster_entry_id?: string;
  };
  context_reviewed_at?: number;
  context_sync_key?: string;
  context_review?: {
    reviewed_project_context?: boolean;
    completed_node_count?: number;
    proposed_node_count?: number;
    artifact_count?: number;
    finding_count?: number;
    next_step?: string;
    sync_key?: string;
  };
  context_state?: {
    schema_version?: number;
    sync_key?: string;
    scientific_sync_key?: string;
    synced_at?: number;
    facts?: {
      plan_name?: string;
      completed_node_count?: number;
      proposed_node_count?: number;
      artifact_count?: number;
      reference_count?: number;
      finding_count?: number;
      active_finding_id?: string;
      active_finding_title?: string;
      active_finding_status?: string;
      current_objective?: string;
      objective_status?: ProjectObjectiveStatus;
      objective_completion_criteria?: string[];
      required_evidence?: string[];
      next_action?: string;
      key_biological_meaning?: string;
      known_limitations?: string[];
      recent_completed_steps?: Array<{
        id?: string;
        label?: string;
        task_uid?: string;
        task_no?: string;
        task_title?: string;
      }>;
    };
  };
  project_review?: SciNaviProjectReview;
  report_documents?: SciNaviReportDocument[];
  latest_report_document?: SciNaviReportDocument;
  scientific_synthesis?: {
    schema_version?: number;
    review_id?: string;
    generated_at?: number;
    requested_at?: number;
    started_at?: number;
    completed_at?: number;
    failed_at?: number;
    source_sync_key?: string;
    target_sync_key?: string;
    status?: 'fresh' | 'stale' | 'queued' | 'generating' | 'failed';
    stage?: 'queued' | 'reviewing' | 'saving' | 'completed' | 'failed' | string;
    progress_percent?: number;
    error?: string;
    retryable?: boolean;
    rationale?: string;
    scientific_roadmap?: string;
    evidence_gaps?: string[];
    limitations?: string[];
    recommended_action?: string;
    objective_definition?: ProjectObjectiveDefinition;
    objective_assessment?: ProjectObjectiveAssessment;
    referenced_finding_ids?: string[];
    referenced_workflow_ids?: string[];
    task_assessments?: Array<{
      task_id?: string;
      task_uid?: string;
      task_no?: string;
      task_title?: string;
      task_aim_status?: 'met' | 'partial' | 'not_met' | 'inconclusive' | string;
      direct_answer?: string;
      evidence_refs?: string[];
      limitations?: string[];
      project_contribution?: string;
      finding_recommendation?: 'create_candidate' | 'update' | 'none' | string;
    }>;
    trigger?: string;
  };
  last_message_at?: number;
  last_synthesis?: {
    project_understanding?: string;
    scientific_direction?: string;
    evidence_gaps?: string[];
    assistant_message?: string;
  };
  task_card_ids?: string[];
  task_roadmap?: {
    schema_version?: number;
    mode?: 'rolling' | string;
    revision?: number;
    active_task_card_id?: string;
    updated_at?: number;
    items?: SciNaviTaskRoadmapItem[];
  };
  rolling_replan?: {
    status?: 'waiting_for_review' | 'generating' | 'ready' | 'closed' | 'failed' | 'deferred' | string;
    completed_task_id?: string;
    created_task_card_id?: string;
    error?: string;
    retryable?: boolean;
  };
  reference_ids?: string[];
  reference_summary?: {
    schema_version?: number;
    count?: number;
    items?: WorkflowReferenceSummary[];
    updated_at?: string;
  };
}

export interface SciNaviConversationTurn {
  turn_id: string;
  counter?: number;
  input_type?: string;
  system_activity?: boolean;
  activity_summary?: string;
  user_message?: string;
  assistant_message?: string;
  project_understanding?: string;
  scientific_direction?: string;
  evidence_gaps?: string[];
  referenced_finding_ids?: string[];
  referenced_workflow_ids?: string[];
  task_card_ids?: string[];
  proposed_task_card_ids?: string[];
  task_card_update_result?: {
    updated?: boolean;
    task_id?: string;
    task_no?: string;
    label?: string;
    contract_revision?: number;
    changed_fields?: string[];
  } | null;
  task_card_delete_result?: {
    deleted?: boolean;
    task_id?: string;
    task_no?: string;
    label?: string;
    withdrawn_at?: number;
    audit_status?: string;
  } | null;
  roadmap_change_summary?: {
    active_task_card?: {
      id?: string;
      label?: string;
      status?: string;
    } | null;
    completed_task_card_count?: number;
    previous_candidate_count?: number;
    new_candidate_count?: number;
    preserved_formal_card_ids?: string[];
    superseded_candidate_ids?: string[];
  } | null;
  roadmap_candidates?: Array<{
    candidate_id?: string;
    label?: string;
    objective?: string;
    start_condition?: string;
    skip_condition?: string;
    order?: number;
  }>;
  created_at?: string;
}

export interface SciNaviConversation {
  session?: {
    session_id?: string;
    mode?: string;
    status?: string;
    worker_id?: number;
    worker_type?: string;
    worker_name?: string;
    created_at?: string;
    updated_at?: string;
    last_activity_at?: string;
    turn_counter?: number;
    last_turn_id?: string;
  } | null;
  turns?: SciNaviConversationTurn[];
  turns_total?: number;
}

export interface FindingTaskUpdate {
  task_id?: string;
  task_uid?: string;
  task_no?: string;
  task_title?: string;
  target_finding_id?: string;
  task_label?: string;
  worker_type?: string;
  new_key_biological_meaning?: string;
  completion_before?: number;
  completion_after?: number;
  supporting_outputs?: string[];
  task_scientific_result?: TaskScientificResult;
  updated_at?: number;
}

export interface FindingSummary {
  schema_version?: number;
  current_objective?: string;
  objective_history?: Array<{
    objective?: string;
    discovery_stage?: string;
    discovery_stage_label?: string;
    completion_percent?: number;
    status?: ProjectObjectiveStatus;
    completion_criteria?: string[];
    archived_at?: number;
  }>;
  objective_status?: ProjectObjectiveStatus;
  objective_completion_criteria?: string[];
  required_evidence?: string[];
  quality_requirements?: string[];
  scope_constraints?: string[];
  key_biological_meaning?: string;
  active_finding_id?: string;
  finding_count?: number;
  completion_percent?: number;
  completion_label?: string;
  discovery_stage?: string;
  discovery_stage_label?: string;
  science_followups?: string[];
  next_step?: string;
  last_task_update?: FindingTaskUpdate;
  task_updates?: FindingTaskUpdate[];
  updated_at?: number;
  validation_branch_plan?: {
    schema_version?: number;
    mode?: 'rolling' | string;
    revision?: number;
    active_task_card_id?: string;
    completed_task_card_ids?: string[];
    roadmap?: Array<{
      candidate_id?: string;
      label?: string;
      scientific_question?: string;
      objective?: string;
      order?: number;
      state?: 'completed' | 'current' | 'upcoming' | string;
    }>;
  };
}

export interface ScientificFindingEvidence {
  evidence_id?: string;
  task_id?: string;
  task_label?: string;
  worker_type?: string;
  relation?: 'supports' | 'challenges' | 'context';
  summary?: string;
  supporting_outputs?: string[];
  created_at?: number;
}

export interface ScientificFinding {
  id: string;
  title?: string;
  statement?: string;
  biological_significance?: string;
  topic?: string;
  report_section?: string;
  status?: 'candidate' | 'supported' | 'challenged' | 'inconclusive';
  confidence?: 'low' | 'medium' | 'high' | 'unknown';
  evidence?: ScientificFindingEvidence[];
  caveats?: string[];
  follow_up_questions?: string[];
  related_finding_ids?: string[];
  source_task_ids?: string[];
  created_at?: number;
  updated_at?: number;
}

export interface ScientificFindingsLedger {
  schema_version?: number;
  active_finding_id?: string;
  finding_count?: number;
  findings?: ScientificFinding[];
  report_outline?: {
    title?: string;
    sections?: Array<{
      id?: string;
      title?: string;
      purpose?: string;
      finding_ids?: string[];
    }>;
    recommended_order?: string[];
    updated_at?: number;
  };
  question_prompts?: string[];
  updated_at?: number;
}

export type NodeStatus = "proposed" | "accepted" | "idle" | "queued" | "running" | "success" | "done" | "error" | "blocked" | "cancelled" | "skipped";
export type ExecutionMode = "auto" | "manual";
export type RightPanelSectionKey =
  | "plan"
  | "workers"
  | "terminal"
  | "artifacts";
export type RightPanelCollapsedState = Record<RightPanelSectionKey, boolean>;

export interface HybridGraphNode {
  id: string;
  label: string;
  node_type?: string;
  worker_type?: string;
  selected_roster_entry_id?: string;
  selected_worker_id?: number | string;
  selected_worker_name?: string;
  binding_locked?: boolean;
  state?: string;
  error_message?: string;
}

export interface WorkerMemoryPackage {
  id: number;
  worker_id: number;
  name: string;
  type: string;
  version?: string;
  source?: string;
  install_count?: number;
  usage_count?: number;
  last_seen_at?: string;
}

export interface WorkerMemoryCard {
  id: number;
  worker_id: number;
  worker_type?: string;
  project_path?: string;
  task_id?: string;
  instruction?: string;
  resolution_summary?: string;
  package_refs?: string[];
  outputs?: string[];
  score?: number;
  success: boolean;
  created_at?: string;
}

export interface WorkerLocalSkillSummary {
  id: string;
  display_name?: string;
  description?: string;
  category?: string;
  repo_url?: string | null;
  ref?: string | null;
  package_name?: string | null;
  language_hint?: string | null;
  skill_dir?: string | null;
}

export interface WorkerSkillCardSummary {
  id: number;
  skill_type?: string;
  title?: string;
  summary?: string;
  source_kind?: string | null;
  source_ref?: string | null;
  workflow_run_id?: number | null;
  steps?: string[];
  recommended_packages?: string[];
  outputs?: string[];
  pitfalls?: string[];
  status?: string;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface WorkerMemorySnapshot {
  workerId: number | null;
  packages: WorkerMemoryPackage[];
  experiencePack?: { filename?: string; content?: string };
  skillCards: WorkerSkillCardSummary[];
  localSkills: WorkerLocalSkillSummary[];
  loading: boolean;
  loaded: boolean;
  error?: string;
}

export interface WorkflowArtifact {
  id: number;
  run_id: number;
  node_id: string;
  path: string;
  media_type?: string;
  size_bytes?: number;
  checksum?: string;
  created_at?: string;
}

export interface ArtifactPreviewData {
  type?: string;
  csvResult?: {
    dataSource?: Record<string, any>[];
    columns?: Record<string, any>[];
  } | null;
  txtResult?: string;
  imgResult?: string;
  dataNotes?: string | null;
  metaText?: string | null;
  downloadUrl?: string;
  previewUrl?: string;
  previewError?: string | null;
  metaSource?: string;
  importPackId?: string;
  sourceSha256?: string;
  sharePackInfo?: {
    packId?: string;
    sourceApp?: string;
    packCreatedAt?: string;
    originalFilename?: string;
    mimeType?: string;
    payloadSizeBytes?: number;
    exportedProjectName?: string;
    exportedOriginalPath?: string;
    sourceSha256?: string;
  } | null;
}

export interface WorkerTaskBrief {
  node_id: string;
  label: string;
  status: string;
  instruction: string;
}

export interface ChatAttachment {
  attachmentId: string;
  scope: 'project' | 'specialist' | string;
  name: string;
  path: string;
  mountedPath: string;
  kind: 'image' | 'document' | 'table' | 'text' | string;
  mimeType: string;
  sizeBytes: number;
  sha256?: string;
}

export interface WorkerChatMessage {
  id: string;
  role: "boss" | "worker";
  content: string;
  timestamp: number;
  messageType?: "chat" | "runtime";
  runtimeStage?: "coding" | "running" | "success" | "error" | "info";
  chatRunId?: string;
  chatRunStatus?: "queued" | "running" | "aborting" | "completed" | "aborted" | "failed" | string;
  attachments?: ChatAttachment[];
  analysisSummary?: string;
  code?: string;
  codeFilename?: string;
  codeLanguage?: string;
  quickExec?: {
    status?: 'succeeded' | 'failed' | 'requires_confirmation' | string;
    language?: 'python' | 'r' | 'shell' | string;
    cwd?: string;
    exitCode?: number | null;
    stdout?: string;
    outputTruncated?: boolean;
    evidenceSource?: string;
    observerEventId?: string | null;
    reason?: string;
  };
}

export interface SpecialistChatRunState {
  runId: string;
  status: "queued" | "running" | "aborting" | "completed" | "aborted" | "failed" | string;
  partialContent: string;
  activityMessage?: string;
  activityStep?: number;
  startedAt?: string;
  pendingMessageId: string;
  error?: string;
  abortReason?: string;
  createdAt?: string;
  updatedAt?: string;
}

export interface WorkerChatSessionState {
  messages: WorkerChatMessage[];
  assignedTasks: WorkerTaskBrief[];
  scriptSnippet: string;
  contextTokens: ContextTokenStats | null;
  loading: boolean;
  sending: boolean;
  activeRun: SpecialistChatRunState | null;
  loaded: boolean;
  error: string;
}

export interface WorkerRecommendationCandidate {
  id: number;
  worker_name?: string;
  worker_type?: string;
  persona_prompt?: string;
  is_saved?: boolean;
  has_snapshot?: boolean;
  low_signal?: boolean;
  docker_image_id?: string | null;
  packages_count?: number;
  experience_pack_entries_count?: number;
  local_skills_count?: number;
  score?: number;
  is_current?: boolean;
}

export interface WorkerRecommendationEntry {
  roster_entry_id?: string;
  worker_type: string;
  current_worker_id?: number | null;
  recommended_worker_id?: number | null;
  recommended_worker_name?: string | null;
  recommended_reason?: string;
  candidate_count_total?: number;
  can_create_from_template?: boolean;
  plan_worker?: {
    worker_name?: string;
    persona_prompt?: string;
  };
  candidates: WorkerRecommendationCandidate[];
}

export interface LongTermGoalItem {
  id: string;
  text: string;
  completed: boolean;
}

export interface LongTermGoalPayload {
  file_path?: string;
  updated_at?: string;
  goals: LongTermGoalItem[];
  current_goal?: LongTermGoalItem | null;
}
