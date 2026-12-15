import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Divider,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Typography,
  Modal,
  message,
} from "antd";
import {
  CloudDownloadOutlined,
  ReloadOutlined,
  SaveOutlined,
} from "@ant-design/icons";
import apis from "../../apis";
import {
  AppSettingsVO,
  AppSettingsPatch,
  BiolabContextRoutingSettings,
  BiolabMemorySettings,
  BiolabSkillsSettings,
  CodexOAuthLoginStatusVO,
  ModelProviderSetting,
  ModelProvidersSettings,
  ModelRouteSetting,
  ModelRoutesSettings,
  ModelProviderTestVO,
  ModelProviderPreset,
  NetworkProxySettings,
  NetworkProxyTestVO,
  BiolabContextStrategySettings,
  BiolabTokenBudgetsSettings,
  WorkerRepoSkillDefaultsSettings,
  WorkerExecutionSessionSettings,
  WorkerResourceSettings,
  WorkerSkillRuntimeSettings,
  WorkerSkillsSettings,
  SystemUpdateInfoVO,
  SystemUpdateStatusVO,
} from "../../apis/type";
import "./index.scss";
import ModelLibrarySettings from './ModelLibrarySettings';
import { providerDraft, probeKey, selectionForProvider, testModel } from './ModelProviderUtils';
import { proxySettingsPatch } from './SettingsPatchUtils';

type SettingsMenuKey =
  | "context-routing"
  | "context-budget"
  | "memory"
  | "model-routing"
  | "network-proxy"
  | "worker-runtime"
  | "biolab-skills"
  | "worker-skills"
  | "system-update"
  | "about";

type SettingsFormValues = BiolabContextRoutingSettings &
  BiolabTokenBudgetsSettings &
  BiolabContextStrategySettings & {
    memory_enable_memory_system: boolean;
    memory_primary_worker_short_enabled: boolean;
    memory_primary_worker_enable_compaction: boolean;
    memory_primary_worker_recent_context_tokens: number;
    memory_primary_worker_compact_trigger_tokens: number;
    memory_primary_worker_compact_input_max_tokens: number;
    memory_worker_chat_enabled: boolean;
    memory_worker_chat_max_history_turns: number;
    memory_aichat_enabled: boolean;
    memory_aichat_max_history_turns: number;
    memory_primary_worker_search_enabled: boolean;
    memory_primary_worker_search_results: number;
    memory_primary_worker_write_enabled: boolean;
    memory_worker_search_enabled: boolean;
    memory_worker_search_results: number;
    memory_worker_write_enabled: boolean;
    memory_worker_write_successes: boolean;
    memory_worker_write_failures: boolean;
    execution_session_enabled: boolean;
    execution_session_default_mode: WorkerExecutionSessionSettings["default_mode"];
    execution_session_allow_resume: boolean;
    execution_session_python_enabled: boolean;
    execution_session_auto_checkpoint_enabled: boolean;
    execution_session_checkpoint_extensions: string[];
    execution_session_max_checkpoints_per_session: number;
    worker_memory_limit_gb: number;
    proxy_enabled: boolean;
    proxy_url: string;
    proxy_apply_to_workers: boolean;
    proxy_bypass_hosts: string[];
  } & WorkerSkillRuntimeSettings &
  WorkerRepoSkillDefaultsSettings;

const DEFAULT_ROUTING: BiolabContextRoutingSettings = {
  enable_full_read: true,
  full_read_suffixes: [
    ".txt",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".py",
    ".r",
    ".sh",
    ".sql",
    ".csv",
    ".tsv",
  ],
  force_meta_suffixes: [
    ".h5ad",
    ".rds",
    ".h5",
    ".loom",
    ".bam",
    ".fastq",
    ".fastq.gz",
    ".fq",
    ".fq.gz",
    ".gz",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".pdf",
    ".tif",
    ".tiff",
  ],
  max_full_read_mb: 2,
  max_full_read_tokens: 8000,
  decode_encodings: ["utf-8", "utf-16", "gb18030", "latin-1"],
};

const DEFAULT_TOKEN_BUDGETS: BiolabTokenBudgetsSettings = {
  primary_worker: 8000,
  worker: 10000,
};

const readErrorField = (value: unknown, field: string): unknown => {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)[field]
    : undefined;
};

const getApiErrorMessage = (err: unknown, fallback: string): string => {
  const directMsg = readErrorField(err, "msg");
  if (typeof directMsg === "string" && directMsg.trim()) return directMsg;
  const dataMsg = readErrorField(readErrorField(err, "data"), "msg");
  if (typeof dataMsg === "string" && dataMsg.trim()) return dataMsg;
  const responseMsg = readErrorField(readErrorField(readErrorField(err, "response"), "data"), "msg");
  if (typeof responseMsg === "string" && responseMsg.trim()) return responseMsg;
  if (err instanceof Error && err.message) return err.message;
  if (typeof err === "string" && err.trim()) return err;
  return fallback;
};

const isFormValidationError = (err: unknown): err is { errorFields: unknown } => {
  return typeof err === "object" && err !== null && "errorFields" in err;
};

type SkillFilterEntry<T extends Record<string, unknown>> = [string, T];

const filterSkillEntries = <T extends Record<string, unknown>>(
  entries: SkillFilterEntry<T>[],
  queryText: string,
  categoryFilter: string,
): SkillFilterEntry<T>[] => {
  const query = queryText.trim().toLowerCase();
  return entries.filter(([skillId, skill]) => {
    const category = String(skill?.category || "").trim();
    if (categoryFilter !== "all" && category !== categoryFilter) return false;
    if (!query) return true;
    const haystack = [
      skillId,
      skill?.display_name,
      skill?.description,
      skill?.category,
      skill?.function_name,
      skill?.handler,
    ]
      .map((item) => String(item || "").toLowerCase())
      .join(" ");
    return haystack.includes(query);
  });
};

const DEFAULT_CONTEXT_STRATEGY: BiolabContextStrategySettings = {
  use_structured_cards: true,
  max_cards_per_call: 8,
  max_card_chars: 900,
  enable_plan_diff: true,
};
const DEFAULT_NETWORK_PROXY: NetworkProxySettings = {
  enabled: false,
  apply_to_workers: true,
  bypass_hosts: [
    "localhost",
    "127.0.0.1",
    "::1",
    "backend",
    "redis",
    "flower",
    "frontend",
  ],
  has_proxy_url: false,
  proxy_url_masked: "",
};
const DEFAULT_BIOLAB_MEMORY: BiolabMemorySettings = {
  global_policy: {
    enable_memory_system: true,
  },
  short_term: {
    primary_worker: {
      enabled: true,
      enable_compaction: true,
      recent_context_tokens: 8000,
      compact_trigger_tokens: 6000,
      compact_input_max_tokens: 12000,
    },
    worker_chat: {
      enabled: true,
      max_history_turns: 16,
    },
    aichat: {
      enabled: true,
      max_history_turns: 10,
    },
  },
  long_term: {
    primary_worker: {
      search_enabled: true,
      search_results: 3,
      write_enabled: true,
    },
    worker: {
      search_enabled: true,
      search_results: 2,
      write_enabled: true,
      write_successes: true,
      write_failures: true,
    },
  },
};

const DEFAULT_MEMORY_FORM: Pick<
  SettingsFormValues,
  | "memory_enable_memory_system"
  | "memory_primary_worker_short_enabled"
  | "memory_primary_worker_enable_compaction"
  | "memory_primary_worker_recent_context_tokens"
  | "memory_primary_worker_compact_trigger_tokens"
  | "memory_primary_worker_compact_input_max_tokens"
  | "memory_worker_chat_enabled"
  | "memory_worker_chat_max_history_turns"
  | "memory_aichat_enabled"
  | "memory_aichat_max_history_turns"
  | "memory_primary_worker_search_enabled"
  | "memory_primary_worker_search_results"
  | "memory_primary_worker_write_enabled"
  | "memory_worker_search_enabled"
  | "memory_worker_search_results"
  | "memory_worker_write_enabled"
  | "memory_worker_write_successes"
  | "memory_worker_write_failures"
> = {
  memory_enable_memory_system: true,
  memory_primary_worker_short_enabled: true,
  memory_primary_worker_enable_compaction: true,
  memory_primary_worker_recent_context_tokens: 8000,
  memory_primary_worker_compact_trigger_tokens: 6000,
  memory_primary_worker_compact_input_max_tokens: 12000,
  memory_worker_chat_enabled: true,
  memory_worker_chat_max_history_turns: 16,
  memory_aichat_enabled: true,
  memory_aichat_max_history_turns: 10,
  memory_primary_worker_search_enabled: true,
  memory_primary_worker_search_results: 3,
  memory_primary_worker_write_enabled: true,
  memory_worker_search_enabled: true,
  memory_worker_search_results: 2,
  memory_worker_write_enabled: true,
  memory_worker_write_successes: true,
  memory_worker_write_failures: true,
};

const DEFAULT_SKILLS: BiolabSkillsSettings = {};
const DEFAULT_WORKER_SKILLS: WorkerSkillsSettings = {};
const DEFAULT_WORKER_SKILL_RUNTIME: WorkerSkillRuntimeSettings = {
  chat_max_sections: 8,
  chat_max_chars: 6000,
  execution_max_sections: 6,
  execution_max_chars: 4000,
  allow_repo_install: true,
  allow_repo_ingest: true,
};
const DEFAULT_WORKER_REPO_SKILL_DEFAULTS: WorkerRepoSkillDefaultsSettings = {
  default_repo_language: "auto",
  description_max_chars: 160,
  prompt_markdown_max_chars: 8000,
  examples_markdown_max_chars: 4000,
  include_local_skills_in_execution: true,
};
const DEFAULT_WORKER_EXECUTION_SESSION: WorkerExecutionSessionSettings = {
  enabled: true,
  default_mode: "session",
  allow_resume: true,
  python_enabled: true,
  auto_checkpoint_enabled: true,
  checkpoint_extensions: [".h5ad", ".rds", ".loom", ".h5", ".tsv", ".csv"],
  max_checkpoints_per_session: 12,
};
const DEFAULT_WORKER_RESOURCES: WorkerResourceSettings = {
  memory_limit_gb: 60,
};
const DEFAULT_WORKER_EXECUTION_SESSION_FORM: Pick<
  SettingsFormValues,
  | "execution_session_enabled"
  | "execution_session_default_mode"
  | "execution_session_allow_resume"
  | "execution_session_python_enabled"
  | "execution_session_auto_checkpoint_enabled"
  | "execution_session_checkpoint_extensions"
  | "execution_session_max_checkpoints_per_session"
> = {
  execution_session_enabled: DEFAULT_WORKER_EXECUTION_SESSION.enabled,
  execution_session_default_mode: DEFAULT_WORKER_EXECUTION_SESSION.default_mode,
  execution_session_allow_resume: DEFAULT_WORKER_EXECUTION_SESSION.allow_resume,
  execution_session_python_enabled:
    DEFAULT_WORKER_EXECUTION_SESSION.python_enabled,
  execution_session_auto_checkpoint_enabled:
    DEFAULT_WORKER_EXECUTION_SESSION.auto_checkpoint_enabled,
  execution_session_checkpoint_extensions: [
    ...DEFAULT_WORKER_EXECUTION_SESSION.checkpoint_extensions,
  ],
  execution_session_max_checkpoints_per_session:
    DEFAULT_WORKER_EXECUTION_SESSION.max_checkpoints_per_session,
};
const DEFAULT_MODEL_PROVIDERS: ModelProvidersSettings = {};
const DEFAULT_MODEL_ROUTES: ModelRoutesSettings = {};
const RUNNING_UPDATE_STATES = new Set(["running"]);

