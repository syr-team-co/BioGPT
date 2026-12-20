/**
 * 登录-入参
 */
export type UserLoginDTO = {
  username: string;
  password: string;
};
/**
 * 登录-返回值
 */
export type UserLoginVO = {
  phone: string;
};
/**
 * 聊天Tab列表
 */
export type ChatListVO = {
  chatList: ChatTabItem[];
};
/**
 * 单个聊天Tab结构
 */
export type ChatTabItem = {
  id: number;
  name: string;
  workingDir?: string;
};
/**
 * 单个聊天记录列表
 */
export type ChatMessageListVO = {
  messages: ChatMessageItem[];
};
/**
 * 单条聊天信息
 */
export type ChatMessageItem = {
  id: number;
  type: "model" | "user";
  content: string;
  /** deprecated */
  runCode?: string;
  language?: string;
  code?: string;
  codeRes?: string;
};
/**
 * 模型对话（发送）
 */
export type UserInputDTO = {
  chatId: number;
  userInput: string;
  workingDir?: string;
};

export type WorkflowStep = {
  id: string;
  title: string;
  description?: string;
  depends_on: string[];
  scientific_purpose?: string;
  required_inputs?: string[];
  expected_outputs?: string[];
  method?: string;
  completion_criteria?: string[];
  applicability_conditions?: string[];
  limitations?: string[];
};

export type WorkflowPlan = {
  plan_name: string;
  goal: string;
  steps: WorkflowStep[];
  model_route?: string;
  model?: string;
};

export type WorkflowReference = WorkflowPlan & {
  schema_version?: number;
  workflow_id: string;
  revision_id: string;
  version: number;
  snapshot_hash: string;
  source?: {
    type?: string;
    path?: string;
    paper_title?: string;
    citation?: string;
  };
  source_figures?: string[];
  created_at?: string;
  updated_at?: string;
};
/**
 * 图片列表
 */
export type PictureListVO = {
  pictureList: PictureItem[];
};
/**
 * 单个图片结构
 */
export type ImageArtifactAnnotation = {
  annotation_id?: string;
  type?: string;
  region?: Record<string, any>;
  note?: string;
  created_at?: string;
};

export type ImageArtifact = {
  imageId?: string;
  chatId?: number | string;
  filePath?: string;
  sourceMessageId?: number;
  prompt?: string;
  generatedCode?: string;
  executionLog?: string;
  workingDir?: string;
  parentImageId?: string;
  version?: number;
  createdAt?: string;
  updatedAt?: string;
  annotations?: ImageArtifactAnnotation[];
  publicUrl?: string;
  editMetadata?: Record<string, any>;
  figNotes?: Record<string, any>;
  figNotesMarkdown?: string;
};

export type PictureItem = {
  id: number;
  path: string;
  name?: string;
  imageId?: string;
  artifact?: ImageArtifact;
};
/**
 * csv结构
 */
export type CsvResultVO = {
  dataSource: Record<string, any>[];
  columns: Record<string, any>[];
};
/**
 * 文件目录
 */
export type FileSystemVO = {
  files: FileItem[];
};
/**
 * 单个文件/文件夹结构
 */
export type FileItem = {
  name: string;
  path: string;
  isFile: boolean;
  collection?: string;
  read_only?: boolean;
  windows_link?: boolean;
  // isWorkDir: boolean;
  dirList: FileItem[];
};
/**
 * 文件预览
 */
export interface FilePreviewVO {
  type: string;
  dataNotes?: string;
  metaText: string;
  csvResult: CsvResultVO;
  imgResult: string;
  txtResult: string;
  downloadUrl: string;
  imageArtifact?: ImageArtifact;
  figNotes?: Record<string, any>;
  figNotesMarkdown?: string;
  notebookResult?: NotebookPreviewVO;
}

export interface NotebookOutputPreviewVO {
  index: number;
  outputType: string;
  format: 'plain' | 'markdown' | 'json' | 'error' | 'image' | 'image-omitted' | 'html-source' | 'javascript-source';
  name?: string;
  text: string;
  imageDataUrl?: string | null;
  errorName?: string | null;
  errorValue?: string | null;
  truncated?: boolean;
  safeMode: boolean;
}

export interface NotebookCellPreviewVO {
  index: number;
  cellType: string;
  executionCount?: number | null;
  source: string;
  sourceTruncated?: boolean;
  outputs: NotebookOutputPreviewVO[];
}

export interface NotebookPreviewVO {
  nbformat?: number | null;
  nbformatMinor?: number | null;
  kernelName?: string;
  language?: string;
  cells: NotebookCellPreviewVO[];
  cellCount: number;
  truncatedCells?: boolean;
  safeMode: boolean;
  error?: string | null;
}
/**
 * 文件上传 DTO
 */