const normalizeSuffixList = (value: string[] | undefined): string[] => {
  const input = Array.isArray(value) ? value : [];
  const seen = new Set<string>();
  const out: string[] = [];
  input.forEach((item) => {
    const cleaned = String(item || "")
      .trim()
      .toLowerCase();
    if (!cleaned) return;
    const suffix = cleaned.startsWith(".") ? cleaned : `.${cleaned}`;
    if (seen.has(suffix)) return;
    seen.add(suffix);
    out.push(suffix);
  });
  return out;
};

const normalizeEncodingList = (value: string[] | undefined): string[] => {
  const input = Array.isArray(value) ? value : [];
  const seen = new Set<string>();
  const out: string[] = [];
  input.forEach((item) => {
    const cleaned = String(item || "").trim();
    if (!cleaned || seen.has(cleaned)) return;
    seen.add(cleaned);
    out.push(cleaned);
  });
  return out.length > 0 ? out : ["utf-8"];
};

const toFiniteSettingNumber = (value: unknown, fallback: number): number => {
  const parsed = Number(value ?? fallback);
  return Number.isFinite(parsed) ? parsed : fallback;
};

const memorySettingsToForm = (
  settings?: BiolabMemorySettings,
): Pick<
  SettingsFormValues,
  | "memory_enable_memory_system"
  | "memory_primary_worker_short_enabled"
  | "memory_primary_worker_enable_compaction"
  | "memory_primary_worker_recent_context_tokens"
  | "memory_primary_worker_compact_trigger_tokens"
  | "memory_primary_worker_compact_input_max_tokens"
  | "memory_worker_chat_enabled"
  | "memory_worker_chat_max_history_turns"
  | "memory_aichat_enabled"
  | "memory_aichat_max_history_turns"
  | "memory_primary_worker_search_enabled"
  | "memory_primary_worker_search_results"
  | "memory_primary_worker_write_enabled"
  | "memory_worker_search_enabled"
  | "memory_worker_search_results"
  | "memory_worker_write_enabled"
  | "memory_worker_write_successes"
  | "memory_worker_write_failures"
> => {
  const merged: BiolabMemorySettings = {
    ...DEFAULT_BIOLAB_MEMORY,
    ...(settings || {}),
    global_policy: {
      ...DEFAULT_BIOLAB_MEMORY.global_policy,
      ...(settings?.global_policy || {}),
    },
    short_term: {
      primary_worker: {
        ...DEFAULT_BIOLAB_MEMORY.short_term.primary_worker,
        ...(settings?.short_term?.primary_worker || {}),
      },
      worker_chat: {
        ...DEFAULT_BIOLAB_MEMORY.short_term.worker_chat,
        ...(settings?.short_term?.worker_chat || {}),
      },
      aichat: {
        ...DEFAULT_BIOLAB_MEMORY.short_term.aichat,
        ...(settings?.short_term?.aichat || {}),
      },
    },
    long_term: {
      primary_worker: {
        ...DEFAULT_BIOLAB_MEMORY.long_term.primary_worker,
        ...(settings?.long_term?.primary_worker || {}),
      },
      worker: {
        ...DEFAULT_BIOLAB_MEMORY.long_term.worker,
        ...(settings?.long_term?.worker || {}),
      },
    },
  };
  return {
    memory_enable_memory_system: merged.global_policy.enable_memory_system,
    memory_primary_worker_short_enabled: merged.short_term.primary_worker.enabled,
    memory_primary_worker_enable_compaction: merged.short_term.primary_worker.enable_compaction,
    memory_primary_worker_recent_context_tokens:
      merged.short_term.primary_worker.recent_context_tokens,
    memory_primary_worker_compact_trigger_tokens:
      merged.short_term.primary_worker.compact_trigger_tokens,
    memory_primary_worker_compact_input_max_tokens:
      merged.short_term.primary_worker.compact_input_max_tokens,
    memory_worker_chat_enabled: merged.short_term.worker_chat.enabled,
    memory_worker_chat_max_history_turns:
      merged.short_term.worker_chat.max_history_turns,
    memory_aichat_enabled: merged.short_term.aichat.enabled,
    memory_aichat_max_history_turns: merged.short_term.aichat.max_history_turns,
    memory_primary_worker_search_enabled: merged.long_term.primary_worker.search_enabled,
    memory_primary_worker_search_results: merged.long_term.primary_worker.search_results,
    memory_primary_worker_write_enabled: merged.long_term.primary_worker.write_enabled,
    memory_worker_search_enabled: merged.long_term.worker.search_enabled,
    memory_worker_search_results: merged.long_term.worker.search_results,
    memory_worker_write_enabled: merged.long_term.worker.write_enabled,
    memory_worker_write_successes: merged.long_term.worker.write_successes,
    memory_worker_write_failures: merged.long_term.worker.write_failures,
  };
};

const memoryFormToSettings = (
  raw: Partial<SettingsFormValues>,
): BiolabMemorySettings => ({
  global_policy: {
    enable_memory_system:
      raw.memory_enable_memory_system ??
      DEFAULT_BIOLAB_MEMORY.global_policy.enable_memory_system,
  },
  short_term: {
    primary_worker: {
      enabled:
        raw.memory_primary_worker_short_enabled ??
        DEFAULT_BIOLAB_MEMORY.short_term.primary_worker.enabled,
      enable_compaction:
        raw.memory_primary_worker_enable_compaction ??
        DEFAULT_BIOLAB_MEMORY.short_term.primary_worker.enable_compaction,
      recent_context_tokens: toFiniteSettingNumber(
        raw.memory_primary_worker_recent_context_tokens,
        DEFAULT_BIOLAB_MEMORY.short_term.primary_worker.recent_context_tokens,
      ),
      compact_trigger_tokens: toFiniteSettingNumber(
        raw.memory_primary_worker_compact_trigger_tokens,
        DEFAULT_BIOLAB_MEMORY.short_term.primary_worker.compact_trigger_tokens,
      ),
      compact_input_max_tokens: toFiniteSettingNumber(
        raw.memory_primary_worker_compact_input_max_tokens,
        DEFAULT_BIOLAB_MEMORY.short_term.primary_worker.compact_input_max_tokens,
      ),
    },
    worker_chat: {
      enabled:
        raw.memory_worker_chat_enabled ??
        DEFAULT_BIOLAB_MEMORY.short_term.worker_chat.enabled,
      max_history_turns: toFiniteSettingNumber(
        raw.memory_worker_chat_max_history_turns,
        DEFAULT_BIOLAB_MEMORY.short_term.worker_chat.max_history_turns,
      ),
    },
    aichat: {
      enabled:
        raw.memory_aichat_enabled ??
        DEFAULT_BIOLAB_MEMORY.short_term.aichat.enabled,
      max_history_turns: toFiniteSettingNumber(
        raw.memory_aichat_max_history_turns,
        DEFAULT_BIOLAB_MEMORY.short_term.aichat.max_history_turns,
      ),
    },
  },
  long_term: {
    primary_worker: {
      search_enabled:
        raw.memory_primary_worker_search_enabled ??
        DEFAULT_BIOLAB_MEMORY.long_term.primary_worker.search_enabled,
      search_results: toFiniteSettingNumber(
        raw.memory_primary_worker_search_results,
        DEFAULT_BIOLAB_MEMORY.long_term.primary_worker.search_results,
      ),
      write_enabled:
        raw.memory_primary_worker_write_enabled ??
        DEFAULT_BIOLAB_MEMORY.long_term.primary_worker.write_enabled,
    },
    worker: {
      search_enabled:
        raw.memory_worker_search_enabled ??
        DEFAULT_BIOLAB_MEMORY.long_term.worker.search_enabled,
      search_results: toFiniteSettingNumber(
        raw.memory_worker_search_results,
        DEFAULT_BIOLAB_MEMORY.long_term.worker.search_results,
      ),
      write_enabled:
        raw.memory_worker_write_enabled ??
        DEFAULT_BIOLAB_MEMORY.long_term.worker.write_enabled,
      write_successes:
        raw.memory_worker_write_successes ??
        DEFAULT_BIOLAB_MEMORY.long_term.worker.write_successes,
      write_failures:
        raw.memory_worker_write_failures ??
        DEFAULT_BIOLAB_MEMORY.long_term.worker.write_failures,
    },
  },
});

const executionSessionSettingsToForm = (
  settings?: WorkerExecutionSessionSettings,
): Pick<
  SettingsFormValues,
  | "execution_session_enabled"
  | "execution_session_default_mode"
  | "execution_session_allow_resume"
  | "execution_session_python_enabled"
  | "execution_session_auto_checkpoint_enabled"
  | "execution_session_checkpoint_extensions"
  | "execution_session_max_checkpoints_per_session"
> => {
  const merged: WorkerExecutionSessionSettings = {
    ...DEFAULT_WORKER_EXECUTION_SESSION,
    ...(settings || {}),
    checkpoint_extensions: normalizeSuffixList(
      settings?.checkpoint_extensions ||
        DEFAULT_WORKER_EXECUTION_SESSION.checkpoint_extensions,
    ),
  };
  return {
    execution_session_enabled: merged.enabled,
    execution_session_default_mode: merged.default_mode,
    execution_session_allow_resume: merged.allow_resume,
    execution_session_python_enabled: merged.python_enabled,
    execution_session_auto_checkpoint_enabled: merged.auto_checkpoint_enabled,
    execution_session_checkpoint_extensions: merged.checkpoint_extensions,
    execution_session_max_checkpoints_per_session:
      merged.max_checkpoints_per_session,
  };
};

const executionSessionFormToSettings = (
  raw: Partial<SettingsFormValues>,
): WorkerExecutionSessionSettings => ({
  ...DEFAULT_WORKER_EXECUTION_SESSION,
  enabled:
    raw.execution_session_enabled ?? DEFAULT_WORKER_EXECUTION_SESSION.enabled,
  default_mode:
    (raw.execution_session_default_mode as WorkerExecutionSessionSettings["default_mode"]) ||
    DEFAULT_WORKER_EXECUTION_SESSION.default_mode,
  allow_resume:
    raw.execution_session_allow_resume ??
    DEFAULT_WORKER_EXECUTION_SESSION.allow_resume,
  python_enabled:
    raw.execution_session_python_enabled ??
    DEFAULT_WORKER_EXECUTION_SESSION.python_enabled,
  auto_checkpoint_enabled:
    raw.execution_session_auto_checkpoint_enabled ??
    DEFAULT_WORKER_EXECUTION_SESSION.auto_checkpoint_enabled,
  checkpoint_extensions: normalizeSuffixList(
    raw.execution_session_checkpoint_extensions ||
      DEFAULT_WORKER_EXECUTION_SESSION.checkpoint_extensions,
  ),
  max_checkpoints_per_session: toFiniteSettingNumber(
    raw.execution_session_max_checkpoints_per_session,
    DEFAULT_WORKER_EXECUTION_SESSION.max_checkpoints_per_session,
  ),
});

const renderSkillPreview = (skill: {
  type?: string;
  function_name?: string;
  handler?: string;
  function_schema?: Record<string, unknown>;
  prompt_markdown?: string;
  examples_markdown?: string;
}) => (
  <div style={{ marginTop: 12 }}>
    <Space wrap size={[8, 8]} style={{ marginBottom: 8 }}>
      {skill?.type ? <Tag>{skill.type}</Tag> : null}
      {skill?.function_name ? (
        <Tag color="blue">{skill.function_name}</Tag>
      ) : null}
      {skill?.handler ? <Tag color="purple">{skill.handler}</Tag> : null}
    </Space>
    {skill?.prompt_markdown ? (
      <details style={{ marginBottom: 8 }}>
        <summary style={{ cursor: "pointer", fontWeight: 600 }}>
          Prompt Preview
        </summary>
        <pre style={{ whiteSpace: "pre-wrap", marginTop: 8, fontSize: 12 }}>
          {skill.prompt_markdown}
        </pre>
      </details>
    ) : null}
    {skill?.function_schema && Object.keys(skill.function_schema).length > 0 ? (
      <details style={{ marginBottom: 8 }}>
        <summary style={{ cursor: "pointer", fontWeight: 600 }}>
          Function Schema
        </summary>
        <pre style={{ whiteSpace: "pre-wrap", marginTop: 8, fontSize: 12 }}>
          {JSON.stringify(skill.function_schema, null, 2)}
        </pre>
      </details>
    ) : null}
    {skill?.examples_markdown ? (
      <details>
        <summary style={{ cursor: "pointer", fontWeight: 600 }}>
          Examples Preview
        </summary>
        <pre style={{ whiteSpace: "pre-wrap", marginTop: 8, fontSize: 12 }}>
          {skill.examples_markdown}
        </pre>
      </details>
    ) : null}
  </div>
);

const createProviderDraft = (providerId: string) => ({
  [providerId]: {
    display_name: providerId,
    provider_type: "openai_compatible",
    base_url: "",
    api_version: "",
    api_key_source: "secret",
    api_key_env: "",
    command: "",
    oauth_auth_file: "",
    enabled: true,
    has_api_key: false,
    api_key_masked: "",
    api_key: "",
    clear_api_key: false,
  },
});