export type FileUploadDTO = {
  file: any;
  path: string;
};
/**
 * 新建文件夹 DTO
 */
export type CreateNewFolderDTO = {
  newDirName: string;
  path: string;
};
/**
 * 删除文件/文件夹 DTO
 */
export type DeleteFileFolderDTO = {
  path: string;
  name: string;
};
/**
 * 设置工作目录 DTO
 */
export type SetWorkDirDTO = {
  path: string;
  name: string;
};
/**
 * 查看工作目录 VO
 */
export type WorkDirVO = {
  workDir: string;
};

export type BiolabContextRoutingSettings = {
  enable_full_read: boolean;
  full_read_suffixes: string[];
  force_meta_suffixes: string[];
  max_full_read_mb: number;
  max_full_read_tokens: number;
  decode_encodings: string[];
};

export type BiolabTokenBudgetsSettings = {
  primary_worker: number;
  worker: number;
};

export type BiolabContextStrategySettings = {
  use_structured_cards: boolean;
  max_cards_per_call: number;
  max_card_chars: number;
  enable_plan_diff: boolean;
};

export type BiolabMemoryGlobalPolicySettings = {
  enable_memory_system: boolean;
};

export type BiolabMemoryPrimaryWorkerShortTermSettings = {
  enabled: boolean;
  enable_compaction: boolean;
  recent_context_tokens: number;
  compact_trigger_tokens: number;
  compact_input_max_tokens: number;
};

export type BiolabMemoryWorkerChatShortTermSettings = {
  enabled: boolean;
  max_history_turns: number;
};

export type BiolabMemoryAIChatShortTermSettings = {
  enabled: boolean;
  max_history_turns: number;
};

export type BiolabMemoryAgentLongTermSettings = {
  search_enabled: boolean;
  search_results: number;
  write_enabled: boolean;
};

export type BiolabMemoryWorkerLongTermSettings =
  BiolabMemoryAgentLongTermSettings & {
    write_successes: boolean;
    write_failures: boolean;
  };

export type BiolabMemorySettings = {
  global_policy: BiolabMemoryGlobalPolicySettings;
  short_term: {
    primary_worker: BiolabMemoryPrimaryWorkerShortTermSettings;
    worker_chat: BiolabMemoryWorkerChatShortTermSettings;
    aichat: BiolabMemoryAIChatShortTermSettings;
  };
  long_term: {
    primary_worker: BiolabMemoryAgentLongTermSettings;
    worker: BiolabMemoryWorkerLongTermSettings;
  };
};

export type BiolabSkillSetting = {
  enabled: boolean;
  visible_to_pi: boolean;
  display_name: string;
  description: string;
  category: string;
  type?: string;
  handler?: string;
  function_name?: string;
  function_schema?: Record<string, unknown>;
  prompt_markdown?: string;
  examples_markdown?: string;
};

export type BiolabSkillsSettings = Record<string, BiolabSkillSetting>;

export type WorkerSkillSetting = {
  enabled: boolean;
  visible_to_worker: boolean;
  display_name: string;
  description: string;
  category: string;
  type?: string;
  handler?: string;
  function_name?: string;
  function_schema?: Record<string, unknown>;
  prompt_markdown?: string;
  examples_markdown?: string;
};

export type WorkerSkillsSettings = Record<string, WorkerSkillSetting>;

export type WorkerSkillRuntimeSettings = {
  chat_max_sections: number;
  chat_max_chars: number;
  execution_max_sections: number;
  execution_max_chars: number;
  allow_repo_install: boolean;
  allow_repo_ingest: boolean;
};

export type WorkerRepoSkillDefaultsSettings = {
  default_repo_language: "auto" | "python" | "r";
  description_max_chars: number;
  prompt_markdown_max_chars: number;
  examples_markdown_max_chars: number;
  include_local_skills_in_execution: boolean;
};

export type WorkerExecutionSessionSettings = {
  enabled: boolean;
  default_mode: "classic" | "session";
  allow_resume: boolean;
  python_enabled: boolean;
  auto_checkpoint_enabled: boolean;
  checkpoint_extensions: string[];
  max_checkpoints_per_session: number;
};

export type WorkerResourceSettings = {
  memory_limit_gb: number;
};

export type ModelProviderSetting = {
  display_name: string;
  provider_type: "openai_compatible" | "azure_openai" | "openai_codex_oauth" | "gemini" | string;
  provider_family?: string;
  test_model?: string;
  base_url: string;
  api_version?: string;
  api_key_source: "env" | "secret" | string;
  api_key_env: string;
  command?: string;
  oauth_auth_file?: string;
  claude_config_dir?: string;
  enabled: boolean;
  has_api_key?: boolean;
  api_key_masked?: string;
  api_key?: string;
  clear_api_key?: boolean;
};