const SettingsPage: React.FC = () => {
  const [activeMenu, setActiveMenu] = useState<SettingsMenuKey>("model-routing");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [resetDialog, resetDialogHolder] = Modal.useModal();
  const resetOpen = useRef(false);
  const [skillSettings, setSkillSettings] =
    useState<BiolabSkillsSettings>(DEFAULT_SKILLS);
  const [workerSkillSettings, setWorkerSkillSettings] =
    useState<WorkerSkillsSettings>(DEFAULT_WORKER_SKILLS);
  const [modelProviders, setModelProviders] = useState<ModelProvidersSettings>(
    DEFAULT_MODEL_PROVIDERS,
  );
  const [modelRoutes, setModelRoutes] =
    useState<ModelRoutesSettings>(DEFAULT_MODEL_ROUTES);
  const [providerPresets, setProviderPresets] = useState<ModelProviderPreset[]>([]);
  const [savedModelRoutes, setSavedModelRoutes] = useState<ModelRoutesSettings>({});
  const [providerVisionTests, setProviderVisionTests] = useState<Record<string, boolean>>({});
  const liveProviderSettings = useRef({providers:modelProviders, routes:modelRoutes, vision:providerVisionTests});
  liveProviderSettings.current = {providers:modelProviders, routes:modelRoutes, vision:providerVisionTests};
  useEffect(() => {
    let disposed = false;
    apis.modelProviderCatalog().then(res => { if (!disposed) setProviderPresets(res.data || []); })
      .catch(() => { if (!disposed) message.warning('Provider presets are unavailable. Existing profiles are unchanged.'); });
    return () => { disposed = true; };
  }, []);
  const [networkProxySettings, setNetworkProxySettings] =
    useState<NetworkProxySettings>(DEFAULT_NETWORK_PROXY);
  const [proxyTesting, setProxyTesting] = useState(false);
  const [proxyTestResult, setProxyTestResult] =
    useState<NetworkProxyTestVO | null>(null);
  const [biolabSkillQuery, setBiolabSkillQuery] = useState("");
  const [workerSkillQuery, setWorkerSkillQuery] = useState("");
  const [biolabSkillCategory, setBiolabSkillCategory] = useState("all");
  const [workerSkillCategory, setWorkerSkillCategory] = useState("all");
  const [providerTestingId, setProviderTestingId] = useState("");
  const [providerTestResults, setProviderTestResults] = useState<
    Record<string, ModelProviderTestVO | null>
  >({});
  const [codexLoginStartingId, setCodexLoginStartingId] = useState("");
  const [codexLogoutId, setCodexLogoutId] = useState("");
  const [codexLoginStatuses, setCodexLoginStatuses] = useState<
    Record<string, CodexOAuthLoginStatusVO | null>
  >({});
  const [systemUpdateInfo, setSystemUpdateInfo] =
    useState<SystemUpdateInfoVO | null>(null);
  const [systemUpdateStatus, setSystemUpdateStatus] =
    useState<SystemUpdateStatusVO | null>(null);
  const [systemUpdateChecking, setSystemUpdateChecking] = useState(false);
  const [systemUpdating, setSystemUpdating] = useState(false);
  const systemUpdateInfoRequestedRef = useRef(false);
  const [form] = Form.useForm<SettingsFormValues>();

  const watchedFullReadSuffixes = Form.useWatch("full_read_suffixes", form);
  const watchedForceMetaSuffixes = Form.useWatch("force_meta_suffixes", form);
  const memorySystemEnabled =
    Form.useWatch("memory_enable_memory_system", form) ?? true;
  const proxyEnabled = Form.useWatch("proxy_enabled", form) ?? false;
  const fullReadSuffixes = useMemo(
    () => normalizeSuffixList(watchedFullReadSuffixes),
    [watchedFullReadSuffixes],
  );
  const forceMetaSuffixes = useMemo(
    () => normalizeSuffixList(watchedForceMetaSuffixes),
    [watchedForceMetaSuffixes],
  );

  const overlapSuffixes = useMemo(() => {
    const fullSet = new Set(fullReadSuffixes);
    return forceMetaSuffixes.filter((item) => fullSet.has(item));
  }, [forceMetaSuffixes, fullReadSuffixes]);

  const biolabSkillEntries = useMemo(
    () => Object.entries(skillSettings || {}),
    [skillSettings],
  );
  const workerSkillEntries = useMemo(
    () => Object.entries(workerSkillSettings || {}),
    [workerSkillSettings],
  );
  const modelRouteEntries = useMemo(
    () => Object.entries(modelRoutes || {}),
    [modelRoutes],
  );
  const fixedProviderIds = useMemo(
    () => new Set(["default_openai", "default_openrouter", "default_openai_codex"]),
    [],
  );
  const currentSystemUpdateStatus =
    systemUpdateStatus || systemUpdateInfo?.update_status || null;
  const isSystemUpdateRunning = RUNNING_UPDATE_STATES.has(
    String(currentSystemUpdateStatus?.state || ""),
  );
  const hasSystemUpdate = !!systemUpdateInfo?.has_update;
  const systemUpdateBlocked =
    hasSystemUpdate && !systemUpdateInfo?.can_auto_update;

  const biolabSkillCategories = useMemo(
    () =>
      Array.from(
        new Set(
          biolabSkillEntries
            .map(([, skill]) => String(skill?.category || "").trim())
            .filter(Boolean),
        ),
      ).sort(),
    [biolabSkillEntries],
  );

  const workerSkillCategories = useMemo(
    () =>
      Array.from(
        new Set(
          workerSkillEntries
            .map(([, skill]) => String(skill?.category || "").trim())
            .filter(Boolean),
        ),
      ).sort(),
    [workerSkillEntries],
  );

  const filteredBiolabSkillEntries = useMemo(
    () => filterSkillEntries(biolabSkillEntries, biolabSkillQuery, biolabSkillCategory),
    [biolabSkillEntries, biolabSkillQuery, biolabSkillCategory],
  );

  const filteredWorkerSkillEntries = useMemo(
    () => filterSkillEntries(workerSkillEntries, workerSkillQuery, workerSkillCategory),
    [workerSkillEntries, workerSkillQuery, workerSkillCategory],
  );

  const loadSettings = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apis.getAppSettings();
      const data = (res?.data || {}) as AppSettingsVO;
      const routing = data?.biolab_context_routing || DEFAULT_ROUTING;
      const tokenBudgets = data?.biolab_token_budgets || DEFAULT_TOKEN_BUDGETS;
      const contextStrategy =
        data?.biolab_context_strategy || DEFAULT_CONTEXT_STRATEGY;
      const biolabMemory = data?.biolab_memory || DEFAULT_BIOLAB_MEMORY;
      const skills = data?.biolab_skills || DEFAULT_SKILLS;
      const workerSkills = data?.worker_skills || DEFAULT_WORKER_SKILLS;
      const workerSkillRuntime =
        data?.worker_skill_runtime || DEFAULT_WORKER_SKILL_RUNTIME;
      const workerRepoSkillDefaults =
        data?.worker_repo_skill_defaults || DEFAULT_WORKER_REPO_SKILL_DEFAULTS;
      const workerExecutionSession =
        data?.worker_execution_session || DEFAULT_WORKER_EXECUTION_SESSION;
      const workerResources =
        data?.worker_resources || DEFAULT_WORKER_RESOURCES;
      const providers = data?.model_providers || DEFAULT_MODEL_PROVIDERS;
      const routes = data?.model_routes || DEFAULT_MODEL_ROUTES;
      const networkProxy = data?.network_proxy || DEFAULT_NETWORK_PROXY;
      setSkillSettings(skills);
      setWorkerSkillSettings(workerSkills);
      setModelProviders(providers);
      setModelRoutes(routes);
      setSavedModelRoutes(routes);
      setNetworkProxySettings(networkProxy);
      setProxyTestResult(null);
      setProviderTestResults({});
      form.setFieldsValue({
        ...DEFAULT_ROUTING,
        ...DEFAULT_TOKEN_BUDGETS,
        ...DEFAULT_CONTEXT_STRATEGY,
        ...DEFAULT_MEMORY_FORM,
        ...DEFAULT_WORKER_SKILL_RUNTIME,
        ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
        ...DEFAULT_WORKER_EXECUTION_SESSION_FORM,
        ...routing,
        ...tokenBudgets,
        ...contextStrategy,
        ...memorySettingsToForm(biolabMemory),
        ...workerSkillRuntime,
        ...workerRepoSkillDefaults,
        ...executionSessionSettingsToForm(workerExecutionSession),
        worker_memory_limit_gb: toFiniteSettingNumber(
          workerResources.memory_limit_gb,
          DEFAULT_WORKER_RESOURCES.memory_limit_gb,
        ),
        proxy_enabled: networkProxy.enabled,
        proxy_url: "",
        proxy_apply_to_workers: networkProxy.apply_to_workers,
        proxy_bypass_hosts: networkProxy.bypass_hosts,
      });
    } catch (err: unknown) {
      message.error(getApiErrorMessage(err, "Failed to load settings."));
      setSkillSettings(DEFAULT_SKILLS);
      setWorkerSkillSettings(DEFAULT_WORKER_SKILLS);
      setModelProviders(DEFAULT_MODEL_PROVIDERS);
      setModelRoutes(DEFAULT_MODEL_ROUTES);
      setNetworkProxySettings(DEFAULT_NETWORK_PROXY);
      setProxyTestResult(null);
      setProviderTestResults({});
      form.setFieldsValue({
        ...DEFAULT_ROUTING,
        ...DEFAULT_TOKEN_BUDGETS,
        ...DEFAULT_CONTEXT_STRATEGY,
        ...DEFAULT_MEMORY_FORM,
        ...DEFAULT_WORKER_SKILL_RUNTIME,
        ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
        ...DEFAULT_WORKER_EXECUTION_SESSION_FORM,
        worker_memory_limit_gb: DEFAULT_WORKER_RESOURCES.memory_limit_gb,
        proxy_enabled: DEFAULT_NETWORK_PROXY.enabled,
        proxy_url: "",
        proxy_apply_to_workers: DEFAULT_NETWORK_PROXY.apply_to_workers,
        proxy_bypass_hosts: DEFAULT_NETWORK_PROXY.bypass_hosts,
      });
    } finally {
      setLoading(false);
    }
  }, [form]);

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

  const onSave = async () => {
    try {
      if (Object.values(modelRoutes).some((route) => route.enabled && !String(route.model || '').trim())) {
        message.error("Select or enter a model version for each enabled AI role.");
        return;
      }
      if (Object.values(modelRoutes).some(route => route.enabled && !modelProviders[route.provider_id]?.enabled)) {
        message.error("Select an enabled provider for each enabled AI role.");
        return;
      }
      const raw = await form.validateFields();
      const proxyUrlDraft = String(raw.proxy_url || "").trim();
      const proxyPatch = proxySettingsPatch(networkProxySettings, {
        enabled: raw.proxy_enabled,
        apply_to_workers: raw.proxy_apply_to_workers,
        bypass_hosts: raw.proxy_bypass_hosts,
        ...(proxyUrlDraft ? { proxy_url: proxyUrlDraft } : {}),
      });
      const payload: AppSettingsPatch = {
        biolab_context_routing: {
          ...DEFAULT_ROUTING,
          ...raw,
          full_read_suffixes: normalizeSuffixList(raw.full_read_suffixes),
          force_meta_suffixes: normalizeSuffixList(raw.force_meta_suffixes),
          decode_encodings: normalizeEncodingList(raw.decode_encodings),
        },
        biolab_token_budgets: {
          ...DEFAULT_TOKEN_BUDGETS,
          primary_worker: toFiniteSettingNumber(raw.primary_worker, DEFAULT_TOKEN_BUDGETS.primary_worker),
          worker: toFiniteSettingNumber(raw.worker, DEFAULT_TOKEN_BUDGETS.worker),
        },
        biolab_context_strategy: {
          ...DEFAULT_CONTEXT_STRATEGY,
          use_structured_cards:
            raw.use_structured_cards ??
            DEFAULT_CONTEXT_STRATEGY.use_structured_cards,
          max_cards_per_call: toFiniteSettingNumber(
            raw.max_cards_per_call,
            DEFAULT_CONTEXT_STRATEGY.max_cards_per_call,
          ),
          max_card_chars: toFiniteSettingNumber(
            raw.max_card_chars,
            DEFAULT_CONTEXT_STRATEGY.max_card_chars,
          ),
          enable_plan_diff:
            raw.enable_plan_diff ?? DEFAULT_CONTEXT_STRATEGY.enable_plan_diff,
        },
        biolab_memory: {
          ...memoryFormToSettings(raw),
        },
        biolab_skills: skillSettings,
        worker_skills: workerSkillSettings,
        worker_skill_runtime: {
          ...DEFAULT_WORKER_SKILL_RUNTIME,
          chat_max_sections: toFiniteSettingNumber(
            raw.chat_max_sections,
            DEFAULT_WORKER_SKILL_RUNTIME.chat_max_sections,
          ),
          chat_max_chars: toFiniteSettingNumber(
            raw.chat_max_chars,
            DEFAULT_WORKER_SKILL_RUNTIME.chat_max_chars,
          ),
          execution_max_sections: toFiniteSettingNumber(
            raw.execution_max_sections,
            DEFAULT_WORKER_SKILL_RUNTIME.execution_max_sections,
          ),
          execution_max_chars: toFiniteSettingNumber(
            raw.execution_max_chars,
            DEFAULT_WORKER_SKILL_RUNTIME.execution_max_chars,
          ),
          allow_repo_install:
            raw.allow_repo_install ??
            DEFAULT_WORKER_SKILL_RUNTIME.allow_repo_install,
          allow_repo_ingest:
            raw.allow_repo_ingest ??
            DEFAULT_WORKER_SKILL_RUNTIME.allow_repo_ingest,
        },
        worker_repo_skill_defaults: {
          ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
          default_repo_language:
            (raw.default_repo_language as WorkerRepoSkillDefaultsSettings["default_repo_language"]) ||
            DEFAULT_WORKER_REPO_SKILL_DEFAULTS.default_repo_language,
          description_max_chars: toFiniteSettingNumber(
            raw.description_max_chars,
            DEFAULT_WORKER_REPO_SKILL_DEFAULTS.description_max_chars,
          ),
          prompt_markdown_max_chars: toFiniteSettingNumber(
            raw.prompt_markdown_max_chars,
            DEFAULT_WORKER_REPO_SKILL_DEFAULTS.prompt_markdown_max_chars,
          ),
          examples_markdown_max_chars: toFiniteSettingNumber(
            raw.examples_markdown_max_chars,
            DEFAULT_WORKER_REPO_SKILL_DEFAULTS.examples_markdown_max_chars,
          ),
          include_local_skills_in_execution:
            raw.include_local_skills_in_execution ??
            DEFAULT_WORKER_REPO_SKILL_DEFAULTS.include_local_skills_in_execution,
        },
        worker_execution_session: executionSessionFormToSettings(raw),
        worker_resources: {
          memory_limit_gb: toFiniteSettingNumber(
            raw.worker_memory_limit_gb,
            DEFAULT_WORKER_RESOURCES.memory_limit_gb,
          ),
        },
        ...(proxyPatch ? { network_proxy: proxyPatch } : {}),
      };
      setSaving(true);
      const res = await apis.updateAppSettings(payload);
      const next = (res?.data || {}) as AppSettingsVO;
      setSkillSettings(
        next?.biolab_skills || payload.biolab_skills || DEFAULT_SKILLS,
      );
      setWorkerSkillSettings(
        next?.worker_skills || payload.worker_skills || DEFAULT_WORKER_SKILLS,
      );
      setModelProviders(
        next?.model_providers ||
          payload.model_providers ||
          DEFAULT_MODEL_PROVIDERS,
      );
      setModelRoutes(
        next?.model_routes || payload.model_routes || DEFAULT_MODEL_ROUTES,
      );
      setSavedModelRoutes(next?.model_routes || payload.model_routes || DEFAULT_MODEL_ROUTES);
      const nextNetworkProxy =
        next?.network_proxy ||
        payload.network_proxy ||
        DEFAULT_NETWORK_PROXY;
      setNetworkProxySettings(nextNetworkProxy as NetworkProxySettings);
      setProxyTestResult(null);
      form.setFieldsValue({
        ...DEFAULT_ROUTING,
        ...DEFAULT_TOKEN_BUDGETS,
        ...DEFAULT_CONTEXT_STRATEGY,
        ...DEFAULT_MEMORY_FORM,
        ...DEFAULT_WORKER_SKILL_RUNTIME,
        ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
        ...DEFAULT_WORKER_EXECUTION_SESSION_FORM,
        ...(next?.biolab_context_routing ||
          payload.biolab_context_routing ||
          {}),
        ...(next?.biolab_token_budgets || payload.biolab_token_budgets || {}),
        ...(next?.biolab_context_strategy ||
          payload.biolab_context_strategy ||
          {}),
        ...memorySettingsToForm(
          (next?.biolab_memory ||
            payload.biolab_memory ||
            DEFAULT_BIOLAB_MEMORY) as BiolabMemorySettings,
        ),
        ...(next?.worker_skill_runtime || payload.worker_skill_runtime || {}),
        ...(next?.worker_repo_skill_defaults ||
          payload.worker_repo_skill_defaults ||
          {}),
        ...executionSessionSettingsToForm(
          (next?.worker_execution_session ||
            payload.worker_execution_session ||
            DEFAULT_WORKER_EXECUTION_SESSION) as WorkerExecutionSessionSettings,
        ),
        proxy_enabled: nextNetworkProxy.enabled,
        proxy_url: "",
        proxy_apply_to_workers: nextNetworkProxy.apply_to_workers,
        proxy_bypass_hosts: nextNetworkProxy.bypass_hosts,
      });
      message.success("Settings saved.");
    } catch (err: unknown) {
      if (isFormValidationError(err)) return;
      message.error(getApiErrorMessage(err, "Failed to save settings."));
    } finally {
      setSaving(false);
    }
  };

  const onReset = async () => {
    setSaving(true);
    try {
      const res = await apis.resetAppSettings();
      const data = (res?.data || {}) as AppSettingsVO;
      setSkillSettings(data?.biolab_skills || DEFAULT_SKILLS);
      setWorkerSkillSettings(data?.worker_skills || DEFAULT_WORKER_SKILLS);
      setModelProviders(data?.model_providers || DEFAULT_MODEL_PROVIDERS);
      setModelRoutes(data?.model_routes || DEFAULT_MODEL_ROUTES);
      setSavedModelRoutes(data?.model_routes || DEFAULT_MODEL_ROUTES);
      const networkProxy = data?.network_proxy || DEFAULT_NETWORK_PROXY;
      setNetworkProxySettings(networkProxy);
      setProxyTestResult(null);
      setProviderTestResults({});
      form.setFieldsValue({
        ...DEFAULT_ROUTING,
        ...DEFAULT_TOKEN_BUDGETS,
        ...DEFAULT_CONTEXT_STRATEGY,
        ...DEFAULT_MEMORY_FORM,
        ...DEFAULT_WORKER_SKILL_RUNTIME,
        ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
        ...DEFAULT_WORKER_EXECUTION_SESSION_FORM,
        ...(data?.biolab_context_routing || DEFAULT_ROUTING),
        ...(data?.biolab_token_budgets || DEFAULT_TOKEN_BUDGETS),
        ...(data?.biolab_context_strategy || DEFAULT_CONTEXT_STRATEGY),
        ...memorySettingsToForm(
          (data?.biolab_memory ||
            DEFAULT_BIOLAB_MEMORY) as BiolabMemorySettings,
        ),
        ...(data?.worker_skill_runtime || DEFAULT_WORKER_SKILL_RUNTIME),
        ...(data?.worker_repo_skill_defaults ||
          DEFAULT_WORKER_REPO_SKILL_DEFAULTS),
        ...executionSessionSettingsToForm(
          (data?.worker_execution_session ||
            DEFAULT_WORKER_EXECUTION_SESSION) as WorkerExecutionSessionSettings,
        ),
        proxy_enabled: networkProxy.enabled,
        proxy_url: "",
        proxy_apply_to_workers: networkProxy.apply_to_workers,
        proxy_bypass_hosts: networkProxy.bypass_hosts,
      });
      message.success("Settings reset to defaults.");
    } catch (err: unknown) {
      message.error(getApiErrorMessage(err, "Failed to reset settings."));
    } finally {
      setSaving(false);
    }
  };

  // This endpoint resets the entire app, even when invoked on a single settings tab.
  const confirmReset = () => {
    if (saving || resetOpen.current) return;
    resetOpen.current = true;
    let pending: Promise<void> | undefined;
    resetDialog.confirm({
      title: "Reset all settings?",
      content: "This resets BioGPT across all tabs and clears saved model API keys and proxy credentials. You will need to configure those connections again. This cannot be undone.",
      okText: "Reset all settings",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      autoFocusButton: "cancel",
      onOk: () => pending ??= onReset(),
      afterClose: () => { resetOpen.current = false; },
    });
  };
  const resetButton = (
    <Button data-bio-help="settings.reset" danger icon={<ReloadOutlined />} onClick={confirmReset} disabled={saving}>
      Reset all settings
    </Button>
  );

  const updateProviderField = <K extends keyof ModelProviderSetting>(
    providerId: string,
    field: K,
    value: ModelProviderSetting[K],
  ) => {
    setProviderTestResults(previous => ({...previous, [providerId]:null}));
    setModelProviders((prev) => ({
      ...prev,
      [providerId]: {
        ...(prev[providerId] || createProviderDraft(providerId)[providerId]),
        [field]: value,
      },
    }));
  };

  const addProvider = (preset: ModelProviderPreset) => {
    const providerId = `${preset.id}_${Date.now()}`;
    setModelProviders((prev) => ({
      ...prev,
      [providerId]: providerDraft(preset),
    }));
  };

  const removeProvider = (providerId: string) => {
    setModelProviders((prev) => {
      const next = { ...prev };
      delete next[providerId];
      return next;
    });
    setProviderTestResults((prev) => {
      const next = { ...prev };
      delete next[providerId];
      return next;
    });
    setModelRoutes((prev) => {
      const next: ModelRoutesSettings = {};
      Object.entries(prev || {}).forEach(([routeId, route]) => {
        next[routeId] = {
          ...route,
          provider_id:
            route?.provider_id === providerId ? "" : route?.provider_id || "",
        };
      });
      return next;
    });
  };

  const updateRouteField = <K extends keyof ModelRouteSetting>(
    routeId: string,
    field: K,
    value: ModelRouteSetting[K],
  ) => {
    setModelRoutes((prev) => ({
      ...prev,
      [routeId]: {
        ...(prev[routeId] || {
          display_name: routeId,
          provider_id: "",
          model: "",
          enabled: true,
        }),
        [field]: value,
      },
    }));
  };

  const loadSystemUpdateInfo = useCallback(async (fetch = true, showToast = false) => {
    setSystemUpdateChecking(true);
    try {
      const res = await apis.checkSystemUpdate(fetch);
      const next = (res?.data || null) as SystemUpdateInfoVO | null;
      setSystemUpdateInfo(next);
      setSystemUpdateStatus(next?.update_status || null);
      if (showToast) {
        message.success(
          next?.has_update
            ? "Update check complete. Update available."
            : "Update check complete. Already up to date.",
        );
      }
    } catch (err: unknown) {
      message.error(
        getApiErrorMessage(err, "GitHub check timed out. Showing cached update status; try again later."),
      );
    } finally {
      setSystemUpdateChecking(false);
    }
  }, []);

  const pollSystemUpdateStatus = useCallback(async () => {
    try {
      const res = await apis.getSystemUpdateStatus();
      const next = (res?.data || null) as SystemUpdateStatusVO | null;
      setSystemUpdateStatus(next);
      if (next?.state === "success") {
        setSystemUpdating(false);
        message.success("Project update complete. Refreshing app...");
        setTimeout(() => window.location.reload(), 2500);
      } else if (next?.state === "error") {
        setSystemUpdating(false);
        message.error(next?.message || "Project update failed.");
      }
    } catch (_err: unknown) {
      // Backend may be restarting during update. Keep polling quietly.
    }
  }, []);

  const startSystemUpdate = () => {
    Modal.confirm({
      title: "Update syrBioGPT project now?",
      content:
        "This will pull the latest GitHub code and rebuild/restart Docker services. The page may be unavailable briefly during restart.",
      okText: "Update now",
      cancelText: "Cancel",
      onOk: async () => {
        setSystemUpdating(true);
        try {
          const res = await apis.startSystemUpdate();
          setSystemUpdateStatus(
            (res?.data || null) as SystemUpdateStatusVO | null,
          );
          message.success("Project update started.");
        } catch (err: unknown) {
          setSystemUpdating(false);
          message.error(
            getApiErrorMessage(err, "Failed to start project update."),
          );
        }
      },
    });
  };

  useEffect(() => {
    if (
      activeMenu === "system-update" &&
      !systemUpdateInfoRequestedRef.current
    ) {
      systemUpdateInfoRequestedRef.current = true;
      loadSystemUpdateInfo(false);
    }
  }, [activeMenu, loadSystemUpdateInfo]);

  useEffect(() => {
    if (!isSystemUpdateRunning && !systemUpdating) return undefined;
    const timer = window.setInterval(pollSystemUpdateStatus, 3000);
    return () => window.clearInterval(timer);
  }, [isSystemUpdateRunning, pollSystemUpdateStatus, systemUpdating]);

  const testProvider = async (providerId: string) => {
    const provider = modelProviders?.[providerId];
    if (!provider) return;
    const route = modelRouteEntries.find(([, r]) => r.provider_id === providerId)?.[1];
    const routedModel = testModel(provider, route);
    if (!routedModel) { message.warning('Select a test model first.'); return; }
    const vision = Boolean(providerVisionTests[providerId]);
    const requestKey = probeKey(provider, routedModel, vision);
    const isCurrent = () => {
      const live = liveProviderSettings.current;
      const current = live.providers[providerId];
      const currentRoute = Object.values(live.routes).find(r => r.provider_id === providerId);
      return current && requestKey === probeKey(current, testModel(current,currentRoute), Boolean(live.vision[providerId]));
    };
    setProviderTestingId(providerId);
    try {
      const res = await apis.testModelProvider({
        provider_id: providerId,
        provider,
        api_key: String(provider?.api_key || "").trim() || undefined,
        model: routedModel || undefined,
        test_vision: vision,
      });
      const data = (res?.data || null) as ModelProviderTestVO | null;
      if (!isCurrent()) return;
      if (!data?.ok) {
        setProviderTestResults((prev) => ({ ...prev, [providerId]: data }));
        message.error(
          String(data?.error || res?.msg || "Provider test failed"),
        );
        return;
      }
      setProviderTestResults((prev) => ({ ...prev, [providerId]: data }));
      message.success(
        `Provider test ok: ${provider?.display_name || providerId}`,
      );
    } catch (err: unknown) {
      if (!isCurrent()) return;
      const msg = getApiErrorMessage(err, "Provider test failed");
      setProviderTestResults((prev) => ({ ...prev, [providerId]: null }));
      message.error(msg);
    } finally {
      setProviderTestingId("");
    }
  };

  const testNetworkProxy = async () => {
    const proxyUrlDraft = String(form.getFieldValue("proxy_url") || "").trim();
    if (!proxyUrlDraft && !networkProxySettings.has_proxy_url) {
      message.warning("Enter a proxy URL first.");
      return;
    }
    setProxyTesting(true);
    setProxyTestResult(null);
    try {
      const res = await apis.testNetworkProxy({
        proxy_url: proxyUrlDraft || undefined,
      });
      const data = (res?.data || null) as NetworkProxyTestVO | null;
      setProxyTestResult(data);
      if (!data?.ok) {
        message.error(String(data?.error || res?.msg || "Proxy test failed"));
        return;
      }
      message.success(`Proxy connected in ${data.elapsed_ms ?? 0} ms.`);
    } catch (err: unknown) {
      setProxyTestResult({
        ok: false,
        error: getApiErrorMessage(err, "Proxy test failed"),
      });
      message.error(getApiErrorMessage(err, "Proxy test failed"));
    } finally {
      setProxyTesting(false);
    }
  };

  const startCodexOAuthLogin = async (providerId: string) => {
    const provider = modelProviders?.[providerId];
    if (!provider || provider.provider_type !== "openai_codex_oauth") return;
    setProviderTestResults(previous => ({...previous,[providerId]:null}));
    setCodexLoginStartingId(providerId);
    try {
      const res = await apis.startCodexOAuthLogin({
        provider_id: providerId,
        provider,
      });
      const data = (res?.data || null) as CodexOAuthLoginStatusVO | null;
      setCodexLoginStatuses((prev) => ({ ...prev, [providerId]: data }));
      if (!data?.ok) {
        message.error(String(data?.error || res?.msg || "Codex OAuth login failed"));
        return;
      }
      message.success("Codex OAuth login started.");
    } catch (err: unknown) {
      message.error(getApiErrorMessage(err, "Codex OAuth login failed"));
    } finally {
      setCodexLoginStartingId("");
    }
  };

  const cancelCodexOAuthLogin = async (providerId: string) => {
    const sessionId = codexLoginStatuses[providerId]?.session_id;
    if (!sessionId) return;
    try {
      const res = await apis.cancelCodexOAuthLogin(sessionId);
      setCodexLoginStatuses((prev) => ({
        ...prev,
        [providerId]: (res?.data || null) as CodexOAuthLoginStatusVO | null,
      }));
    } catch (err: unknown) {
      message.error(getApiErrorMessage(err, "Failed to cancel Codex login"));
    }
  };

  const logoutCodexOAuth = (providerId: string) => {
    const provider = modelProviders?.[providerId];
    if (!provider || provider.provider_type !== "openai_codex_oauth") return;
    Modal.confirm({
      title: "Log out Codex OAuth?",
      content:
        "This clears the local Codex OAuth auth file for this provider. Re-auth is required before Task Studio or Specialist routes can use it again.",
      okText: "Logout",
      okButtonProps: { danger: true },
      onOk: async () => {
        setCodexLogoutId(providerId);
        try {
          const res = await apis.logoutCodexOAuth({
            provider_id: providerId,
            provider,
          });
          const data = (res?.data || null) as CodexOAuthLoginStatusVO | null;
          if (!data?.ok) {
            message.error(String(data?.error || res?.msg || "Codex OAuth logout failed"));
            return;
          }
          setCodexLoginStatuses((prev) => ({ ...prev, [providerId]: null }));
          setProviderTestResults((prev) => ({ ...prev, [providerId]: null }));
          message.success("Codex OAuth logged out.");
          await loadSettings();
        } catch (err: unknown) {
          message.error(getApiErrorMessage(err, "Codex OAuth logout failed"));
        } finally {
          setCodexLogoutId("");
        }
      },
    });
  };

  useEffect(() => {
    const runningProviderIds = Object.entries(codexLoginStatuses)
      .filter(([, status]) => status?.state === "running" && status?.session_id)
      .map(([providerId]) => providerId);
    if (runningProviderIds.length === 0) return undefined;

    const timer = window.setInterval(() => {
      runningProviderIds.forEach((providerId) => {
        const sessionId = codexLoginStatuses[providerId]?.session_id;
        if (!sessionId) return;
        apis
          .getCodexOAuthLoginStatus(sessionId)
          .then((res) => {
            const data = (res?.data || null) as CodexOAuthLoginStatusVO | null;
            if (!data) return;
            const previousState = codexLoginStatuses[providerId]?.state;
            setCodexLoginStatuses((prev) => ({ ...prev, [providerId]: data }));
            if (data.state === "success" && previousState !== "success") {
              message.success("Codex OAuth login completed.");
              setModelProviders(previous => ({...previous, [providerId]: {...previous[providerId], has_api_key:true}}));
              setProviderTestResults(previous => ({...previous,[providerId]:null}));
            } else if (data.state === "error" && previousState !== "error") {
              message.error(String(data.error || "Codex OAuth login failed"));
            }
          })
          .catch((err: unknown) => {
            message.error(getApiErrorMessage(err, "Failed to poll Codex login"));
          });
      });
    }, 2500);

    return () => window.clearInterval(timer);
  }, [codexLoginStatuses]);

  return (
    <div className="settings-page">
      {resetDialogHolder}
      <div className="settings-shell settings-shell--simple">
        <section className="settings-content">
          <div className="settings-simple-toolbar">
            <Space wrap>
              <Button
                data-bio-help="settings.models"
                type={activeMenu === "model-routing" ? "primary" : "default"}
                onClick={() => setActiveMenu("model-routing")}
              >
                AI Models
              </Button>
              <Button
                data-bio-help="settings.proxy"
                type={activeMenu === "network-proxy" ? "primary" : "default"}
                onClick={() => setActiveMenu("network-proxy")}
              >
                Network Proxy
              </Button>
              <Button
                data-bio-help="settings.resources"
                type={activeMenu === "worker-runtime" ? "primary" : "default"}
                onClick={() => setActiveMenu("worker-runtime")}
              >
                Specialist Runtime
              </Button>
              <Button
                data-bio-help="settings.update"
                icon={<CloudDownloadOutlined />}
                type={activeMenu === "system-update" ? "primary" : "default"}
                onClick={() => setActiveMenu("system-update")}
              >
                Update
              </Button>
            </Space>
          </div>

          {loading ? (
            <div className="settings-loading">
              <Spin />
            </div>
          ) : null}

          {!loading && activeMenu === "worker-runtime" ? (
            <Card
              title="Specialist Runtime Resources"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    data-bio-help="settings.memorySave"
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Memory is a per-Specialist Runtime container ceiling."
                description="The default is 60 GiB. A saved value applies when a Specialist Runtime is next started or rebound. The Docker host must still expose enough physical/virtual memory; this setting does not reserve or create RAM."
                style={{ marginBottom: 16 }}
              />
              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  worker_memory_limit_gb:
                    DEFAULT_WORKER_RESOURCES.memory_limit_gb,
                }}
              >
                <div className="settings-grid">
                  <Form.Item
                    label="Specialist Runtime Memory Limit"
                    name="worker_memory_limit_gb"
                    tooltip="Hard memory ceiling passed to Docker for each Specialist Runtime container."
                    rules={[
                      { required: true, message: "Required." },
                      {
                        type: "number",
                        min: 1,
                        max: 1024,
                        message: "Enter a value from 1 to 1024 GiB.",
                      },
                    ]}
                  >
                    <InputNumber
                      data-bio-help="settings.memory"
                      min={1}
                      max={1024}
                      step={1}
                      addonAfter="GiB"
                      style={{ width: "100%" }}
                    />
                  </Form.Item>
                </div>
              </Form>
            </Card>
          ) : null}

          {!loading && activeMenu === "context-routing" ? (
            <Card
              title="Lead Specialist Context Routing"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Control whether the Lead Specialist reads full file content or lightweight file context."
                description="Rule order: forced fallback suffixes > full_read suffixes + size/token limits."
                style={{ marginBottom: 16 }}
              />

              {overlapSuffixes.length > 0 ? (
                <Alert
                  type="warning"
                  showIcon
                  message="Some suffixes exist in both lists."
                  description={`They will use lightweight fallback context first: ${overlapSuffixes.join(", ")}`}
                  style={{ marginBottom: 16 }}
                />
              ) : null}

              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  ...DEFAULT_ROUTING,
                  ...DEFAULT_TOKEN_BUDGETS,
                  ...DEFAULT_CONTEXT_STRATEGY,
                }}
              >
                <Form.Item
                  label="Enable Full Read Override"
                  name="enable_full_read"
                  valuePropName="checked"
                  tooltip="If disabled, the Lead Specialist uses lightweight file context instead of direct full reads."
                >
                  <Switch />
                </Form.Item>

                <Form.Item
                  label="Allow Full Read Suffixes"
                  name="full_read_suffixes"
                  tooltip="Small textual files matching these suffixes can be read directly."
                  rules={[
                    {
                      required: true,
                      message: "Please set at least one suffix.",
                    },
                  ]}
                >
                  <Select
                    mode="tags"
                    tokenSeparators={[",", " "]}
                    placeholder=".txt, .csv, .md"
                  />
                </Form.Item>

                <Form.Item
                  label="Force Fallback Suffixes"
                  name="force_meta_suffixes"
                  tooltip="Any file matching here avoids full raw reads and uses lightweight file context."
                  rules={[
                    {
                      required: true,
                      message: "Please set at least one suffix.",
                    },
                  ]}
                >
                  <Select
                    mode="tags"
                    tokenSeparators={[",", " "]}
                    placeholder=".h5ad, .rds, .pdf"
                  />
                </Form.Item>

                <div className="settings-grid">
                  <Form.Item
                    label="Max Full Read File Size (MB)"
                    name="max_full_read_mb"
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={0.1}
                      max={50}
                      step={0.1}
                      precision={1}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Max Full Read Tokens"
                    name="max_full_read_tokens"
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={500}
                      max={200000}
                      step={500}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>
                </div>

                <Form.Item
                  label="Decode Encodings"
                  name="decode_encodings"
                  tooltip="Text decode fallback order when reading full file content."
                  rules={[
                    {
                      required: true,
                      message: "Please set at least one encoding.",
                    },
                  ]}
                >
                  <Select
                    mode="tags"
                    tokenSeparators={[","]}
                    placeholder="utf-8, utf-16, gb18030, latin-1"
                  />
                </Form.Item>
              </Form>
            </Card>
          ) : null}

          {!loading && activeMenu === "context-budget" ? (
            <Card
              title="Research Workspace Context Budget"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Token budgets and context strategy for Lead Specialist and project Specialists."
                description="Recommended baseline: Lead Specialist 8k, Specialist 10k. Structured Observer projections reduce prompt noise for large files."
                style={{ marginBottom: 16 }}
              />
              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  ...DEFAULT_ROUTING,
                  ...DEFAULT_TOKEN_BUDGETS,
                  ...DEFAULT_CONTEXT_STRATEGY,
                }}
              >
                <Typography.Title level={5} style={{ marginTop: 0 }}>
                  Token Budgets
                </Typography.Title>
                <div className="settings-grid">
                  <Form.Item
                    label="Lead Specialist Budget (tokens)"
                    name="primary_worker"
                    tooltip="Used in Lead Specialist conversation compaction context."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1000}
                      max={200000}
                      step={500}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>


                  <Form.Item
                    label="Specialist Budget (tokens)"
                    name="worker"
                    tooltip="Used for worker file-notes context cards."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1000}
                      max={200000}
                      step={500}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>
                </div>

                <Typography.Title level={5}>
                  Structured Context Strategy
                </Typography.Title>
                <div className="settings-grid">
                  <Form.Item
                    label="Enable Structured Cards"
                    name="use_structured_cards"
                    valuePropName="checked"
                    tooltip="If off, fall back to raw file-notes snippets."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Enable Project Flow Plan Diff"
                    name="enable_plan_diff"
                    valuePropName="checked"
                    tooltip="Include state diff from recent plan snapshot in Project Flow context."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Max Cards Per Call"
                    name="max_cards_per_call"
                    tooltip="Upper bound of file cards injected into one prompt."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1}
                      max={64}
                      step={1}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Max Card Chars"
                    name="max_card_chars"
                    tooltip="Hard cap for each card text length."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={200}
                      max={6000}
                      step={50}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                </div>
              </Form>
            </Card>
          ) : null}

          {!loading && activeMenu === "memory" ? (
            <Card
              title="Memory"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Configure short-term context windows and long-term memory policy per agent."
                description="Short-term settings control what stays in the live prompt. Long-term settings control retrieval and write-back behavior."
                style={{ marginBottom: 16 }}
              />
              <Alert
                type="info"
                showIcon
                message="Current Research Workspace memory model"
                description={
                  <div>
                    <div>
                      - Lead Specialist: short-term context + compaction + long-term
                      retrieval/write.
                    </div>
                    <div>
                      - Project Flow: deterministic project state only; no separate
                      planner memory.
                    </div>
                    <div>
                      - Specialist execution: long-term recall/write during task
                      execution.
                    </div>
                    <div>
                      - Specialist Chat: short-term conversation memory only.
                    </div>
                    <div>- AIChat: short-term conversation memory only.</div>
                  </div>
                }
                style={{ marginBottom: 16 }}
              />
              <Alert
                type="warning"
                showIcon
                message="AIChat currently uses short-term context only."
                description="Long-term memory controls currently apply to the Lead Specialist and project Specialists. Task Studio keeps short-term conversation history; Observer remains the auditable project record."
                style={{ marginBottom: 16 }}
              />
              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  ...DEFAULT_ROUTING,
                  ...DEFAULT_TOKEN_BUDGETS,
                  ...DEFAULT_CONTEXT_STRATEGY,
                  ...DEFAULT_MEMORY_FORM,
                  ...DEFAULT_WORKER_SKILL_RUNTIME,
                  ...DEFAULT_WORKER_REPO_SKILL_DEFAULTS,
                }}
              >
                <Typography.Title level={5} style={{ marginTop: 0 }}>
                  Global Policy
                </Typography.Title>
                <div className="settings-grid" style={{ marginBottom: 24 }}>
                  <Form.Item
                    label="Enable Memory System"
                    name="memory_enable_memory_system"
                    valuePropName="checked"
                    tooltip="Master switch for Research Workspace memory features."
                  >
                    <Switch />
                  </Form.Item>
                </div>

                <Typography.Title level={5}>
                  Short-Term Context
                </Typography.Title>
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: 16,
                    marginBottom: 24,
                  }}
                >
                  <Card size="small" title="Lead Specialist">
                    <div className="settings-grid">
                      <Form.Item
                        label="Enable Short-Term Context"
                        name="memory_primary_worker_short_enabled"
                        valuePropName="checked"
                        tooltip="Keep recent Lead Specialist turns in the live prompt."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Enable Compaction"
                        name="memory_primary_worker_enable_compaction"
                        valuePropName="checked"
                        tooltip="Compress older Lead Specialist turns into summary memory."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Recent Context Tokens"
                        name="memory_primary_worker_recent_context_tokens"
                        tooltip="Budget reserved for recent turns before compaction."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={500}
                          max={200000}
                          step={250}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                      <Form.Item
                        label="Compaction Trigger Tokens"
                        name="memory_primary_worker_compact_trigger_tokens"
                        tooltip="Older-history threshold that triggers summarization."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={500}
                          max={200000}
                          step={250}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                      <Form.Item
                        label="Compaction Input Tokens"
                        name="memory_primary_worker_compact_input_max_tokens"
                        tooltip="Max input budget for the summarizer."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={1000}
                          max={200000}
                          step={250}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                    </div>
                  </Card>

                  <Card size="small" title="Specialist Chat">
                    <div className="settings-grid">
                      <Form.Item
                        label="Enable Short-Term Context"
                        name="memory_worker_chat_enabled"
                        valuePropName="checked"
                        tooltip="Keep recent worker-to-boss chat turns in the prompt."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Max History Turns"
                        name="memory_worker_chat_max_history_turns"
                        tooltip="Maximum worker-chat turns retained in the prompt."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={0}
                          max={128}
                          step={1}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                    </div>
                  </Card>

                  <Card size="small" title="AIChat">
                    <div className="settings-grid">
                      <Form.Item
                        label="Enable Short-Term Context"
                        name="memory_aichat_enabled"
                        valuePropName="checked"
                        tooltip="Keep recent AIChat turns in the prompt."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Max History Turns"
                        name="memory_aichat_max_history_turns"
                        tooltip="Maximum AIChat turns retained in the prompt."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={0}
                          max={128}
                          step={1}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                    </div>
                  </Card>
                </div>

                <Typography.Title level={5}>Long-Term Memory</Typography.Title>
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 16 }}
                >
                  <Card size="small" title="Lead Specialist">
                    <div className="settings-grid">
                      <Form.Item
                        label="Enable Search"
                        name="memory_primary_worker_search_enabled"
                        valuePropName="checked"
                        tooltip="Retrieve project memory before each Lead Specialist response."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Search Results"
                        name="memory_primary_worker_search_results"
                        tooltip="Maximum memory hits retrieved per turn."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={0}
                          max={20}
                          step={1}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                      <Form.Item
                        label="Enable Write-Back"
                        name="memory_primary_worker_write_enabled"
                        valuePropName="checked"
                        tooltip="Write Lead Specialist outcomes into long-term memory."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                    </div>
                  </Card>

                  <Card size="small" title="Specialist Execution">
                    <div className="settings-grid">
                      <Form.Item
                        label="Enable Search"
                        name="memory_worker_search_enabled"
                        valuePropName="checked"
                        tooltip="Retrieve prior execution memory before worker code generation."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Search Results"
                        name="memory_worker_search_results"
                        tooltip="Maximum worker memory snippets retrieved per task."
                        rules={[{ required: true, message: "Required." }]}
                      >
                        <InputNumber
                          min={0}
                          max={20}
                          step={1}
                          style={{ width: "100%" }}
                          disabled={!memorySystemEnabled}
                        />
                      </Form.Item>
                      <Form.Item
                        label="Enable Write-Back"
                        name="memory_worker_write_enabled"
                        valuePropName="checked"
                        tooltip="Allow worker task execution to persist memory after a run."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Write Successes"
                        name="memory_worker_write_successes"
                        valuePropName="checked"
                        tooltip="Persist successful execution patterns."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                      <Form.Item
                        label="Write Failures"
                        name="memory_worker_write_failures"
                        valuePropName="checked"
                        tooltip="Persist failure patterns for future avoidance."
                      >
                        <Switch disabled={!memorySystemEnabled} />
                      </Form.Item>
                    </div>
                  </Card>
                </div>
              </Form>
            </Card>
          ) : null}

          {!loading && activeMenu === "model-routing" ? (
            <ModelLibrarySettings presets={providerPresets} onChanged={data => {
              setModelProviders(data.providers);
              setModelRoutes(previous => ({...previous, worker:data.default_route}));
              setSavedModelRoutes(previous => ({...previous, worker:data.default_route}));
            }} />
          ) : null}

          {!loading && activeMenu === "network-proxy" ? (
            <Card
              title="Network Proxy"
              extra={
                <Space>
                  <Button
                    data-bio-help="settings.proxyTest"
                    onClick={testNetworkProxy}
                    loading={proxyTesting}
                  >
                    Test Proxy
                  </Button>
                  <Button
                    data-bio-help="settings.proxySave"
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Route external HTTP/HTTPS traffic through one proxy address."
                description="AI provider requests and Codex OAuth use this setting immediately. Specialist Runtimes can inherit the same proxy; local and Docker-internal services remain direct."
                style={{ marginBottom: 16 }}
              />

              {proxyTestResult ? (
                <Alert
                  type={proxyTestResult.ok ? "success" : "error"}
                  showIcon
                  message={
                    proxyTestResult.ok
                      ? "Proxy connection succeeded"
                      : "Proxy connection failed"
                  }
                  description={
                    proxyTestResult.ok
                      ? `${proxyTestResult.proxy_url_masked || "Configured proxy"} reached ${proxyTestResult.target_url || "the test endpoint"} with HTTP ${proxyTestResult.status_code ?? "OK"} in ${proxyTestResult.elapsed_ms ?? 0} ms.`
                      : proxyTestResult.error || "Unknown proxy error"
                  }
                  style={{ marginBottom: 16 }}
                />
              ) : null}

              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  proxy_enabled: DEFAULT_NETWORK_PROXY.enabled,
                  proxy_url: "",
                  proxy_apply_to_workers:
                    DEFAULT_NETWORK_PROXY.apply_to_workers,
                  proxy_bypass_hosts: DEFAULT_NETWORK_PROXY.bypass_hosts,
                }}
              >
                <div className="settings-grid">
                  <Form.Item
                    label="Enable Proxy"
                    name="proxy_enabled"
                    valuePropName="checked"
                    tooltip="When disabled, managed model traffic connects directly and inherited proxy variables are removed from managed subprocesses."
                  >
                    <Switch data-bio-help="settings.proxyEnable" />
                  </Form.Item>
                  <Form.Item
                    label="Apply to Specialist Runtimes"
                    name="proxy_apply_to_workers"
                    valuePropName="checked"
                    tooltip="Pass the proxy into new Specialist containers and Runtime execution commands."
                  >
                    <Switch data-bio-help="settings.proxySpecialists" disabled={!proxyEnabled} />
                  </Form.Item>
                </div>

                <Form.Item
                  label="HTTP/HTTPS Proxy URL"
                  name="proxy_url"
                  extra={
                    networkProxySettings.has_proxy_url
                      ? `Current: ${networkProxySettings.proxy_url_masked}. Leave blank to keep it.`
                      : "Example: http://192.168.1.70:7890. Credentials in the URL are stored in the local secret store and never returned to the browser."
                  }
                  rules={[
                    {
                      validator: async (_, value) => {
                        const text = String(value || "").trim();
                        if (
                          proxyEnabled &&
                          !text &&
                          !networkProxySettings.has_proxy_url
                        ) {
                          throw new Error("Enter a proxy URL before enabling the proxy.");
                        }
                        if (
                          text &&
                          !/^https?:\/\/[^\s/]+\/?$/i.test(text)
                        ) {
                          throw new Error(
                            "Use an http:// or https:// proxy URL without a path.",
                          );
                        }
                      },
                    },
                  ]}
                >
                  <Input.Password
                    data-bio-help="settings.proxyAddress"
                    autoComplete="new-password"
                    placeholder={
                      networkProxySettings.has_proxy_url
                        ? "Leave blank to keep current proxy"
                        : "http://host:port"
                    }
                    onChange={() => setProxyTestResult(null)}
                  />
                </Form.Item>

                <Form.Item
                  label="Direct-connect Hosts (NO_PROXY)"
                  name="proxy_bypass_hosts"
                  tooltip="These hosts bypass the proxy. Required local and Docker service names are added back automatically."
                >
                  <Select
                    data-bio-help="settings.bypass"
                    mode="tags"
                    tokenSeparators={[",", " "]}
                    placeholder="localhost, backend, redis"
                  />
                </Form.Item>
              </Form>

              <Alert
                type="warning"
                showIcon
                message="Existing long-lived Specialist kernels may need a Runtime restart."
                description="New Specialist containers and execution processes use the saved value immediately. A kernel that was already running can keep its old process environment until restarted."
              />
            </Card>
          ) : null}

          {!loading && activeMenu === "system-update" ? (
            <Card
              title="Project Update"
              extra={
                <Space>
                  <Button
                    data-bio-help="settings.checkUpdates"
                    icon={<ReloadOutlined />}
                    onClick={() => loadSystemUpdateInfo(true, true)}
                    loading={systemUpdateChecking}
                  >
                    Check GitHub
                  </Button>
                  <Button
                    data-bio-help="settings.installUpdate"
                    type="primary"
                    icon={<CloudDownloadOutlined />}
                    onClick={startSystemUpdate}
                    loading={systemUpdating || isSystemUpdateRunning}
                    disabled={!hasSystemUpdate || systemUpdateBlocked}
                  >
                    Update Project
                  </Button>
                </Space>
              }
            >
              <Alert
                type={
                  currentSystemUpdateStatus?.state === "error"
                    ? "error"
                    : isSystemUpdateRunning
                      ? "info"
                      : systemUpdateBlocked
                        ? "warning"
                        : hasSystemUpdate
                          ? "success"
                          : "info"
                }
                showIcon
                message={
                  isSystemUpdateRunning
                    ? "syrBioGPT is updating..."
                    : currentSystemUpdateStatus?.state === "error"
                      ? "Update failed"
                      : systemUpdateBlocked
                        ? "Update available, but auto-update is blocked by local code changes"
                        : hasSystemUpdate
                          ? "A new syrBioGPT update is available"
                          : systemUpdateInfo
                            ? "syrBioGPT is up to date"
                            : "Check GitHub for project updates"
                }
                description="Use this to pull the latest GitHub code and rebuild/restart the Docker services directly from Settings."
                style={{ marginBottom: 16 }}
              />

              <Space wrap style={{ marginBottom: 16 }}>
                {systemUpdateInfo?.branch ? (
                  <Tag color="blue">branch: {systemUpdateInfo.branch}</Tag>
                ) : null}
                {systemUpdateInfo?.current ? (
                  <Tag>current: {systemUpdateInfo.current}</Tag>
                ) : null}
                {systemUpdateInfo?.latest ? (
                  <Tag color="green">latest: {systemUpdateInfo.latest}</Tag>
                ) : null}
                {typeof systemUpdateInfo?.behind === "number" ? (
                  <Tag color={systemUpdateInfo.behind > 0 ? "orange" : "green"}>
                    {systemUpdateInfo.behind} commit(s) behind
                  </Tag>
                ) : null}
              </Space>

              {systemUpdateInfo?.fetch_error ? (
                <Alert
                  type="warning"
                  showIcon
                  message="Could not fetch GitHub status"
                  description={systemUpdateInfo.fetch_error}
                  style={{ marginBottom: 16 }}
                />
              ) : null}

              {systemUpdateBlocked ? (
                <Alert
                  type="warning"
                  showIcon
                  message="Local code changes block automatic update"
                  description={(systemUpdateInfo?.dirty_code_paths || [])
                    .slice(0, 8)
                    .join(", ")}
                  style={{ marginBottom: 16 }}
                />
              ) : null}

              {(systemUpdateInfo?.changelog || []).length > 0 ? (
                <>
                  <Typography.Title level={5}>Changelog</Typography.Title>
                  <div style={{ marginBottom: 16 }}>
                    {(systemUpdateInfo?.changelog || []).map((line) => (
                      <div key={line}>• {line}</div>
                    ))}
                  </div>
                </>
              ) : null}

              {currentSystemUpdateStatus?.message ||
              (currentSystemUpdateStatus?.log_tail || []).length > 0 ? (
                <>
                  <Typography.Title level={5}>Update Status</Typography.Title>
                  <pre
                    style={{
                      whiteSpace: "pre-wrap",
                      margin: 0,
                      maxHeight: 260,
                      overflow: "auto",
                    }}
                  >
                    {[
                      currentSystemUpdateStatus?.message,
                      ...(currentSystemUpdateStatus?.log_tail || []),
                    ]
                      .filter(Boolean)
                      .join("\n")}
                  </pre>
                </>
              ) : null}
            </Card>
          ) : null}

          {!loading && activeMenu === "about" ? (
            <Card title="Routing Notes">
              <Typography.Paragraph>
                This page configures Lead Specialist context routing for Research Workspace function
                calls (`get_meta_text`). When a file suffix matches Full Read
                and stays below size/token limits, the Lead Specialist reads raw text
                directly. Otherwise, it falls back to lightweight file context and optional notes.
              </Typography.Paragraph>
              <Typography.Paragraph>Suggested baseline:</Typography.Paragraph>
              <Space wrap>
                <Tag color="blue">.txt/.md/.json/.yaml</Tag>
                <Tag color="blue">.py/.r/.sh/.sql</Tag>
                <Tag color="green">.csv/.tsv</Tag>
                <Tag color="orange">.h5ad/.rds fallback context</Tag>
              </Space>
            </Card>
          ) : null}

          {!loading && activeMenu === "biolab-skills" ? (
            <Card
              title="Research Workspace Skills"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Control which file-based skills are exposed to Research Workspace Specialists."
                description="These switches override compatibility skill definitions while the generic Domain Pack registry is introduced."
                style={{ marginBottom: 16 }}
              />

              <Space wrap size={[8, 8]} style={{ marginBottom: 16 }}>
                <Tag color="blue">Total {biolabSkillEntries.length}</Tag>
                <Tag color="green">
                  Enabled{" "}
                  {
                    biolabSkillEntries.filter(([, skill]) => !!skill?.enabled)
                      .length
                  }
                </Tag>
                <Tag color="gold">
                  Visible{" "}
                  {
                    biolabSkillEntries.filter(
                      ([, skill]) => !!skill?.visible_to_pi,
                    ).length
                  }
                </Tag>
              </Space>

              <div className="settings-grid" style={{ marginBottom: 16 }}>
                <Input
                  allowClear
                  placeholder="Search Research Workspace skills"
                  value={biolabSkillQuery}
                  onChange={(evt) => setBiolabSkillQuery(evt.target.value)}
                />
                <Select
                  value={biolabSkillCategory}
                  onChange={setBiolabSkillCategory}
                  options={[
                    { label: "All Categories", value: "all" },
                    ...biolabSkillCategories.map((category) => ({
                      label: category,
                      value: category,
                    })),
                  ]}
                />
              </div>

              {biolabSkillEntries.length === 0 ? (
                <Typography.Paragraph>
                  No Research Workspace skills found.
                </Typography.Paragraph>
              ) : filteredBiolabSkillEntries.length === 0 ? (
                <Typography.Paragraph>
                  No Research Workspace skills match the current filter.
                </Typography.Paragraph>
              ) : (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 16 }}
                >
                  {filteredBiolabSkillEntries.map(([skillId, skill]) => (
                    <Card
                      key={skillId}
                      size="small"
                      title={
                        <Space size={8}>
                          <span>{skill?.display_name || skillId}</span>
                          {skill?.category ? <Tag>{skill.category}</Tag> : null}
                        </Space>
                      }
                    >
                      <Typography.Paragraph style={{ marginBottom: 12 }}>
                        {skill?.description || "No description."}
                      </Typography.Paragraph>
                      {renderSkillPreview(skill)}
                      <div className="settings-grid">
                        <div>
                          <Typography.Text strong>Enabled</Typography.Text>
                          <div style={{ marginTop: 8 }}>
                            <Switch
                              checked={!!skill?.enabled}
                              onChange={(checked) => {
                                setSkillSettings((prev) => ({
                                  ...prev,
                                  [skillId]: {
                                    ...(prev?.[skillId] || skill),
                                    enabled: checked,
                                  },
                                }));
                              }}
                            />
                          </div>
                        </div>
                        <div>
                          <Typography.Text strong>
                            Visible To PI
                          </Typography.Text>
                          <div style={{ marginTop: 8 }}>
                            <Switch
                              checked={!!skill?.visible_to_pi}
                              onChange={(checked) => {
                                setSkillSettings((prev) => ({
                                  ...prev,
                                  [skillId]: {
                                    ...(prev?.[skillId] || skill),
                                    visible_to_pi: checked,
                                  },
                                }));
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </Card>
          ) : null}

          {!loading && activeMenu === "worker-skills" ? (
            <Card
              title="Specialist Skills"
              extra={
                <Space>
                  {resetButton}
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    onClick={onSave}
                    loading={saving}
                  >
                    Save
                  </Button>
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="Control which skills are exposed inside Specialist Chat."
                description="These switches override compatibility skill definitions. Runtime limits below control how much skill content enters Specialist Chat and task execution prompts."
                style={{ marginBottom: 16 }}
              />

              <Space wrap size={[8, 8]} style={{ marginBottom: 16 }}>
                <Tag color="blue">Total {workerSkillEntries.length}</Tag>
                <Tag color="green">
                  Enabled{" "}
                  {
                    workerSkillEntries.filter(([, skill]) => !!skill?.enabled)
                      .length
                  }
                </Tag>
                <Tag color="gold">
                  Visible{" "}
                  {
                    workerSkillEntries.filter(
                      ([, skill]) => !!skill?.visible_to_worker,
                    ).length
                  }
                </Tag>
              </Space>

              <div className="settings-grid" style={{ marginBottom: 16 }}>
                <Input
                  allowClear
                  placeholder="Search worker skills"
                  value={workerSkillQuery}
                  onChange={(evt) => setWorkerSkillQuery(evt.target.value)}
                />
                <Select
                  value={workerSkillCategory}
                  onChange={setWorkerSkillCategory}
                  options={[
                    { label: "All Categories", value: "all" },
                    ...workerSkillCategories.map((category) => ({
                      label: category,
                      value: category,
                    })),
                  ]}
                />
              </div>

              <Form
                layout="vertical"
                form={form}
                initialValues={{
                  ...DEFAULT_ROUTING,
                  ...DEFAULT_TOKEN_BUDGETS,
                  ...DEFAULT_CONTEXT_STRATEGY,
                  ...DEFAULT_WORKER_SKILL_RUNTIME,
                  ...DEFAULT_WORKER_EXECUTION_SESSION_FORM,
                }}
              >
                <Typography.Title level={5} style={{ marginTop: 0 }}>
                  Specialist Skill Runtime
                </Typography.Title>
                <div className="settings-grid">
                  <Form.Item
                    label="Chat Skill Sections"
                    name="chat_max_sections"
                    tooltip="Maximum Specialist skill playbook sections injected into Specialist Chat."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1}
                      max={32}
                      step={1}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Chat Skill Chars"
                    name="chat_max_chars"
                    tooltip="Hard character budget for the Specialist Chat skill playbook."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={500}
                      max={20000}
                      step={250}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Execution Skill Sections"
                    name="execution_max_sections"
                    tooltip="Max reference skills injected into formal worker execution prompts."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1}
                      max={32}
                      step={1}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Execution Skill Chars"
                    name="execution_max_chars"
                    tooltip="Hard char budget for reference skills in formal execution."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={500}
                      max={20000}
                      step={250}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Allow Repo Install"
                    name="allow_repo_install"
                    valuePropName="checked"
                    tooltip="Allow Specialist Chat to install GitHub repos into the isolated Specialist environment."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Allow Repo Ingest"
                    name="allow_repo_ingest"
                    valuePropName="checked"
                    tooltip="Allow Specialist Chat to convert a GitHub repo into a Specialist-local skill."
                  >
                    <Switch />
                  </Form.Item>
                </div>

                <Typography.Title level={5}>
                  Session & Runtime Compatibility
                </Typography.Title>
                <Alert
                  type="info"
                  showIcon
                  style={{ marginBottom: 16 }}
                  message="Durable Sessions preserve continuity while Runtime owns replaceable execution resources."
                  description="These compatibility settings affect task execution only. Specialist Chat remains conversational and does not become a kernel Session."
                />
                <div className="settings-grid">
                  <Form.Item
                    label="Enable Session/Runtime Bridge"
                    name="execution_session_enabled"
                    valuePropName="checked"
                    tooltip="Turn on Session-aware Specialist execution. Classic full-script execution remains available as a compatibility fallback."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Default Execution Mode"
                    name="execution_session_default_mode"
                    tooltip="Classic runs the full generated script. Session mode prepares durable logical Sessions and step-aware Runtime execution."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <Select
                      options={[
                        { label: "Classic", value: "classic" },
                        { label: "Session", value: "session" },
                      ]}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Allow Resume"
                    name="execution_session_allow_resume"
                    valuePropName="checked"
                    tooltip="Reuse the latest execution session for the same worker/project when possible."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Python Session Enabled"
                    name="execution_session_python_enabled"
                    valuePropName="checked"
                    tooltip="Enable execution-session scaffolding for Python workers."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Auto Checkpoint"
                    name="execution_session_auto_checkpoint_enabled"
                    valuePropName="checked"
                    tooltip="Record output checkpoints for matching extensions after successful execution steps."
                  >
                    <Switch />
                  </Form.Item>

                  <Form.Item
                    label="Checkpoint Extensions"
                    name="execution_session_checkpoint_extensions"
                    tooltip="Only outputs matching these suffixes will be recorded as session checkpoints."
                    rules={[
                      {
                        required: true,
                        message: "Please set at least one suffix.",
                      },
                    ]}
                  >
                    <Select
                      mode="tags"
                      tokenSeparators={[",", " "]}
                      placeholder=".h5ad, .rds, .csv"
                    />
                  </Form.Item>

                  <Form.Item
                    label="Max Checkpoints Per Session"
                    name="execution_session_max_checkpoints_per_session"
                    tooltip="Older checkpoints beyond this limit can be dropped from the session index."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1}
                      max={100}
                      step={1}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>
                </div>

                <Typography.Title level={5}>
                  Specialist Repository Skill Defaults
                </Typography.Title>
                <div className="settings-grid">
                  <Form.Item
                    label="Default Repo Language"
                    name="default_repo_language"
                    tooltip="Used when repo language cannot be inferred from snapshot/metadata."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <Select
                      options={[
                        { label: "Auto", value: "auto" },
                        { label: "Python", value: "python" },
                        { label: "R", value: "r" },
                      ]}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Skill Description Chars"
                    name="description_max_chars"
                    tooltip="Max chars kept for repo-derived skill description."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={80}
                      max={1000}
                      step={10}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Skill Prompt Chars"
                    name="prompt_markdown_max_chars"
                    tooltip="Max chars kept for repo-derived skill prompt markdown."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={1000}
                      max={20000}
                      step={250}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Skill Examples Chars"
                    name="examples_markdown_max_chars"
                    tooltip="Max chars kept for repo-derived skill examples."
                    rules={[{ required: true, message: "Required." }]}
                  >
                    <InputNumber
                      min={500}
                      max={12000}
                      step={250}
                      style={{ width: "100%" }}
                    />
                  </Form.Item>

                  <Form.Item
                    label="Include Local Skills In Execution"
                    name="include_local_skills_in_execution"
                    valuePropName="checked"
                    tooltip="If off, worker local/repo skills stay available in chat only and are not injected into formal execution prompts."
                  >
                    <Switch />
                  </Form.Item>
                </div>
              </Form>

              {workerSkillEntries.length === 0 ? (
                <Typography.Paragraph>
                  No worker skills found.
                </Typography.Paragraph>
              ) : filteredWorkerSkillEntries.length === 0 ? (
                <Typography.Paragraph>
                  No worker skills match the current filter.
                </Typography.Paragraph>
              ) : (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 16 }}
                >
                  {filteredWorkerSkillEntries.map(([skillId, skill]) => (
                    <Card
                      key={skillId}
                      size="small"
                      title={
                        <Space size={8}>
                          <span>{skill?.display_name || skillId}</span>
                          {skill?.category ? <Tag>{skill.category}</Tag> : null}
                        </Space>
                      }
                    >
                      <Typography.Paragraph style={{ marginBottom: 12 }}>
                        {skill?.description || "No description."}
                      </Typography.Paragraph>
                      {renderSkillPreview(skill)}
                      <div className="settings-grid">
                        <div>
                          <Typography.Text strong>Enabled</Typography.Text>
                          <div style={{ marginTop: 8 }}>
                            <Switch
                              checked={!!skill?.enabled}
                              onChange={(checked) => {
                                setWorkerSkillSettings((prev) => ({
                                  ...prev,
                                  [skillId]: {
                                    ...(prev?.[skillId] || skill),
                                    enabled: checked,
                                  },
                                }));
                              }}
                            />
                          </div>
                        </div>
                        <div>
                          <Typography.Text strong>
                            Visible To Specialist
                          </Typography.Text>
                          <div style={{ marginTop: 8 }}>
                            <Switch
                              checked={!!skill?.visible_to_worker}
                              onChange={(checked) => {
                                setWorkerSkillSettings((prev) => ({
                                  ...prev,
                                  [skillId]: {
                                    ...(prev?.[skillId] || skill),
                                    visible_to_worker: checked,
                                  },
                                }));
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </Card>
          ) : null}
        </section>
      </div>
    </div>
  );
};

export default SettingsPage;