export type ModelProvidersSettings = Record<string, ModelProviderSetting>;

export type CodexOAuthLoginStatusVO = {
  ok: boolean;
  session_id?: string;
  state?: "running" | "success" | "error" | "cancelled" | "missing" | string;
  command?: string;
  log_tail?: string[];
  urls?: string[];
  verification_url?: string | null;
  error?: string;
  return_code?: number | null;
  logged_in?: boolean;
  installed?: boolean;
  auth_method?: string;
  subscription_type?: string;
};

export type ModelRouteSetting = {
  display_name: string;
  provider_id: string;
  model: string;
  enabled: boolean;
};

export type ModelRoutesSettings = Record<string, ModelRouteSetting>;

export type ModelProviderTestVO = {
  ok: boolean;
  error?: string;
  error_code?: string;
  /** Plain-language reason for a refusal (no credit, model not enabled, rate limit, wrong key…). */
  hint?: string;
  raw_error?: string;
  checked_via?: string;
  model_count?: number;
  models_preview?: string[];
  requested_model?: string;
  model_found?: boolean;
  completion_id?: string;
  tool_protocol?: 'native' | 'json';
  capabilities?: Record<'authentication' | 'chat' | 'tool_calls' | 'vision', 'verified' | 'failed' | 'not_tested'>;
  warning?: string;
  vision_error?: string;
};

export type ModelProviderPreset = {
  id: string; label: string; provider_type: string; base_url: string;
  api_key_env: string; models: string[]; auth: 'api_key' | 'oauth' | 'cli';
};

export type ModelCatalogVO = {
  models: Array<string | { id: string; label?: string; source?: string }>;
  suggestions?: string[]; availability_verified: false; error?: string;
  retired_models?: string[]; recommended_model?: string; cache_fetched_at?: string;
};

export type SavedModel = {
  id: string; name: string; model: string; provider_id: string;
  provider_name: string; provider_type: string; enabled: boolean; is_default: boolean;
  legacy?: boolean; verification_status: 'verified' | 'stale' | 'not_tested' | 'failed';
  verified_at?: string; verification?: ModelProviderTestVO | null;
};

export type SavedModelsVO = {
  models: SavedModel[]; providers: ModelProvidersSettings; default_route: ModelRouteSetting;
};

export type SaveModelDTO = {
  id?: string; name: string; model: string; provider_id: string;
  provider: ModelProviderSetting; test_vision: boolean;
};

export type SystemUpdateStatusVO = {
  state: "idle" | "running" | "success" | "error" | "unknown" | string;
  message: string;
  started_at?: string | null;
  finished_at?: string | null;
  log_tail?: string[];
};

export type SystemUpdateInfoVO = {
  branch: string;
  tracking: string;
  current: string;
  latest: string;
  ahead: number;
  behind: number;
  has_update: boolean;
  dirty_code_paths: string[];
  can_auto_update: boolean;
  changelog: string[];
  fetch_error?: string;
  update_status: SystemUpdateStatusVO;
};

export type NetworkProxySettings = {
  enabled: boolean;
  apply_to_workers: boolean;
  bypass_hosts: string[];
  has_proxy_url: boolean;
  proxy_url_masked: string;
  proxy_url?: string;
  clear_proxy_url?: boolean;
};

export type AppSettingsPatch = Omit<Partial<AppSettingsVO>, 'network_proxy'> & {
  network_proxy?: Partial<NetworkProxySettings>;
};

export type NetworkProxyTestVO = {
  ok: boolean;
  proxy_url_masked?: string;
  target_url?: string;
  status_code?: number;
  elapsed_ms?: number;
  error?: string;
};

export type AppSettingsVO = {
  biolab_context_routing: BiolabContextRoutingSettings;
  biolab_token_budgets: BiolabTokenBudgetsSettings;
  biolab_context_strategy: BiolabContextStrategySettings;
  biolab_memory: BiolabMemorySettings;
  biolab_skills: BiolabSkillsSettings;
  worker_skills: WorkerSkillsSettings;
  worker_skill_runtime: WorkerSkillRuntimeSettings;
  worker_repo_skill_defaults: WorkerRepoSkillDefaultsSettings;
  worker_execution_session: WorkerExecutionSessionSettings;
  worker_resources: WorkerResourceSettings;
  network_proxy: NetworkProxySettings;
  model_providers: ModelProvidersSettings;
  model_routes: ModelRoutesSettings;
};
