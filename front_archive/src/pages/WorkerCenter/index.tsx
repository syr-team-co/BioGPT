import PageTour from '../../components/QuickTours/PageTour';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Card, Drawer, Empty, Form, Input, Popconfirm, Select, Space, Spin, Switch, Tabs, Tag, Tooltip, Typography, Upload, message } from 'antd';
import {
  CloudServerOutlined,
  DeleteOutlined,
  EditOutlined,
  ExperimentOutlined,
  FileTextOutlined,
  FileOutlined,
  HddOutlined,
  ReloadOutlined,
  PaperClipOutlined,
  CloseOutlined,
  StopOutlined,
  RobotOutlined,
  SaveOutlined,
} from '@ant-design/icons';
import { io, type Socket } from 'socket.io-client';
import SpecialistWorkspaceEditor from './SpecialistWorkspaceEditor';
import { workerEditChanges } from './workerEditSave';
import SpecialistSkillsList, { type SpecialistSkill } from './SpecialistSkillsList';
import './index.scss';

const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
const SOCKET_IO_BASE_URL = API_BASE_URL || (typeof window !== 'undefined' ? window.location.origin : '');

interface DockerImageOptionItem {
  tag: string;
  image_id?: string;
  created?: string;
  size?: number;
  priority?: number;
}

interface SavedWorkerItem {
  id: number;
  worker_name: string;
  worker_type: string;
  persona_prompt?: string;
  is_saved: boolean;
  created_at?: string | null;
  updated_at?: string | null;
  snapshot_saved_at?: string | null;
  docker_image_id?: string | null;
  has_snapshot: boolean;
  snapshot_status?: 'available' | 'missing' | 'none' | string;
  snapshot_image_recorded?: boolean;
  packages_count: number;
  experience_pack_entries_count?: number;
  skill_cards_count?: number;
  local_skills_count?: number;
}

interface WorkerExperiencePackItem {
  filename?: string;
  content: string;
}

type JsonObject = Record<string, unknown>;

interface WorkerSkillCardItem {
  id: number;
  skill_type: string;
  title: string;
  summary?: string;
  source_kind?: string | null;
  source_ref?: string | null;
  workflow_run_id?: number | null;
  project_path?: string | null;
  inputs?: string[];
  steps?: string[];
  code_template?: string | null;
  recommended_packages?: string[];
  outputs?: string[];
  pitfalls?: string[];
  triggers?: JsonObject;
  environment?: JsonObject;
  input_contract?: JsonObject;
  output_contract?: JsonObject;
  judgment_markdown?: string;
  maturity?: string;
  status?: string;
  created_at?: string | null;
  updated_at?: string | null;
  snapshot_saved_at?: string | null;
}

type WorkerLocalSkillItem = SpecialistSkill;

type RuntimeToolInfo = {
  available?: boolean;
  path?: string | null;
  version?: string | null;
  source?: string | null;
  checked_at?: string | null;
};

type RuntimeStateSnapshot = {
  checked_at?: string | null;
  container_name?: string | null;
  container_id?: string | null;
  image_id?: string | null;
  tools?: Record<string, RuntimeToolInfo>;
};

type TrainMsg = {
  role: 'user' | 'assistant';
  content: string;
  output?: string;
  success?: boolean;
  isStreaming?: boolean;
  jobId?: string;
  runtimeSnapshot?: RuntimeStateSnapshot;
  runtimeCommand?: string;
  diagnosticTrace?: string;
  planTraceText?: string;
  planTrace?: Record<string, unknown>;
  timings?: Record<string, number>;
  attachments?: ChatAttachment[];
};

type SpecialistProfileChange = {
  path: string;
  change: 'added' | 'modified' | 'deleted' | string;
  skillId?: string;
};

type SpecialistProfileUpdateNotice = {
  paths: string[];
  changes: SpecialistProfileChange[];
  updatedAt?: string;
};

type ChatAttachment = {
  attachmentId: string;
  scope: string;
  name: string;
  path: string;
  mountedPath: string;
  kind: string;
  mimeType: string;
  sizeBytes: number;
};

const parseChatAttachments = (raw: unknown): ChatAttachment[] => (
  (Array.isArray(raw) ? raw : [])
    .filter((row) => row && typeof row === 'object' && String((row as JsonObject).path || ''))
    .slice(0, 8)
    .map((row) => {
      const item = row as JsonObject;
      const path = String(item.path || '');
      return {
        attachmentId: String(item.attachment_id || item.attachmentId || item.sha256 || path),
        scope: String(item.scope || 'specialist'),
        name: String(item.name || item.original_name || path.split('/').pop() || 'attachment'),
        path,
        mountedPath: String(item.mounted_path || item.mountedPath || path),
        kind: String(item.kind || 'document'),
        mimeType: String(item.mime_type || item.mimeType || 'application/octet-stream'),
        sizeBytes: Number(item.size_bytes || item.sizeBytes || 0),
      };
    })
);

const formatAttachmentSize = (sizeBytes: number): string => {
  const value = Number(sizeBytes || 0);
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
};
const TRAIN_STREAM_PLACEHOLDER = 'Working on it…';
const TRAIN_JOB_PREFIX = '__JOB__';

type TrainLogType = 'stdout' | 'done' | 'error';

type TrainLogPayload = {
  task_id: '__train_chat__';
  worker_id: number;
  type: TrainLogType;
  content?: string;
  job_id?: string;
  data?: Record<string, unknown>;
};

const TRAIN_LOG_TYPES = new Set<TrainLogType>(['stdout', 'done', 'error']);

const isTrainJobMarker = (value?: string): value is string => (
  typeof value === 'string' && value.startsWith(TRAIN_JOB_PREFIX)
);

const trainMessageHistoryContent = (message: TrainMsg): string => [
  message.content,
  message.jobId ? `\n\n[Background job]\n${message.jobId}` : '',
  message.output ? `\n\n[Terminal output]\n${message.output}` : '',
].filter(Boolean).join('');

const trainStatusFallback = (logType: TrainLogType): string => (
  logType === 'done' ? "Task completed." : "Task failed."
);

const trainStatusBlock = (statusText: string): string => (
  statusText ? `\nStatus\n${statusText}\n` : ''
);

const trainCompletionReply = (logType: TrainLogType, statusText: string): string => {
  const clean = statusText.trim();
  if (logType === 'done') {
    const installedMatch = clean.match(/^✓\s*Installed:\s*(.+)$/i);
    if (installedMatch) {
      return `Installed:${installedMatch[1]}

Click Save Snapshot to retain the new packages in the Specialist image for future starts.`;
    }
    return clean || "Task completed.";
  }
  if (clean.includes('Conda channel/network timeout')) {
    return `${clean}

Network recovery and retries were attempted. The Specialist could not connect to the conda channel metadata source.`;
  }
  return clean ? `Task failed:${clean}` : "Task failed.";
};

const isPositiveInteger = (value: unknown): value is number => {
  return typeof value === 'number' && Number.isFinite(value) && Number.isInteger(value) && value > 0;
};

const isTrainLogPayload = (payload: unknown): payload is TrainLogPayload => {
  if (!payload || typeof payload !== 'object') return false;
  const record = payload as Record<string, unknown>;
  return (
    record.task_id === '__train_chat__' &&
    isPositiveInteger(record.worker_id) &&
    TRAIN_LOG_TYPES.has(record.type as TrainLogType) &&
    (record.content === undefined || typeof record.content === 'string') &&
    (record.job_id === undefined || typeof record.job_id === 'string') &&
    (record.data === undefined || (typeof record.data === 'object' && record.data !== null))
  );
};

const formatDateTime = (value?: string | null): string => {
  if (!value) {
    return '-';
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return parsed.toLocaleString();
};

const toTimestamp = (value?: string | null): number => {
  if (!value) return 0;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? 0 : parsed.getTime();
};


const getErrorMessage = (err: unknown): string => {
  if (err instanceof Error) return err.message;
  if (typeof err === 'string') return err;
  return 'unknown error';
};

const isFormValidationError = (err: unknown): err is { errorFields: unknown } => {
  return typeof err === 'object' && err !== null && 'errorFields' in err;
};

const toRecord = (value: unknown): Record<string, unknown> => {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
};

const normalizeProfileUpdateNotice = (value: Record<string, unknown>): SpecialistProfileUpdateNotice | null => {
  if (value.profile_changed !== true) return null;
  const paths = (Array.isArray(value.profile_saved_paths) ? value.profile_saved_paths : [])
    .map((path) => String(path || '').trim())
    .filter(Boolean);
  const changes = (Array.isArray(value.profile_changes) ? value.profile_changes : [])
    .map((raw): SpecialistProfileChange | null => {
      const item = toRecord(raw);
      const path = String(item.path || '').trim();
      if (!path) return null;
      return {
        path,
        change: String(item.change || 'modified').trim() || 'modified',
        skillId: String(item.skill_id || '').trim() || undefined,
      };
    })
    .filter((item): item is SpecialistProfileChange => item !== null);
  if (!paths.length && !changes.length) return null;
  return {
    paths: paths.length ? paths : changes.map((item) => item.path),
    changes,
    updatedAt: typeof value.profile_updated_at === 'string' ? value.profile_updated_at : undefined,
  };
};

const describeProfileUpdate = (notice: SpecialistProfileUpdateNotice): string[] => {
  const rows: SpecialistProfileChange[] = notice.changes.length
    ? notice.changes
    : notice.paths.map((path) => ({ path, change: 'modified', skillId: undefined }));
  const skillChanges = new Map<string, string>();
  const descriptions: string[] = [];
  rows.forEach((change) => {
    const skillId = change.skillId || (change.path.startsWith('skills/') ? change.path.split('/')[1] : '');
    if (skillId) {
      const previous = skillChanges.get(skillId);
      const next = change.change === 'added'
        ? `New Skill: ${skillId}`
        : change.change === 'deleted'
          ? `Skill deleted: ${skillId}`
          : `Skill updated: ${skillId}`;
      if (!previous || change.change === 'added' || change.change === 'deleted') {
        skillChanges.set(skillId, next);
      }
      return;
    }
    descriptions.push(`${change.path} ${change.change}`);
  });
  return [...skillChanges.values(), ...descriptions].slice(0, 8);
};

const toOptionalString = (value: unknown): string | null => {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
};

const normalizeRuntimeSnapshot = (value: unknown): RuntimeStateSnapshot | undefined => {
  const record = toRecord(value);
  if (!Object.keys(record).length) return undefined;
  const rawTools = toRecord(record.tools);
  const tools = Object.fromEntries(Object.entries(rawTools).map(([name, rawInfo]) => {
    const info = toRecord(rawInfo);
    const normalized: RuntimeToolInfo = {
      available: info.available === true,
      path: typeof info.path === 'string' ? info.path : null,
      version: typeof info.version === 'string' ? info.version : null,
      source: typeof info.source === 'string' ? info.source : null,
      checked_at: typeof info.checked_at === 'string' ? info.checked_at : null,
    };
    return [name, normalized];
  }));
  return {
    checked_at: typeof record.checked_at === 'string' ? record.checked_at : null,
    container_name: typeof record.container_name === 'string' ? record.container_name : null,
    container_id: typeof record.container_id === 'string' ? record.container_id : null,
    image_id: typeof record.image_id === 'string' ? record.image_id : null,
    tools,
  };
};

const runtimeToolRows = (snapshot?: RuntimeStateSnapshot): Array<[string, RuntimeToolInfo]> => {
  const tools = snapshot?.tools || {};
  return Object.entries(tools)
    .filter(([, info]) => info?.available && typeof info.path === 'string' && info.path.trim())
    .sort(([a], [b]) => {
      const order = ['conda', 'mamba', 'micromamba', 'R', 'Rscript', 'python3', 'python', 'pip', 'wget', 'curl', 'git'];
      const ai = order.indexOf(a);
      const bi = order.indexOf(b);
      return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi) || a.localeCompare(b);
    });
};

const runtimePathPrefix = (snapshot?: RuntimeStateSnapshot): string => {
  const dirs: string[] = [];
  runtimeToolRows(snapshot).forEach(([, info]) => {
    const path = String(info.path || '');
    const idx = path.lastIndexOf('/');
    if (idx > 0) {
      const dir = path.slice(0, idx);
      if (!dirs.includes(dir)) dirs.push(dir);
    }
  });
  return dirs.length ? `export PATH=${dirs.join(':')}:$PATH;` : '';
};

const toNonNegativeCount = (value: unknown): number => {
  try {
    const count = Number(value ?? 0);
    return Number.isFinite(count) && count > 0 ? Math.trunc(count) : 0;
  } catch {
    return 0;
  }
};

const getWorkerSkillTotal = (worker: Pick<SavedWorkerItem, 'local_skills_count' | 'skill_cards_count'> | null | undefined): number => {
  return toNonNegativeCount(worker?.local_skills_count) + toNonNegativeCount(worker?.skill_cards_count);
};

const bumpWorkerCount = (
  worker: SavedWorkerItem,
  key: 'experience_pack_entries_count' | 'local_skills_count' | 'skill_cards_count',
  delta: number,
): SavedWorkerItem => {
  return {
    ...worker,
    [key]: Math.max(0, toNonNegativeCount(worker[key]) + delta),
  };
};

const toPositiveIntegerId = (value: unknown): number | null => {
  try {
    const id = Number(value);
    return isPositiveInteger(id) ? id : (Number.isFinite(id) && id > 0 ? Math.trunc(id) : null);
  } catch {
    return null;
  }
};

const toBooleanFlag = (value: unknown, fallback = false): boolean => {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return Number.isFinite(value) ? value !== 0 : fallback;
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    if (!normalized || normalized === '0' || normalized === 'false' || normalized === 'no' || normalized === 'off') {
      return false;
    }
    if (normalized === '1' || normalized === 'true' || normalized === 'yes' || normalized === 'on') {
      return true;
    }
    return fallback;
  }
  return fallback;
};

const normalizeSavedWorkerItem = (value: unknown): SavedWorkerItem | null => {
  const record = toRecord(value);
  const id = toPositiveIntegerId(record.id);
  if (id === null) return null;
  return {
    ...record,
    id,
    worker_name: String(record.worker_name || `Worker ${id}`),
    worker_type: String(record.worker_type || ''),
    persona_prompt: typeof record.persona_prompt === 'string' ? record.persona_prompt : undefined,
    is_saved: record.is_saved === undefined ? true : toBooleanFlag(record.is_saved, true),
    created_at: toOptionalString(record.created_at),
    docker_image_id: toOptionalString(record.docker_image_id),
    has_snapshot: toBooleanFlag(record.has_snapshot),
    snapshot_status: toOptionalString(record.snapshot_status) || undefined,
    snapshot_image_recorded: toBooleanFlag(record.snapshot_image_recorded),
    packages_count: toNonNegativeCount(record.packages_count),
    experience_pack_entries_count: toNonNegativeCount(record.experience_pack_entries_count),
    skill_cards_count: toNonNegativeCount(record.skill_cards_count),
    local_skills_count: toNonNegativeCount(record.local_skills_count),
  };
};

const normalizeSavedWorkerItems = (value: unknown): SavedWorkerItem[] => {
  if (!Array.isArray(value)) return [];
  return value.map(normalizeSavedWorkerItem).filter((item): item is SavedWorkerItem => item !== null);
};

const mergeSavedWorkerItem = (current: SavedWorkerItem, patch: unknown): SavedWorkerItem => {
  return normalizeSavedWorkerItem({ ...current, ...toRecord(patch) }) ?? current;
};

const normalizeWorkerLocalSkillItem = (value: unknown): WorkerLocalSkillItem | null => {
  const record = toRecord(value);
  const id = toOptionalString(record.id);
  if (!id) return null;
  return {
    id,
    display_name: typeof record.display_name === 'string' && record.display_name.trim() ? record.display_name : id,
    description: typeof record.description === 'string' ? record.description : undefined,
    category: typeof record.category === 'string' ? record.category : undefined,
    enabled: record.enabled === undefined ? undefined : toBooleanFlag(record.enabled),
    visible_to_worker: record.visible_to_worker === undefined ? undefined : toBooleanFlag(record.visible_to_worker),
    prompt_markdown: typeof record.prompt_markdown === 'string' ? record.prompt_markdown : undefined,
    examples_markdown: typeof record.examples_markdown === 'string' ? record.examples_markdown : undefined,
    triggers: normalizeJsonObject(record.triggers),
    environment: normalizeJsonObject(record.environment),
    input_contract: normalizeJsonObject(record.input_contract),
    output_contract: normalizeJsonObject(record.output_contract),
    maturity: typeof record.maturity === 'string' && record.maturity.trim() ? record.maturity.trim() : 'validated',
    binding: normalizeJsonObject(record.binding),
    skill_markdown: typeof record.skill_markdown === 'string' ? record.skill_markdown : undefined,
    manifest: normalizeJsonObject(record.manifest),
    state: normalizeJsonObject(record.state),
    lock: normalizeJsonObject(record.lock),
    source_kind: toOptionalString(record.source_kind),
    is_builtin: record.is_builtin === undefined ? undefined : toBooleanFlag(record.is_builtin),
    source_slug: toOptionalString(record.source_slug),
    version: toOptionalString(record.version),
    repo_url: toOptionalString(record.repo_url),
    ref: toOptionalString(record.ref),
    package_name: toOptionalString(record.package_name),
    language_hint: toOptionalString(record.language_hint),
    skill_dir: toOptionalString(record.skill_dir),
  };
};

const normalizeWorkerLocalSkillItems = (value: unknown): WorkerLocalSkillItem[] => {
  if (!Array.isArray(value)) return [];
  return value.map(normalizeWorkerLocalSkillItem).filter((item): item is WorkerLocalSkillItem => item !== null);
};


const normalizeStringList = (value: unknown): string[] => {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item || '').trim()).filter(Boolean);
};

const normalizeJsonObject = (value: unknown): JsonObject => {
  return value && typeof value === 'object' && !Array.isArray(value) ? { ...(value as JsonObject) } : {};
};

const jsonObjectToText = (value: unknown): string => {
  const record = normalizeJsonObject(value);
  if (Object.keys(record).length === 0) return '';
  try {
    return JSON.stringify(record, null, 2);
  } catch {
    return String(value || '');
  }
};

const parseJsonObjectField = (value: unknown, label: string): JsonObject => {
  const raw = typeof value === 'string' ? value.trim() : '';
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as JsonObject;
    }
  } catch {
    // handled below with a field-specific message
  }
  throw new Error(`${label} must be a JSON object.`);
};

const getSnapshotTag = (worker: SavedWorkerItem): { color: string; text: string } => {
  if (worker.has_snapshot) return { color: 'green', text: 'Snapshot: Yes' };
  if (worker.snapshot_status === 'missing' || worker.snapshot_image_recorded) {
    return { color: 'orange', text: 'Snapshot: Missing' };
  }
  return { color: 'default', text: 'Snapshot: No' };
};

const normalizeWorkerSkillCardItem = (value: unknown): WorkerSkillCardItem | null => {
  const record = toRecord(value);
  const id = toPositiveIntegerId(record.id);
  if (id === null) return null;
  const title = typeof record.title === 'string' && record.title.trim() ? record.title.trim() : `Skill Card ${id}`;
  return {
    id,
    skill_type: typeof record.skill_type === 'string' && record.skill_type.trim() ? record.skill_type.trim() : 'analysis',
    title,
    summary: typeof record.summary === 'string' ? record.summary : undefined,
    source_kind: toOptionalString(record.source_kind),
    source_ref: toOptionalString(record.source_ref),
    workflow_run_id: toPositiveIntegerId(record.workflow_run_id),
    project_path: toOptionalString(record.project_path),
    inputs: normalizeStringList(record.inputs),
    steps: normalizeStringList(record.steps),
    code_template: toOptionalString(record.code_template),
    recommended_packages: normalizeStringList(record.recommended_packages),
    outputs: normalizeStringList(record.outputs),
    pitfalls: normalizeStringList(record.pitfalls),
    triggers: normalizeJsonObject(record.triggers),
    environment: normalizeJsonObject(record.environment),
    input_contract: normalizeJsonObject(record.input_contract),
    output_contract: normalizeJsonObject(record.output_contract),
    judgment_markdown: typeof record.judgment_markdown === 'string' ? record.judgment_markdown : undefined,
    maturity: typeof record.maturity === 'string' && record.maturity.trim() ? record.maturity.trim() : 'draft',
    status: typeof record.status === 'string' && record.status.trim() ? record.status.trim() : 'draft',
    created_at: toOptionalString(record.created_at),
    updated_at: toOptionalString(record.updated_at),
    snapshot_saved_at: toOptionalString(record.snapshot_saved_at),
  };
};

const normalizeWorkerSkillCardItems = (value: unknown): WorkerSkillCardItem[] => {
  if (!Array.isArray(value)) return [];
  return value.map(normalizeWorkerSkillCardItem).filter((item): item is WorkerSkillCardItem => item !== null);
};

const readJsonPayload = async (res: Response): Promise<Record<string, unknown>> => {
  try {
    return toRecord(await res.json());
  } catch {
    return {};
  }
};

const getPayloadMessage = (payload: Record<string, unknown>, fallback: string): string => {
  const msg = payload.msg;
  return typeof msg === 'string' && msg.trim() ? msg : fallback;
};

const fetchJsonPayload = async (input: RequestInfo | URL, init?: RequestInit): Promise<Record<string, unknown>> => {
  const res = await fetch(input, init);
  const payload = await readJsonPayload(res);
  if (!res.ok || payload.code !== 200) {
    const fallback = payload.code !== undefined && payload.code !== 200
      ? `Error ${String(payload.code)}`
      : `HTTP ${res.status}`;
    throw new Error(getPayloadMessage(payload, fallback));
  }
  return payload;
};

const sortSavedWorkers = (items: SavedWorkerItem[]): SavedWorkerItem[] => {
  return [...items].sort((a, b) => {
    if (Number(b.has_snapshot) !== Number(a.has_snapshot)) {
      return Number(b.has_snapshot) - Number(a.has_snapshot);
    }
    if ((b.experience_pack_entries_count || 0) !== (a.experience_pack_entries_count || 0)) {
      return (b.experience_pack_entries_count || 0) - (a.experience_pack_entries_count || 0);
    }
    if ((b.skill_cards_count || 0) !== (a.skill_cards_count || 0)) {
      return (b.skill_cards_count || 0) - (a.skill_cards_count || 0);
    }
    if ((b.local_skills_count || 0) !== (a.local_skills_count || 0)) {
      return (b.local_skills_count || 0) - (a.local_skills_count || 0);
    }
    const createdDiff = toTimestamp(b.created_at) - toTimestamp(a.created_at);
    if (createdDiff !== 0) return createdDiff;
    return String(a.worker_name || '').localeCompare(String(b.worker_name || ''), undefined, { sensitivity: 'base' });
  });
};

const updateLastTrainAssistantMessage = (
  map: Record<number, TrainMsg[]>,
  workerId: number,
  updater: (message: TrainMsg) => TrainMsg,
): Record<number, TrainMsg[]> => {
  const msgs = map[workerId] ?? [];
  const lastIdx = msgs.length - 1;
  if (lastIdx < 0 || msgs[lastIdx].role !== 'assistant') return map;
  return {
    ...map,
    [workerId]: msgs.map((msg, idx) => (idx === lastIdx ? updater(msg) : msg)),
  };
};

const appendOrUpdateTrainAssistantMessage = (
  map: Record<number, TrainMsg[]>,
  workerId: number,
  createMessage: () => TrainMsg,
  updater: (message: TrainMsg) => TrainMsg,
): Record<number, TrainMsg[]> => {
  const msgs = map[workerId] ?? [];
  const lastIdx = msgs.length - 1;
  const lastMsg = lastIdx >= 0 ? msgs[lastIdx] : null;
  if (
    lastMsg?.role === 'assistant' &&
    (
      lastMsg.isStreaming ||
      lastMsg.content === TRAIN_STREAM_PLACEHOLDER ||
      String(lastMsg.output || '').startsWith('Analysis Process')
    )
  ) {
    return updateLastTrainAssistantMessage(map, workerId, updater);
  }
  return {
    ...map,
    [workerId]: [...msgs, createMessage()],
  };
};

const trainRuntimePhase = (output?: string, streaming?: boolean): { label: string; emptyText: string } => {
  const text = String(output || '');
  if (!streaming) {
    return { label: '', emptyText: 'No resolved tools in the latest runtime snapshot.' };
  }
  if (/Calling worker LLM to understand the request/i.test(text)) {
    return { label: 'Intent · parsing', emptyText: 'Waiting for the Specialist package assistant to understand the request…' };
  }
  if (/Preparing worker container|package command/i.test(text)) {
    return { label: 'Runtime · preparing', emptyText: 'Preparing the Specialist container and package command…' };
  }
  if (/Command finished|summarizing result/i.test(text)) {
    return { label: 'Runtime · summarizing', emptyText: 'Command finished; summarizing result…' };
  }
  return { label: 'Request · queued', emptyText: 'Waiting for Specialist Runtime updates…' };
};

const planTraceSteps = (trace?: Record<string, unknown>): Record<string, unknown>[] => {
  const steps = trace && Array.isArray(trace.step_results) ? trace.step_results : [];
  return steps.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object' && !Array.isArray(item));
};

const planTraceList = (trace: Record<string, unknown> | undefined, key: string): string[] => {
  const value = trace?.[key];
  return Array.isArray(value) ? value.map((item) => String(item || '').trim()).filter(Boolean) : [];
};

const planTraceDuration = (value: unknown): string => {
  const seconds = typeof value === 'number' ? value : Number(value || 0);
  return Number.isFinite(seconds) && seconds > 0 ? `${seconds.toFixed(1)}s` : '';
};

const planStepStatusColor = (step: Record<string, unknown>): string => {
  const status = String(step.status || '').toLowerCase();
  const ok = step.ok === true;
  if (['skipped', 'not_found', 'not_resolved', 'blocked'].includes(status)) return 'orange';
  if (['resolved', 'found', 'completed', 'ok'].includes(status) || ok) return 'green';
  if (status === 'error' || status === 'failed') return 'red';
  return 'blue';
};

const planStepStatusLabel = (step: Record<string, unknown>): string => {
  const status = String(step.status || '').trim();
  if (status) return status;
  return step.ok === true ? 'ok' : 'unknown';
};

const hasStructuredPlanTrace = (trace?: Record<string, unknown>, text?: string): boolean => (
  planTraceSteps(trace).length > 0 || Boolean(String(text || '').trim())
);

const hasMeaningfulDiagnosticTrace = (trace?: string): boolean => {
  const text = String(trace || '').trim();
  if (!text) return false;
  if (!/(Runtime basis|Structured Plan|Checked:|Skipped:|Observation:|Conclusion status: failed|validation|unsupported|blocked)/i.test(text)) {
    return false;
  }
  if (/^Diagnostic Trace\s*\nTiming:[^\n]*\nInterpreted: action=none/i.test(text) && !/(Checked:|Skipped:|Observation:|failed|Runtime basis)/i.test(text)) {
    return false;
  }
  return true;
};

const TrainPlanTracePanel: React.FC<{ trace?: Record<string, unknown>; text?: string }> = ({ trace, text }) => {
  if (!hasStructuredPlanTrace(trace, text)) return null;
  const steps = planTraceSteps(trace);
  const goal = String(trace?.goal || '').trim();
  const status = String(trace?.status || '').trim() || (steps.length ? 'ok' : 'trace');
  const safetyProfile = String(trace?.safety_profile || '').trim();
  const duration = planTraceDuration(trace?.duration_seconds);
  const validationErrors = planTraceList(trace, 'validation_errors');
  const validationWarnings = planTraceList(trace, 'validation_warnings');
  const statusColor = status === 'ok' || status === 'completed' ? 'green' : status.includes('failed') || validationErrors.length ? 'red' : 'orange';
  return (
    <div style={{ marginTop: 6, border: '1px solid #bbf7d0', borderRadius: 8, background: '#f0fdf4', padding: '8px 10px', fontSize: 11 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Typography.Text strong style={{ color: '#15803d', fontSize: 12 }}>Structured plan</Typography.Text>
        <Tag color={statusColor} style={{ marginRight: 0 }}>{status}</Tag>
        {safetyProfile ? <Tag color="cyan" style={{ marginRight: 0 }}>{safetyProfile}</Tag> : null}
        {duration ? <Tag color="default" style={{ marginRight: 0 }}>total {duration}</Tag> : null}
      </div>
      {goal ? <div style={{ marginTop: 6, color: '#166534' }}>Goal: {goal}</div> : null}
      {validationErrors.length || validationWarnings.length ? (
        <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 4 }}>
          {validationErrors.map((item, idx) => <div key={`err-${idx}`} style={{ color: '#b91c1c' }}>⚠ {item}</div>)}
          {validationWarnings.map((item, idx) => <div key={`warn-${idx}`} style={{ color: '#a16207' }}>ⓘ {item}</div>)}
        </div>
      ) : null}
      {steps.length ? (
        <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
          {steps.map((step, idx) => {
            const command = String(step.command || '').trim();
            const outputText = String(step.output || '').trim();
            const errorText = String(step.error || '').trim();
            const skipped = String(step.skipped_reason || '').trim();
            const stepDuration = planTraceDuration(step.duration_seconds);
            return (
              <div key={`${String(step.tool || 'step')}-${idx}`} style={{ border: '1px solid #dcfce7', borderRadius: 7, background: '#ffffff', padding: '6px 8px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <Tag color={planStepStatusColor(step)} style={{ marginRight: 0 }}>{planStepStatusLabel(step)}</Tag>
                  <Typography.Text strong style={{ fontSize: 11 }}>#{String(step.index || idx + 1)} {String(step.tool || 'step')}</Typography.Text>
                  {stepDuration ? <Typography.Text type="secondary" style={{ fontSize: 11 }}>{stepDuration}</Typography.Text> : null}
                </div>
                {skipped ? <div style={{ marginTop: 4, color: '#a16207' }}>Skipped: {skipped}</div> : null}
                {errorText ? <div style={{ marginTop: 4, color: '#b91c1c' }}>Error: {errorText}</div> : null}
                {outputText ? <div style={{ marginTop: 4, color: '#334155', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{outputText.length > 360 ? `${outputText.slice(0, 360).trim()}…` : outputText}</div> : null}
                {(command || (outputText && outputText.length > 360)) ? (
                  <details style={{ marginTop: 5 }}>
                    <summary style={{ cursor: 'pointer', color: '#15803d' }}>raw command/output</summary>
                    {command ? <pre style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', wordBreak: 'break-all', color: '#0f172a' }}>$ {command}</pre> : null}
                    {outputText ? <pre style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', wordBreak: 'break-word', color: '#0f172a' }}>{outputText}</pre> : null}
                  </details>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : String(text || '').trim() ? (
        <details style={{ marginTop: 6 }}>
          <summary style={{ cursor: 'pointer', color: '#15803d' }}>raw plan trace</summary>
          <pre style={{ margin: '8px 0 0', whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'monospace', color: '#0f172a' }}>{text}</pre>
        </details>
      ) : null}
    </div>
  );
};

const TrainDiagnosticTracePanel: React.FC<{ trace?: string }> = ({ trace }) => {
  if (!hasMeaningfulDiagnosticTrace(trace)) return null;
  return (
    <details style={{ marginTop: 6, border: '1px solid #bae6fd', borderRadius: 8, background: '#f0f9ff', padding: '6px 8px', fontSize: 11 }}>
      <summary style={{ cursor: 'pointer', color: '#0369a1', fontWeight: 600 }}>Diagnostic trace</summary>
      <pre style={{ margin: '8px 0 0', whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'monospace', color: '#0f172a' }}>{trace}</pre>
    </details>
  );
};

const TrainRuntimePanel: React.FC<{ snapshot?: RuntimeStateSnapshot; command?: string; streaming?: boolean; output?: string }> = ({ snapshot, command, streaming, output }) => {
  const rows = runtimeToolRows(snapshot);
  const prefix = runtimePathPrefix(snapshot);
  if (!snapshot && !command && !streaming) return null;
  const checkedAt = snapshot?.checked_at ? formatDateTime(snapshot.checked_at) : '';
  const phase = trainRuntimePhase(output, streaming);
  const summary = streaming
    ? phase.label
    : rows.length
      ? `Runtime · ${rows.length} tool${rows.length === 1 ? '' : 's'} resolved`
      : 'Runtime · ready';
  return (
    <details
      style={{
        marginTop: 6,
        border: '1px solid #c7d2fe',
        borderRadius: 8,
        background: '#eef2ff',
        padding: '6px 8px',
        fontSize: 11,
      }}
      open={streaming || false}
    >
      <summary style={{ cursor: 'pointer', color: '#4338ca', fontWeight: 600 }}>
        {summary}
      </summary>
      <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
        {checkedAt || snapshot?.container_name ? (
          <div style={{ color: '#64748b' }}>
            {checkedAt ? `inspect ${checkedAt}` : 'inspect'}{snapshot?.container_name ? ` · ${snapshot.container_name}` : ''}
          </div>
        ) : null}
        {rows.length ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {rows.map(([name, info]) => (
              <div key={name} style={{ display: 'grid', gridTemplateColumns: '74px 1fr', gap: 6, alignItems: 'baseline' }}>
                <Tag color={name === 'conda' || name === 'R' || name === 'Rscript' ? 'purple' : 'blue'} style={{ marginRight: 0, textAlign: 'center' }}>{name}</Tag>
                <Typography.Text className="mono" copyable style={{ fontSize: 11 }}>
                  {info.path}{info.version ? ` · ${info.version}` : ''}{info.source ? ` · ${info.source}` : ''}
                </Typography.Text>
              </div>
            ))}
          </div>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>
            {phase.emptyText}
          </Typography.Text>
        )}
        {prefix ? (
          <div style={{ background: '#111827', color: '#bfdbfe', borderRadius: 6, padding: '6px 8px', fontFamily: 'monospace', wordBreak: 'break-all' }}>
            {prefix}
          </div>
        ) : null}
        {command ? (
          <div style={{ background: '#0f172a', color: '#e2e8f0', borderRadius: 6, padding: '6px 8px', fontFamily: 'monospace', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
            $ {command}
          </div>
        ) : null}
      </div>
    </details>
  );
};

interface WorkerCenterProps {
  heading?: string;
  showOverview?: boolean;
  initialManagementWorkerId?: number | null;
  initialManagementWorkerName?: string;
  managementRequestKey?: number;
}

const WorkerCenter: React.FC<WorkerCenterProps> = ({
  heading = 'Specialist Profile Builder',
  showOverview = true,
  initialManagementWorkerId = null,
  initialManagementWorkerName = '',
  managementRequestKey = 0,
}) => {
  const [items, setItems] = useState<SavedWorkerItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [deletingWorkerId, setDeletingWorkerId] = useState<number | null>(null);
  const [savingSnapshotWorkerId, setSavingSnapshotWorkerId] = useState<number | null>(null);
  const [snapshotDirtyWorkerIds, setSnapshotDirtyWorkerIds] = useState<Set<number>>(() => new Set());
  const [profileUpdateMap, setProfileUpdateMap] = useState<Record<number, SpecialistProfileUpdateNotice>>({});
  const [editingWorker, setEditingWorker] = useState<SavedWorkerItem | null>(null);
  const [creatingWorker, setCreatingWorker] = useState(false);
  const [workerEditSaving, setWorkerEditSaving] = useState(false);
  const [dockerImages, setDockerImages] = useState<DockerImageOptionItem[]>([]);
  const [dockerImagesLoading, setDockerImagesLoading] = useState(false);
  const [workerForm] = Form.useForm();
  const editGenerationRef = useRef(0);
  const editBaselineRef = useRef<Record<string, unknown>>({});
  const [editDocumentStatus, setEditDocumentStatus] = useState<Record<string, 'loading' | 'ready' | 'error'>>({});

  const closeWorkerEditor = useCallback(() => {
    editGenerationRef.current += 1;
    setCreatingWorker(false);
    setEditingWorker(null);
    workerForm.resetFields();
  }, [workerForm]);

  // ── Train chat drawer state ─────────────────────────────────────────────────
  const [trainWorker, setTrainWorker] = useState<SavedWorkerItem | null>(null);
  const [trainInput, setTrainInput] = useState('');
  // Legacy planner removed: the worker chat always uses the agent loop.
  const trainAgentSessionMode = true;
  const [trainAgentSessionLoading, setTrainAgentSessionLoading] = useState(false);
  const [trainAgentSessionMetaMap, setTrainAgentSessionMetaMap] = useState<Record<number, JsonObject>>({});
  const [trainSendingMap, setTrainSendingMap] = useState<Record<number, boolean>>({});
  const [trainStoppingMap, setTrainStoppingMap] = useState<Record<number, boolean>>({});
  const [trainMessagesMap, setTrainMessagesMap] = useState<Record<number, TrainMsg[]>>({});
  const [trainAttachmentsMap, setTrainAttachmentsMap] = useState<Record<number, ChatAttachment[]>>({});
  const [trainAttachmentUploadingMap, setTrainAttachmentUploadingMap] = useState<Record<number, boolean>>({});
  const [trainActiveJobMap, setTrainActiveJobMap] = useState<Record<number, string | undefined>>({});
  const [trainAutoFollow, setTrainAutoFollow] = useState(true);
  const trainLogEndRef = useRef<HTMLDivElement>(null);
  const trainScrollRef = useRef<HTMLDivElement>(null);
  const trainShouldAutoFollowRef = useRef(true);
  const trainSocketRef = useRef<Socket | null>(null);
  const trainWorkerIdRef = useRef<number | null>(null);
  const trainAbortControllersRef = useRef<Record<number, AbortController>>({});
  const handledManagementRequestRef = useRef('');

  const trainMessages: TrainMsg[] = (trainWorker ? trainMessagesMap[trainWorker.id] : null) ?? [];
  const trainAttachments: ChatAttachment[] = (trainWorker ? trainAttachmentsMap[trainWorker.id] : null) ?? [];
  const trainAttachmentUploading = trainWorker ? Boolean(trainAttachmentUploadingMap[trainWorker.id]) : false;
  const trainSending: boolean = (trainWorker ? trainSendingMap[trainWorker.id] : false) ?? false;
  const trainStopping: boolean = (trainWorker ? trainStoppingMap[trainWorker.id] : false) ?? false;
  const trainActiveJobId = trainWorker ? trainActiveJobMap[trainWorker.id] : undefined;
  const trainAgentSessionMeta = trainWorker ? trainAgentSessionMetaMap[trainWorker.id] : undefined;
  const trainHasRunningJob = trainSending || Boolean(trainActiveJobId) || trainMessages.some((msg) => msg.isStreaming);

  const [workerSkills, setWorkerSkills] = useState<Record<number, WorkerLocalSkillItem[]>>({});
  const [skillsLoading, setSkillsLoading] = useState(false);
  const [deletingSkillKey, setDeletingSkillKey] = useState<string | null>(null);
  const [editingSkillKey, setEditingSkillKey] = useState<string | null>(null);
  const [editSkillOpen, setEditSkillOpen] = useState(false);
  const [editingSkillWorker, setEditingSkillWorker] = useState<SavedWorkerItem | null>(null);
  const [editingSkill, setEditingSkill] = useState<WorkerLocalSkillItem | null>(null);
  const [skillForm] = Form.useForm();

  const [experiencePackDrawerWorker, setExperiencePackDrawerWorker] = useState<SavedWorkerItem | null>(null);
  const [experiencePackMap, setExperiencePackMap] = useState<Record<number, WorkerExperiencePackItem>>({});
  const [experiencePackLoading, setExperiencePackLoading] = useState(false);
  const [experiencePackSaving, setExperiencePackSaving] = useState(false);
  const [experiencePackAppendTitle, setExperiencePackAppendTitle] = useState('');
  const [experiencePackAppendBody, setExperiencePackAppendBody] = useState('');

  const [workerSkillCards, setWorkerSkillCards] = useState<Record<number, WorkerSkillCardItem[]>>({});
  const [skillCardsLoading, setSkillCardsLoading] = useState(false);
  const [promotingSkillCardKey, setPromotingSkillCardKey] = useState<string | null>(null);
  const [creatingSkillCard, setCreatingSkillCard] = useState(false);
  const [skillCardForm] = Form.useForm();
  const [clawHubSkillInput, setClawHubSkillInput] = useState('');
  const [clawHubSkillTag, setClawHubSkillTag] = useState('latest');
  const [importingClawHubSkill, setImportingClawHubSkill] = useState(false);

  const listRequest = useRef<AbortController>();
  const fetchSavedWorkers = useCallback(
    async (q: string) => {
      listRequest.current?.abort();
      const controller = new AbortController();
      listRequest.current = controller;
      setLoading(true);
      try {
        const params = new URLSearchParams({
          saved_only: '1',
          limit: '200',
        });
        const trimmed = (q || '').trim();
        if (trimmed) {
          params.set('q', trimmed);
        }

        const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/saved?${params.toString()}`, { signal: controller.signal });
        if (!controller.signal.aborted) setItems(normalizeSavedWorkerItems(payload?.data));
      } catch (err: unknown) {
        if (!controller.signal.aborted) message.error(`Failed to load saved workers: ${getErrorMessage(err)}`);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    },
    []
  );

  const fetchDockerImages = useCallback(async () => {
    setDockerImagesLoading(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/docker/images?limit=500`);
      const rows = Array.isArray(payload?.data) ? payload.data : [];
      setDockerImages(rows.map((row) => toRecord(row)).map((row) => ({
        tag: String(row.tag || '').trim(),
        image_id: typeof row.image_id === 'string' ? row.image_id : undefined,
        created: typeof row.created === 'string' ? row.created : undefined,
        size: Number(row.size || 0),
        priority: Number(row.priority || 0),
      })).filter((row) => row.tag));
    } catch (err: unknown) {
      setDockerImages([]);
      message.warning(`Docker image list not loaded: ${getErrorMessage(err)}`);
    } finally {
      setDockerImagesLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchSavedWorkers('');
    return () => listRequest.current?.abort();
  }, [fetchSavedWorkers]);

  const openCreateWorker = useCallback(() => {
    if (!dockerImages.length && !dockerImagesLoading) {
      void fetchDockerImages();
    }
    setCreatingWorker(true);
    setEditingWorker(null);
    editGenerationRef.current += 1;
    editBaselineRef.current = { tool_notes: '', experience_pack: '' };
    setEditDocumentStatus({ tool_notes: 'ready', experience_pack: 'ready' });
    workerForm.resetFields();
    workerForm.setFieldsValue({
      worker_name: '',
      worker_type: '',
      persona_prompt: '',
      is_saved: true,
      docker_image_id: '',
      tool_notes: '',
      experience_pack: '',
    });
  }, [dockerImages.length, dockerImagesLoading, fetchDockerImages, workerForm]);

  const openEditWorker = useCallback((worker: SavedWorkerItem) => {
    if (!dockerImages.length && !dockerImagesLoading) {
      void fetchDockerImages();
    }
    setCreatingWorker(false);
    setEditingWorker(worker);
    const generation = ++editGenerationRef.current;
    const identity = {
      worker_name: worker.worker_name || `Worker ${worker.id}`,
      worker_type: worker.worker_type || '',
      persona_prompt: worker.persona_prompt || '',
      is_saved: worker.is_saved,
      docker_image_id: worker.docker_image_id || '',
    };
    editBaselineRef.current = { ...identity };
    setEditDocumentStatus({ tool_notes: 'loading', experience_pack: 'loading' });
    workerForm.resetFields();
    workerForm.setFieldsValue({ ...identity, tool_notes: '', experience_pack: '' });
    for (const [field, filename] of [['tool_notes', 'TOOLS.md'], ['experience_pack', 'MEMORY.md']]) {
      fetchJsonPayload(`${API_BASE_URL}/api/worker/${worker.id}/workspace/file?relative_path=${filename}`)
        .then((payload) => {
          if (editGenerationRef.current !== generation) return;
          const data = toRecord(payload?.data);
          const content = typeof data.content === 'string' ? data.content : '';
          editBaselineRef.current[field] = content;
          workerForm.setFieldsValue({ [field]: content });
          setEditDocumentStatus((current) => ({ ...current, [field]: 'ready' }));
        })
        .catch((err: unknown) => {
          if (editGenerationRef.current !== generation) return;
          setEditDocumentStatus((current) => ({ ...current, [field]: 'error' }));
          message.warning(`${filename} not loaded: ${getErrorMessage(err)}`);
        });
    }
  }, [dockerImages.length, dockerImagesLoading, fetchDockerImages, workerForm]);

  const handleSaveWorker = useCallback(async () => {
    if (!creatingWorker && !editingWorker) return;
    try {
      await workerForm.validateFields();
      const values = workerForm.getFieldsValue(true);
      setWorkerEditSaving(true);
      const { profile: requestValues, documents } = workerEditChanges(values, editBaselineRef.current, creatingWorker);
      let updated: JsonObject = editingWorker ? { ...editingWorker } : {};
      if (creatingWorker || Object.keys(requestValues).length) {
        const payload = await fetchJsonPayload(
          creatingWorker ? `${API_BASE_URL}/api/worker/saved` : `${API_BASE_URL}/api/worker/saved/${editingWorker?.id}`,
          {
            method: creatingWorker ? 'POST' : 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(requestValues),
          },
        );
        updated = toRecord(payload?.data);
        Object.assign(editBaselineRef.current, requestValues);
        if (creatingWorker) {
          const created = normalizeSavedWorkerItem(updated);
          if (!created) throw new Error('Invalid Specialist profile response');
          // If a document save fails, retry against this created profile.
          setCreatingWorker(false);
          setEditingWorker(created);
          setItems((previous) => [created, ...previous.filter((item) => item.id !== created.id)]);
        } else if (editingWorker) {
          // Keep already-saved profile changes if a later document save fails.
          setEditingWorker(mergeSavedWorkerItem(editingWorker, updated));
          setItems((previous) => previous.map((item) => (
            item.id === editingWorker.id ? mergeSavedWorkerItem(item, updated) : item
          )));
        }
      }
      const savedWorkerId = Number(updated.id || editingWorker?.id || 0);
      for (const document of documents) {
        await fetchJsonPayload(`${API_BASE_URL}/api/worker/${savedWorkerId}/workspace/file`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ relative_path: document.path, content: document.content }),
        });
        editBaselineRef.current[document.field] = document.content;
      }
      if (creatingWorker) {
        const createdWorker = normalizeSavedWorkerItem(updated);
        if (!createdWorker) throw new Error('Invalid Specialist profile response');
        message.success(`Specialist profile ${createdWorker.id} created`);
      } else {
        setItems((prev) => prev.map((item) => (
          item.id === editingWorker?.id ? mergeSavedWorkerItem(item, updated) : item
        )));
        message.success(`Specialist profile ${editingWorker?.id} updated`);
      }
      closeWorkerEditor();
    } catch (err: unknown) {
      if (isFormValidationError(err)) return;
      message.error(`${creatingWorker ? 'Create' : 'Update'} failed: ${getErrorMessage(err)}`);
    } finally {
      setWorkerEditSaving(false);
    }
  }, [creatingWorker, editingWorker, workerForm, closeWorkerEditor]);

  const handleDeleteWorker = useCallback(async (workerId: number) => {
    setDeletingWorkerId(workerId);
    try {
      await fetchJsonPayload(
        `${API_BASE_URL}/api/worker/saved/${workerId}?remove_snapshot=1`,
        { method: 'DELETE' },
      );
      setItems((prev) => prev.filter((x) => x.id !== workerId));
      message.success(`Specialist profile ${workerId} deleted`);
    } catch (err: unknown) {
      message.error(`Delete failed: ${getErrorMessage(err)}`);
    } finally {
      setDeletingWorkerId(null);
    }
  }, []);

  const fetchExperiencePack = useCallback(async (workerId: number) => {
    setExperiencePackLoading(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/${workerId}/memory/experience-pack`);
      const data = toRecord(payload?.data);
      setExperiencePackMap((prev) => ({
        ...prev,
        [workerId]: {
          filename: typeof data.filename === 'string' ? data.filename : 'MEMORY.md',
          content: typeof data.content === 'string' ? data.content : '',
        },
      }));
    } catch (err: unknown) {
      message.error(`Failed to load MEMORY.md: ${getErrorMessage(err)}`);
    } finally {
      setExperiencePackLoading(false);
    }
  }, []);

  const openExperiencePack = useCallback((worker: SavedWorkerItem) => {
    setExperiencePackDrawerWorker(worker);
    setExperiencePackAppendTitle('');
    setExperiencePackAppendBody('');
    fetchExperiencePack(worker.id);
  }, [fetchExperiencePack]);

  const handleSaveExperiencePack = useCallback(async () => {
    if (!experiencePackDrawerWorker) return;
    const wid = experiencePackDrawerWorker.id;
    const current = experiencePackMap[wid]?.content || '';
    if (!current.trim()) {
      message.warning('Experience pack content is empty.');
      return;
    }
    setExperiencePackSaving(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/${wid}/memory/experience-pack`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: 'replace', content: current }),
      });
      const data = toRecord(payload?.data);
      setExperiencePackMap((prev) => ({
        ...prev,
        [wid]: { filename: 'MEMORY.md', content: typeof data.content === 'string' ? data.content : current },
      }));
      message.success('Experience pack saved');
    } catch (err: unknown) {
      message.error(`Save MEMORY.md failed: ${getErrorMessage(err)}`);
    } finally {
      setExperiencePackSaving(false);
    }
  }, [experiencePackDrawerWorker, experiencePackMap]);

  const handleAppendExperiencePack = useCallback(async () => {
    if (!experiencePackDrawerWorker) return;
    const wid = experiencePackDrawerWorker.id;
    const body = experiencePackAppendBody.trim();
    if (!body) {
      message.warning('Write a note body first.');
      return;
    }
    setExperiencePackSaving(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/${wid}/memory/experience-pack`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: 'append', title: experiencePackAppendTitle || 'Experience note', body, source: 'workcenter' }),
      });
      const data = toRecord(payload?.data);
      setExperiencePackMap((prev) => ({
        ...prev,
        [wid]: { filename: 'MEMORY.md', content: typeof data.content === 'string' ? data.content : (prev[wid]?.content || '') },
      }));
      setExperiencePackAppendTitle('');
      setExperiencePackAppendBody('');
      setItems((prev) => prev.map((item) => (
        item.id === wid
          ? bumpWorkerCount(item, 'experience_pack_entries_count', 1)
          : item
      )));
      message.success('Experience note appended');
    } catch (err: unknown) {
      message.error(`Append experience note failed: ${getErrorMessage(err)}`);
    } finally {
      setExperiencePackSaving(false);
    }
  }, [experiencePackDrawerWorker, experiencePackAppendBody, experiencePackAppendTitle]);

  const fetchWorkerSkills = useCallback(async (workerId: number) => {
    setSkillsLoading(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/saved/${workerId}/skills`);
      const skills = normalizeWorkerLocalSkillItems(payload?.data);
      setWorkerSkills((prev) => ({
        ...prev,
        [workerId]: skills,
      }));
      setItems((prev) => prev.map((item) => (
        item.id === workerId
          ? { ...item, local_skills_count: skills.filter((skill) => !skill.is_builtin).length }
          : item
      )));
    } catch (err: unknown) {
      message.error(`Failed to load worker skills: ${getErrorMessage(err)}`);
    } finally {
      setSkillsLoading(false);
    }
  }, []);

  const fetchWorkerSkillCards = useCallback(async (workerId: number) => {
    setSkillCardsLoading(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/${workerId}/memory/skill-cards?limit=100`);
      setWorkerSkillCards((prev) => ({
        ...prev,
        [workerId]: normalizeWorkerSkillCardItems(payload?.data),
      }));
    } catch (err: unknown) {
      message.error(`Failed to load skill cards: ${getErrorMessage(err)}`);
    } finally {
      setSkillCardsLoading(false);
    }
  }, []);

  const editingWorkerId = editingWorker?.id;
  useEffect(() => {
    if (!editingWorkerId) return;
    setClawHubSkillInput('');
    setClawHubSkillTag('latest');
    skillCardForm.resetFields();
    void fetchWorkerSkills(editingWorkerId);
    void fetchWorkerSkillCards(editingWorkerId);
  }, [editingWorkerId, fetchWorkerSkills, fetchWorkerSkillCards, skillCardForm]);

  const refreshWorkerSkills = useCallback((worker: SavedWorkerItem) => {
    fetchWorkerSkills(worker.id);
    fetchWorkerSkillCards(worker.id);
  }, [fetchWorkerSkills, fetchWorkerSkillCards]);

  const handleImportClawHubWorkerSkill = useCallback(async () => {
    if (!editingWorker) return;
    const input = clawHubSkillInput.trim();
    if (!input) {
      message.warning('Paste a ClawHub link, install command, prompt, or slug first.');
      return;
    }
    setImportingClawHubSkill(true);
    try {
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/saved/${editingWorker.id}/skills`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_type: 'clawhub',
          clawhub_ref: input,
          tag: clawHubSkillTag.trim() || 'latest',
        }),
      });
      const created = normalizeWorkerLocalSkillItem(payload?.data);
      if (created) {
        setWorkerSkills((prev) => ({
          ...prev,
          [editingWorker.id]: [created, ...(prev[editingWorker.id] || []).filter((skill) => skill.id !== created.id)],
        }));
      }
      await fetchWorkerSkills(editingWorker.id);
      setClawHubSkillInput('');
      message.success(`Imported ClawHub skill${created ? `: ${created.display_name || created.id}` : ''}`);
    } catch (err: unknown) {
      message.error(`Import ClawHub skill failed: ${getErrorMessage(err)}`);
    } finally {
      setImportingClawHubSkill(false);
    }
  }, [clawHubSkillInput, clawHubSkillTag, fetchWorkerSkills, editingWorker]);

  const handleCreateSkillCard = useCallback(async () => {
    if (!editingWorker) return;
    try {
      const values = await skillCardForm.validateFields();
      setCreatingSkillCard(true);
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/${editingWorker.id}/memory/skill-cards`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...values,
          steps: typeof values.steps === 'string' ? values.steps.split('\n') : values.steps,
          recommended_packages: typeof values.recommended_packages === 'string' ? values.recommended_packages.split(/[\n,]/) : values.recommended_packages,
          outputs: typeof values.outputs === 'string' ? values.outputs.split('\n') : values.outputs,
          pitfalls: typeof values.pitfalls === 'string' ? values.pitfalls.split('\n') : values.pitfalls,
          triggers: parseJsonObjectField(values.triggers, 'Triggers'),
          environment: parseJsonObjectField(values.environment, 'Environment'),
          input_contract: parseJsonObjectField(values.input_contract, 'Input contract'),
          output_contract: parseJsonObjectField(values.output_contract, 'Output contract'),
        }),
      });
      const created = normalizeWorkerSkillCardItem(payload?.data);
      if (created) {
        setWorkerSkillCards((prev) => ({
          ...prev,
          [editingWorker.id]: [created, ...(prev[editingWorker.id] || [])],
        }));
        setItems((prev) => prev.map((item) => (
          item.id === editingWorker.id
            ? bumpWorkerCount(item, 'skill_cards_count', 1)
            : item
        )));
      }
      skillCardForm.resetFields();
      message.success('Skill card created');
    } catch (err: unknown) {
      if (isFormValidationError(err)) return;
      message.error(`Create skill card failed: ${getErrorMessage(err)}`);
    } finally {
      setCreatingSkillCard(false);
    }
  }, [editingWorker, skillCardForm]);

  const handlePromoteSkillCard = useCallback(async (workerId: number, cardId: number) => {
    const key = `${workerId}:${cardId}`;
    setPromotingSkillCardKey(key);
    try {
      await fetchJsonPayload(`${API_BASE_URL}/api/worker/${workerId}/memory/skill-cards/${cardId}/promote`, { method: 'POST' });
      setWorkerSkillCards((prev) => ({
        ...prev,
        [workerId]: (prev[workerId] || []).map((item) => (item.id === cardId ? { ...item, status: 'active' } : item)),
      }));
      await fetchWorkerSkills(workerId);
      await fetchWorkerSkillCards(workerId);
      message.success('Skill card promoted to Local Skill');
    } catch (err: unknown) {
      message.error(`Promote failed: ${getErrorMessage(err)}`);
    } finally {
      setPromotingSkillCardKey(null);
    }
  }, [fetchWorkerSkills, fetchWorkerSkillCards]);

  const handleDeleteWorkerSkill = useCallback(async (workerId: number, skillId: string) => {
    const key = `${workerId}:${skillId}`;
    setDeletingSkillKey(key);
    try {
      await fetchJsonPayload(`${API_BASE_URL}/api/worker/saved/${workerId}/skills/${encodeURIComponent(skillId)}`, {
        method: 'DELETE',
      });
      setWorkerSkills((prev) => ({
        ...prev,
        [workerId]: (prev[workerId] || []).filter((item) => item.id !== skillId),
      }));
      setItems((prev) => prev.map((item) => (
        item.id === workerId
          ? bumpWorkerCount(item, 'local_skills_count', -1)
          : item
      )));
      message.success(`Specialist skill ${skillId} deleted`);
    } catch (err: unknown) {
      message.error(`Delete skill failed: ${getErrorMessage(err)}`);
    } finally {
      setDeletingSkillKey(null);
    }
  }, []);

  const openEditWorkerSkill = useCallback((worker: SavedWorkerItem, skill: WorkerLocalSkillItem) => {
    setEditingSkillWorker(worker);
    setEditingSkill(skill);
    skillForm.setFieldsValue({
      display_name: skill.display_name || '',
      description: skill.description || '',
      category: skill.category || '',
      enabled: skill.enabled ?? true,
      visible_to_worker: skill.visible_to_worker ?? true,
      prompt_markdown: skill.prompt_markdown || '',
      examples_markdown: skill.examples_markdown || '',
      triggers: jsonObjectToText(skill.triggers),
      environment: jsonObjectToText(skill.environment),
      input_contract: jsonObjectToText(skill.input_contract),
      output_contract: jsonObjectToText(skill.output_contract),
      maturity: skill.maturity || 'validated',
    });
    setEditSkillOpen(true);
  }, [skillForm]);

  const handleUpdateWorkerSkill = useCallback(async () => {
    if (!editingSkillWorker || !editingSkill) return;
    try {
      const values = await skillForm.validateFields();
      const key = `${editingSkillWorker.id}:${editingSkill.id}`;
      setEditingSkillKey(key);
      const payload = await fetchJsonPayload(
        `${API_BASE_URL}/api/worker/saved/${editingSkillWorker.id}/skills/${encodeURIComponent(editingSkill.id)}`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ...values,
            triggers: parseJsonObjectField(values.triggers, 'Triggers'),
            environment: parseJsonObjectField(values.environment, 'Environment'),
            input_contract: parseJsonObjectField(values.input_contract, 'Input contract'),
            output_contract: parseJsonObjectField(values.output_contract, 'Output contract'),
          }),
        },
      );
      const nextSkill = toRecord(payload?.data);
      setWorkerSkills((prev) => ({
        ...prev,
        [editingSkillWorker.id]: (prev[editingSkillWorker.id] || []).map((item) => (
          item.id === editingSkill.id ? normalizeWorkerLocalSkillItem({ ...item, ...nextSkill }) ?? item : item
        )),
      }));
      message.success(`Specialist skill ${editingSkill.id} updated`);
      setEditSkillOpen(false);
      setEditingSkill(null);
      setEditingSkillWorker(null);
      skillForm.resetFields();
    } catch (err: unknown) {
      if (isFormValidationError(err)) return;
      message.error(`Update skill failed: ${getErrorMessage(err)}`);
    } finally {
      setEditingSkillKey(null);
    }
  }, [editingSkillWorker, editingSkill, skillForm]);

  // Auto-follow train output only while the user is already near the bottom.
  // If they scroll up to inspect logs, do not keep dragging the viewport down.
  const lastMsgOutput = trainMessages.length > 0 ? trainMessages[trainMessages.length - 1].output : '';
  useEffect(() => {
    if (trainShouldAutoFollowRef.current && trainLogEndRef.current) {
      trainLogEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [trainMessages.length, lastMsgOutput]);

  const handleTrainScroll = useCallback(() => {
    const el = trainScrollRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    trainShouldAutoFollowRef.current = nearBottom;
    setTrainAutoFollow(nearBottom);
  }, []);

  const resumeTrainAutoFollow = useCallback(() => {
    trainShouldAutoFollowRef.current = true;
    setTrainAutoFollow(true);
    window.requestAnimationFrame(() => trainLogEndRef.current?.scrollIntoView({ behavior: 'smooth' }));
  }, []);

  const setMsgs = useCallback((wid: number, updater: (prev: TrainMsg[]) => TrainMsg[]) => {
    setTrainMessagesMap((map) => ({ ...map, [wid]: updater(map[wid] ?? []) }));
  }, []);

  const recordProfileUpdate = useCallback((wid: number, raw: Record<string, unknown>) => {
    const notice = normalizeProfileUpdateNotice(raw);
    if (!notice) return;
    setProfileUpdateMap((prev) => ({ ...prev, [wid]: notice }));
    void fetchWorkerSkills(wid);
  }, [fetchWorkerSkills]);

  // Only management chat needs a streaming connection, not the profile grid.
  const managementOpen = !!trainWorker;
  useEffect(() => {
    if (!managementOpen) return;
    const socket = io(SOCKET_IO_BASE_URL, { transports: ['websocket'], reconnectionAttempts: 5 });
    trainSocketRef.current = socket;
    socket.on('connect', () => {
      if (trainWorkerIdRef.current) socket.emit('join', { room: `__train_chat_${trainWorkerIdRef.current}__` });
    });
    socket.on('worker_log', (payload: unknown) => {
      if (!isTrainLogPayload(payload)) return;
      const wid = trainWorkerIdRef.current;
      if (!wid || payload.worker_id !== wid) return;
      const logType = payload.type;
      const content = payload.content ?? '';
      const logData = toRecord(payload.data);
      const jobId = payload.job_id || (typeof logData.job_id === 'string' ? logData.job_id : undefined);
      const runtimeSnapshot = normalizeRuntimeSnapshot(logData.runtime_state_snapshot);
      const runtimeCommand = typeof logData.runtime_command === 'string' ? logData.runtime_command : '';
      if (logType === 'stdout') {
        // Append chunk to the last streaming message's output
        setTrainMessagesMap((map) => appendOrUpdateTrainAssistantMessage(
          map,
          wid,
          () => ({ role: 'assistant', content: TRAIN_STREAM_PLACEHOLDER, output: content, success: true, isStreaming: true }),
          (msg) => ({ ...msg, output: (msg.output || '') + content }),
        ));
      } else if (logType === 'done' || logType === 'error') {
        // Mark streaming complete and keep the completion/error summary visible.
        // Previously this only flipped isStreaming=false, so long downloads could finish
        // with terminal output but no final user-visible answer.
        if (jobId) {
          setTrainActiveJobMap((prev) => (
            prev[wid] === jobId ? { ...prev, [wid]: undefined } : prev
          ));
        } else {
          setTrainActiveJobMap((prev) => (
            prev[wid] ? { ...prev, [wid]: undefined } : prev
          ));
        }
        const statusText = content.trim();
        const finalReply = trainCompletionReply(logType, statusText || trainStatusFallback(logType));
        if (logType === 'done' && logData.environment_changed === true) {
          setSnapshotDirtyWorkerIds((prev) => {
            const next = new Set(prev);
            next.add(wid);
            return next;
          });
        }
        if (logType === 'done') {
          recordProfileUpdate(wid, logData);
        }
        setTrainMessagesMap((map) => {
          const msgs = map[wid] ?? [];
          const lastIdx = msgs.length - 1;
          const lastMsg = lastIdx >= 0 ? msgs[lastIdx] : null;
          let nextMsgs = msgs;
          if (
            lastMsg?.role === 'assistant' &&
            (lastMsg.isStreaming || lastMsg.content === TRAIN_STREAM_PLACEHOLDER || String(lastMsg.output || '').startsWith('Analysis Process'))
          ) {
            nextMsgs = msgs.map((msg, idx) => (
              idx === lastIdx
                ? {
                  ...msg,
                  content: msg.content === TRAIN_STREAM_PLACEHOLDER ? 'Analysis Process' : msg.content,
                  isStreaming: false,
                  success: logType === 'done',
                  runtimeSnapshot: runtimeSnapshot || msg.runtimeSnapshot,
                  runtimeCommand: runtimeCommand || msg.runtimeCommand,
                }
                : msg
            ));
          }
          return {
            ...map,
            [wid]: [
              ...nextMsgs,
              {
                role: 'assistant',
                content: finalReply,
                output: trainStatusBlock(statusText),
                success: logType === 'done',
                isStreaming: false,
                runtimeSnapshot,
                runtimeCommand,
              },
            ],
          };
        });
      }
    });
    return () => {
      socket.disconnect();
      trainSocketRef.current = null;
      trainWorkerIdRef.current = null;
    };
  }, [recordProfileUpdate, managementOpen]);

  // Join/leave worker-specific room when train drawer opens/closes
  useEffect(() => {
    const socket = trainSocketRef.current;
    if (!socket) return;
    // Leave previous room
    if (trainWorkerIdRef.current !== null) {
      socket.emit('leave', { room: `__train_chat_${trainWorkerIdRef.current}__` });
    }
    if (trainWorker) {
      trainWorkerIdRef.current = trainWorker.id;
      if (socket.connected) socket.emit('join', { room: `__train_chat_${trainWorker.id}__` });
    } else {
      trainWorkerIdRef.current = null;
    }
  }, [trainWorker]);

  // Reconcile active jobs in case the Socket.IO completion event was missed.
  useEffect(() => {
    if (!trainWorker || !trainActiveJobId) return undefined;
    let cancelled = false;
    const wid = trainWorker.id;
    const syncJobStatus = async () => {
      try {
        const params = new URLSearchParams({ worker_id: String(wid), job_id: trainActiveJobId });
        const data = await fetchJsonPayload(`${API_BASE_URL}/api/worker/train/job_status?${params.toString()}`);
        if (cancelled) return;
        const status = typeof data.job_status === 'string' ? data.job_status : '';
        if (status && status !== 'running') {
          setTrainActiveJobMap((prev) => (
            prev[wid] === trainActiveJobId ? { ...prev, [wid]: undefined } : prev
          ));
          const statusLogType: TrainLogType = status === 'done' ? 'done' : 'error';
          const reply = typeof data.reply === 'string' && data.reply.trim()
            ? data.reply
            : trainStatusFallback(statusLogType);
          const outputText = typeof data.output === 'string' ? data.output : '';
          const runtimeSnapshot = normalizeRuntimeSnapshot(data.runtime_state_snapshot);
          const runtimeCommand = typeof data.runtime_command === 'string' ? data.runtime_command : '';
          const diagnosticTrace = typeof data.diagnostic_trace === 'string' ? data.diagnostic_trace : '';
          const planTraceText = typeof data.plan_trace_text === 'string' ? data.plan_trace_text : '';
          const planTrace = toRecord(data.plan_trace);
          const timings = toRecord(data.timings) as Record<string, number>;
          if (
            data.success !== false
            && statusLogType === 'done'
            && data.environment_changed === true
          ) {
            setSnapshotDirtyWorkerIds((prev) => {
              const next = new Set(prev);
              next.add(wid);
              return next;
            });
          }
          if (data.success !== false && statusLogType === 'done') {
            recordProfileUpdate(wid, toRecord(data));
          }
          setTrainMessagesMap((map) => {
            const msgs = map[wid] ?? [];
            const lastIdx = msgs.length - 1;
            const lastMsg = lastIdx >= 0 ? msgs[lastIdx] : null;
            let nextMsgs = msgs;
            if (lastMsg?.role === 'assistant' && (lastMsg.isStreaming || lastMsg.content === TRAIN_STREAM_PLACEHOLDER)) {
              nextMsgs = msgs.map((msg, idx) => (
                idx === lastIdx
                  ? { ...msg, isStreaming: false, success: data.success !== false, runtimeSnapshot: runtimeSnapshot || msg.runtimeSnapshot, runtimeCommand: runtimeCommand || msg.runtimeCommand }
                  : msg
              ));
            }
            return {
              ...map,
              [wid]: [
                ...nextMsgs,
                { role: 'assistant', content: reply, output: outputText, success: data.success !== false, isStreaming: false, runtimeSnapshot, runtimeCommand, diagnosticTrace, planTraceText, planTrace, timings },
              ],
            };
          });
        }
      } catch {
        // Best-effort only; Socket.IO remains the primary streaming channel.
      }
    };
    syncJobStatus();
    const intervalId = window.setInterval(syncJobStatus, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [trainWorker, trainActiveJobId, recordProfileUpdate]);

  const loadTrainAgentSession = useCallback(async (worker: SavedWorkerItem) => {
    setTrainAgentSessionLoading(true);
    try {
      const params = new URLSearchParams({ worker_id: String(worker.id), mode: 'package-manager', limit: '40' });
      const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/agent/session?${params.toString()}`);
      const data = toRecord(payload.data);
      const rows = Array.isArray(data.messages) ? data.messages : [];
      const msgs: TrainMsg[] = rows.map((row): TrainMsg | null => {
        const item = toRecord(row);
        const role = item.role === 'assistant' ? 'assistant' : item.role === 'user' ? 'user' : '';
        const content = typeof item.content === 'string' ? item.content : '';
        if (!role || !content) return null;
        const trace = toRecord(item.tool_trace);
        return {
          role,
          content,
          planTrace: trace && Object.keys(trace).length ? trace : undefined,
          attachments: parseChatAttachments(item.attachments),
        };
      }).filter((item): item is TrainMsg => Boolean(item));
      setTrainAgentSessionMetaMap((map) => ({ ...map, [worker.id]: toRecord(data.context_status) }));
      setTrainMessagesMap((map) => ({
        ...map,
        [worker.id]: msgs.length ? msgs : [{ role: 'assistant', content: `Specialist management session ready for **${worker.worker_name || `Specialist ${worker.id}`}**. You can install or inspect packages, run environment commands, and manage AGENTS.md, SOUL.md, TOOLS.md, MEMORY.md, and Skills through the available tools.` }],
      }));
    } catch (err: unknown) {
      message.warning(`Load Agent Loop failed: ${getErrorMessage(err)}`);
    } finally {
      setTrainAgentSessionLoading(false);
    }
  }, []);

  const handleTrainAttachmentUpload = useCallback(async (file: File) => {
    if (!trainWorker) throw new Error('Select a Specialist first.');
    const workerId = trainWorker.id;
    setTrainAttachmentUploadingMap((map) => ({ ...map, [workerId]: true }));
    try {
      const body = new FormData();
      body.append('file', file);
      const response = await fetch(`${API_BASE_URL}/api/worker/${workerId}/workspace/attachments`, {
        method: 'POST',
        body,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Attachment upload failed (${response.status})`);
      }
      const attachment = parseChatAttachments([payload?.data?.attachment])[0];
      if (!attachment) throw new Error('Attachment upload returned no file descriptor.');
      setTrainAttachmentsMap((map) => ({
        ...map,
        [workerId]: [
          ...(map[workerId] || []).filter((item) => item.path !== attachment.path),
          attachment,
        ].slice(-8),
      }));
    } finally {
      setTrainAttachmentUploadingMap((map) => ({ ...map, [workerId]: false }));
    }
  }, [trainWorker]);

  const handleRemoveTrainAttachment = useCallback((attachmentId: string) => {
    if (!trainWorker) return;
    const workerId = trainWorker.id;
    setTrainAttachmentsMap((map) => ({
      ...map,
      [workerId]: (map[workerId] || []).filter((item) => item.attachmentId !== attachmentId),
    }));
  }, [trainWorker]);

  const handleTrainAgentReset = useCallback(async () => {
    if (!trainWorker) return;
    const wid = trainWorker.id;
    setTrainAgentSessionLoading(true);
    try {
      await fetchJsonPayload(`${API_BASE_URL}/api/worker/agent/reset`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          worker_id: wid,
          mode: 'package-manager',
          management_scope: 'specialist-global',
        }),
      });
      setTrainActiveJobMap((prev) => ({ ...prev, [wid]: undefined }));
      setTrainSendingMap((prev) => ({ ...prev, [wid]: false }));
      setTrainMessagesMap((map) => ({
        ...map,
        [wid]: [{ role: 'assistant', content: `New Specialist management session started for **${trainWorker.worker_name || `Specialist ${wid}`}**. Previous management chat history has been cleared.` }],
      }));
      message.success('New Specialist package session started');
    } catch (err: unknown) {
      message.error(`Start new session failed: ${getErrorMessage(err)}`);
    } finally {
      setTrainAgentSessionLoading(false);
    }
  }, [trainWorker]);

  const openTrainDrawer = useCallback((item: SavedWorkerItem) => {
    setTrainWorker(item);
    setTrainInput('');
    if (trainAgentSessionMode) {
      return;
    }
    // Initialize greeting only on first open
    setTrainMessagesMap((map) => {
      if (map[item.id]?.length) return map;
      return {
        ...map,
        [item.id]: [{ role: 'assistant' as const, content: `Hi! I manage the package environment for **${item.worker_name || `Specialist ${item.id}`}**. Tell me what to install, check, or validate — in any language.

Examples:
- Install scanpy and anndata
- Is numpy installed?
- pip list` }],
      };
    });
  }, [trainAgentSessionMode]);

  useEffect(() => {
    const workerId = Number(initialManagementWorkerId || 0);
    if (workerId <= 0 || managementRequestKey <= 0) return;
    const requestToken = `${workerId}:${managementRequestKey}`;
    if (handledManagementRequestRef.current === requestToken) return;
    const target = items.find((item) => Number(item.id) === workerId) || {
      id: workerId,
      worker_name: initialManagementWorkerName.trim() || `Specialist ${workerId}`,
      worker_type: '',
      is_saved: true,
      has_snapshot: false,
      packages_count: 0,
    };
    handledManagementRequestRef.current = requestToken;
    openTrainDrawer(target);
  }, [initialManagementWorkerId, initialManagementWorkerName, items, managementRequestKey, openTrainDrawer]);

  useEffect(() => {
    if (trainWorker && trainAgentSessionMode) {
      loadTrainAgentSession(trainWorker);
    }
  }, [trainAgentSessionMode, trainWorker, loadTrainAgentSession]);

  const handleTrainSend = useCallback(async () => {
    if (!trainWorker || (!trainInput.trim() && trainAttachments.length === 0) || trainSending) return;
    const wid = trainWorker.id;
    const attachments = [...trainAttachments];
    const userMsg = trainInput.trim() || "Please review and process the attached files.";
    const activeJobId = trainActiveJobMap[wid];
    const useAgentSession = trainAgentSessionMode;
    setTrainInput('');
    resumeTrainAutoFollow();
    const startedAt = new Date().toLocaleTimeString();
    if (useAgentSession) {
      setMsgs(wid, (prev) => [
        ...prev,
        { role: 'user', content: userMsg, attachments },
        {
          role: 'assistant',
          content: TRAIN_STREAM_PLACEHOLDER,
          output: `Agent Loop\n[${startedAt}] UI accepted request; waiting for session response...\n`,
          success: true,
          isStreaming: true,
        },
      ]);
      setTrainSendingMap((prev) => ({ ...prev, [wid]: true }));
      const controller = new AbortController();
      trainAbortControllersRef.current[wid] = controller;
      const timeoutId = window.setTimeout(() => controller.abort(), 180000);
      try {
        const payload = await fetchJsonPayload(`${API_BASE_URL}/api/worker/agent/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          signal: controller.signal,
          body: JSON.stringify({
            worker_id: wid,
            message: userMsg,
            mode: 'package-manager',
            management_scope: 'specialist-global',
            attachments: attachments.map((item) => ({
              attachment_id: item.attachmentId,
              path: item.path,
            })),
          }),
        });
        const data = toRecord(payload.data) || payload;
        const replyText = typeof data.reply === 'string' && data.reply.trim()
          ? data.reply
          : (typeof payload.reply === 'string' ? payload.reply : getPayloadMessage(payload, '(no reply)'));
        const outputText = typeof data.output === 'string' ? data.output : '';
        const diagnosticTrace = typeof data.diagnostic_trace === 'string' ? data.diagnostic_trace : '';
        const planTraceText = typeof data.plan_trace_text === 'string' ? data.plan_trace_text : '';
        const planTrace = toRecord(data.plan_trace || data.tool_trace);
        const runtimeCommand = typeof data.runtime_command === 'string' ? data.runtime_command : '';
        const phase = typeof data.phase === 'string' ? data.phase : 'agent_session';
        const toolKind = typeof data.tool_kind === 'string' ? data.tool_kind : '';
        const responseJobId = isTrainJobMarker(outputText) ? outputText.slice(TRAIN_JOB_PREFIX.length) : '';
        const isStreaming = Boolean(responseJobId);
        setTrainAttachmentsMap((map) => ({ ...map, [wid]: [] }));
        if (responseJobId) {
          setTrainActiveJobMap((prev) => ({ ...prev, [wid]: responseJobId }));
        }
        setTrainAgentSessionMetaMap((map) => ({ ...map, [wid]: toRecord(data.context_status) }));
        setMsgs(wid, (prev) => {
          const lastIdx = prev.length - 1;
          return prev.map((msg, idx) => {
            if (!(idx === lastIdx && msg.role === 'assistant' && msg.content === TRAIN_STREAM_PLACEHOLDER)) {
              return msg;
            }
            if (isStreaming) {
              // Background agent turn dispatched: keep this message streaming so
              // SocketIO stdout chunks append to it and the done event /
              // /train/job_status poll finalize it with the real reply. Do NOT
              // settle it here with the interim "dispatched" text.
              return {
                ...msg,
                output: `Agent Loop\n[${new Date().toLocaleTimeString()}] ${phase}: ${replyText}\n`,
                success: true,
                isStreaming: true,
              };
            }
            // Synchronous reply (legacy fallback path): settle immediately.
            return {
              ...msg,
              content: replyText,
              output: [`Agent Loop\n[${new Date().toLocaleTimeString()}] ${phase}`, outputText ? `\nResult\n${outputText}` : ''].filter(Boolean).join(''),
              success: data.success !== false,
              isStreaming: false,
              runtimeCommand,
              diagnosticTrace,
              planTraceText,
              planTrace,
            };
          });
        });
      } catch (err: unknown) {
        const timedOut = err instanceof DOMException && err.name === 'AbortError';
        setMsgs(wid, (prev) => {
          const content = timedOut
            ? 'Agent Loop request timed out.'
            : `Agent Loop failed: ${getErrorMessage(err)}`;
          const lastIdx = prev.length - 1;
          return prev.map((msg, idx) => (
            idx === lastIdx && msg.role === 'assistant' && msg.content === TRAIN_STREAM_PLACEHOLDER
              ? { ...msg, content, success: false, isStreaming: false }
              : msg
          ));
        });
      } finally {
        window.clearTimeout(timeoutId);
        delete trainAbortControllersRef.current[wid];
        setTrainSendingMap((prev) => ({ ...prev, [wid]: false }));
      }
      return;
    }
    setMsgs(wid, (prev) => [
      ...prev,
      { role: 'user', content: userMsg },
      {
        role: 'assistant',
        content: TRAIN_STREAM_PLACEHOLDER,
        output: `Analysis Process\n[${startedAt}] UI accepted request; waiting for worker updates...\n`,
        success: true,
        isStreaming: true,
      },
    ]);
    setTrainSendingMap((prev) => ({ ...prev, [wid]: true }));
    const controller = new AbortController();
    trainAbortControllersRef.current[wid] = controller;
    const timeoutId = window.setTimeout(() => controller.abort(), 180000);
    try {
      const data = await fetchJsonPayload(`${API_BASE_URL}/api/worker/train/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
          body: JSON.stringify({
            worker_id: wid,
            message: userMsg,
            management_scope: 'specialist-global',
            active_job_id: activeJobId,
          legacy_planner: !trainAgentSessionMode,
          history: trainMessages.slice(-15).map((m) => ({
            role: m.role,
            content: trainMessageHistoryContent(m),
          })),
        }),
      });
      const outputText = typeof data.output === 'string' ? data.output : '';
      const replyText = typeof data.reply === 'string' && data.reply.trim()
        ? data.reply
        : getPayloadMessage(data, '(no reply)');
      const responseJobId = typeof data.job_id === 'string' && data.job_id.trim()
        ? data.job_id.trim()
        : (isTrainJobMarker(outputText) ? outputText.slice(TRAIN_JOB_PREFIX.length) : '');
      const responseJobStatus = typeof data.job_status === 'string' ? data.job_status : '';
      const runtimeSnapshot = normalizeRuntimeSnapshot(data.runtime_state_snapshot);
      const runtimeCommand = typeof data.runtime_command === 'string' ? data.runtime_command : '';
      const diagnosticTrace = typeof data.diagnostic_trace === 'string' ? data.diagnostic_trace : '';
      const planTraceText = typeof data.plan_trace_text === 'string' ? data.plan_trace_text : '';
      const planTrace = toRecord(data.plan_trace);
      const timings = toRecord(data.timings) as Record<string, number>;
      // Mark as streaming if the backend started a background job
      const isStreaming = responseJobStatus === 'running' || isTrainJobMarker(outputText);
      if (responseJobId) {
        setTrainActiveJobMap((prev) => ({
          ...prev,
          [wid]: isStreaming ? responseJobId : undefined,
        }));
      }
      setMsgs(wid, (prev) => {
        if (prev.length > 0) {
          const lastIdx = prev.length - 1;
          const lastMsg = prev[lastIdx];
          if (lastMsg.role === 'assistant' && lastMsg.content === TRAIN_STREAM_PLACEHOLDER) {
            const existingOutput = lastMsg.output || '';
            const finalOutput = isStreaming
              ? existingOutput
              : [existingOutput, outputText ? `\nResult\n${outputText}` : ''].filter(Boolean).join('');
            return prev.map((msg, idx) => (
              idx === lastIdx
                ? { ...msg, content: replyText, output: finalOutput, success: data.success !== false, isStreaming, jobId: isStreaming && responseJobId ? `${TRAIN_JOB_PREFIX}${responseJobId}` : msg.jobId, runtimeSnapshot, runtimeCommand, diagnosticTrace, planTraceText, planTrace, timings }
                : msg
            ));
          }
        }
        return [...prev, { role: 'assistant', content: replyText, output: isStreaming ? '' : outputText, success: data.success !== false, isStreaming, jobId: isStreaming && responseJobId ? `${TRAIN_JOB_PREFIX}${responseJobId}` : undefined, runtimeSnapshot, runtimeCommand, diagnosticTrace, planTraceText, planTrace, timings }];
      });
    } catch (err: unknown) {
      const timedOut = err instanceof DOMException && err.name === 'AbortError';
      setMsgs(wid, (prev) => {
        const content = timedOut
          ? 'Request timed out while waiting for the Specialist package command. The backend may still finish and stream a Done event; ask for status or try Stop if needed.'
          : `Package environment chat failed: ${getErrorMessage(err)}`;
        if (prev.length > 0) {
          const lastIdx = prev.length - 1;
          const lastMsg = prev[lastIdx];
          if (lastMsg.role === 'assistant' && lastMsg.content === TRAIN_STREAM_PLACEHOLDER) {
            return prev.map((msg, idx) => (
              idx === lastIdx ? { ...msg, content, success: false, isStreaming: false } : msg
            ));
          }
        }
        return [...prev, { role: 'assistant', content, success: false }];
      });
    } finally {
      window.clearTimeout(timeoutId);
      if (trainAbortControllersRef.current[wid] === controller) {
        delete trainAbortControllersRef.current[wid];
      }
      setTrainSendingMap((prev) => ({ ...prev, [wid]: false }));
    }
  }, [trainWorker, trainInput, trainAttachments, trainSending, trainMessages, trainActiveJobMap, trainAgentSessionMode, setMsgs, resumeTrainAutoFollow]);

  const handleTrainStop = useCallback(async () => {
    if (!trainWorker) return;
    const wid = trainWorker.id;
    trainAbortControllersRef.current[wid]?.abort();
    delete trainAbortControllersRef.current[wid];
    const activeJobId = trainActiveJobMap[wid];
    setTrainStoppingMap((prev) => ({ ...prev, [wid]: true }));
    setTrainSendingMap((prev) => ({ ...prev, [wid]: false }));
    setMsgs(wid, (prev) => appendOrUpdateTrainAssistantMessage(
      { [wid]: prev },
      wid,
      () => ({ role: 'assistant', content: "Stopping the current task…", success: true, isStreaming: false }),
      (msg) => ({ ...msg, content: msg.content === TRAIN_STREAM_PLACEHOLDER ? "Stopping the current task…" : msg.content, isStreaming: false }),
    )[wid] ?? prev);
    try {
      const data = await fetchJsonPayload(`${API_BASE_URL}/api/worker/train/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          worker_id: wid,
          management_scope: 'specialist-global',
          mode: 'package-manager',
          active_job_id: activeJobId,
          job_id: activeJobId,
          history: trainMessages.slice(-8).map((m) => ({
            role: m.role,
            content: trainMessageHistoryContent(m),
          })),
        }),
      });
      const reply = typeof data.reply === 'string' && data.reply.trim()
        ? data.reply
        : getPayloadMessage(data, "Stop requested for the current task.");
      const stopped = Array.isArray(data.stopped) ? data.stopped : [];
      if (!activeJobId || stopped.includes(activeJobId)) {
        setTrainActiveJobMap((prev) => ({ ...prev, [wid]: undefined }));
      }
      setMsgs(wid, (prev) => [...prev, { role: 'assistant', content: reply, success: data.code !== 500 }]);
    } catch (err: unknown) {
      setMsgs(wid, (prev) => [...prev, { role: 'assistant', content: `Stop failed: ${getErrorMessage(err)}`, success: false }]);
    } finally {
      setTrainStoppingMap((prev) => ({ ...prev, [wid]: false }));
    }
  }, [trainWorker, trainMessages, trainActiveJobMap, setMsgs]);

  const saveWorkerSnapshot = useCallback(async (worker: SavedWorkerItem, appendTrainMessage = false) => {
    const wid = worker.id;
    const messageKey = `worker_snapshot_${wid}`;
    setSavingSnapshotWorkerId(wid);
    message.loading({ content: `Saving environment snapshot for ${worker.worker_name || `Specialist ${wid}`}…`, key: messageKey, duration: 0 });
    try {
      const data = await fetchJsonPayload(`${API_BASE_URL}/api/worker/save`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          worker_id: wid,
          save_type: 'snapshot',
          management_scope: 'specialist-global',
        }),
      });

      const responseData = toRecord(data.data);
      const savedWorker = toRecord(responseData.worker);
      const imageId = data.image_id || responseData.image_id;
      const imageIdText = typeof imageId === 'string' ? imageId : '';
      if (imageIdText) {
        setDockerImages((prev) => prev.some((item) => item.tag === imageIdText) ? prev : [{ tag: imageIdText, priority: 0 }, ...prev]);
      }
      message.success({ content: `Snapshot saved: ${getPayloadMessage(data, imageIdText)}`, key: messageKey, duration: 3 });
      setSnapshotDirtyWorkerIds((prev) => {
        const next = new Set(prev);
        next.delete(wid);
        return next;
      });
      setItems((prev) => prev.map((item) => (
        item.id === wid
          ? mergeSavedWorkerItem(item, {
              ...savedWorker,
              has_snapshot: true,
              snapshot_status: 'available',
              snapshot_image_recorded: true,
              docker_image_id: imageIdText || savedWorker.docker_image_id,
            })
          : item
      )));
      if (appendTrainMessage) {
        setMsgs(wid, (prev) => [...prev, { role: 'assistant', content: 'Snapshot saved! The current environment is now persistent.' }]);
      }
    } catch (err: unknown) {
      message.error({ content: `Snapshot failed: ${getErrorMessage(err)}`, key: messageKey, duration: 4 });
    } finally {
      setSavingSnapshotWorkerId((current) => (current === wid ? null : current));
    }
  }, [setMsgs]);

  const handleTrainSnapshot = useCallback(async () => {
    if (!trainWorker) return;
    await saveWorkerSnapshot(trainWorker, true);
  }, [trainWorker, saveWorkerSnapshot]);

  const title = useMemo(() => `Reusable Specialist Profiles (${items.length})`, [items.length]);
  const dockerImageSelectOptions = useMemo(() => {
    const current = String(editingWorker?.docker_image_id || '').trim();
    const rows = [...dockerImages];
    if (current && !rows.some((row) => row.tag === current)) {
      rows.unshift({ tag: current, priority: 9 });
    }
    return rows.map((row) => ({
      value: row.tag,
      label: row.tag,
      title: row.image_id ? `${row.tag} (${row.image_id})` : row.tag,
    }));
  }, [dockerImages, editingWorker?.docker_image_id]);
  const sortedItems = useMemo(() => sortSavedWorkers(items), [items]);
  const summary = useMemo(() => {
    const total = sortedItems.length;
    const snapshots = sortedItems.filter((item) => item.has_snapshot).length;
    const packages = sortedItems.reduce((acc, item) => acc + item.packages_count, 0);
    const memoryEntries = sortedItems.reduce((acc, item) => acc + (item.experience_pack_entries_count || 0), 0);
    const skills = sortedItems.reduce((acc, item) => acc + getWorkerSkillTotal(item), 0);
    return { total, snapshots, packages, memoryEntries, skills };
  }, [sortedItems]);

  const skillManagementPanel = editingWorker ? (
    <section className="specialist-skills-panel">
      <div className="specialist-skills-header">
        <Typography.Text type="secondary">
          View, edit, create or download Skills here. Skill changes are saved immediately; built-in Skills are read-only.
        </Typography.Text>
        <Button data-bio-help="hub.refreshSkills" icon={<ReloadOutlined />} onClick={() => refreshWorkerSkills(editingWorker)}
          disabled={skillsLoading || skillCardsLoading}>Refresh</Button>
      </div>
          <Tabs
            defaultActiveKey="existing"
            items={[
              {
                key: 'existing',
                help: 'hub.existingSkills',
                label: workerSkills[editingWorker.id] ? `Existing (${workerSkills[editingWorker.id].length})` : 'Existing',
                children: (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                    <SpecialistSkillsList
                      skills={workerSkills[editingWorker.id] || []}
                      loading={skillsLoading}
                      deletingSkillId={deletingSkillKey?.startsWith(editingWorker.id + ':') ? deletingSkillKey.slice(String(editingWorker.id).length + 1) : null}
                      onEdit={(skill) => openEditWorkerSkill(editingWorker, skill)}
                      onDelete={(skill) => handleDeleteWorkerSkill(editingWorker.id, skill.id)}
                    />

<Card size="small" title="Skill Drafts">
              {skillCardsLoading ? (
                <div className="worker-center-loading"><Spin /></div>
              ) : (workerSkillCards[editingWorker.id] || []).length === 0 ? (
                <Empty description="No skill drafts yet" />
              ) : (
                <div className="worker-skill-list">
                  {(workerSkillCards[editingWorker.id] || []).map((card) => (
                    <Card
                      key={card.id}
                      size="small"
                      className="worker-skill-card"
                      title={
                        <div className="worker-skill-title">
                          <span>{card.title}</span>
                          <Space size={6} wrap>
                            <Tag color={card.skill_type === 'plot' ? 'purple' : card.skill_type === 'report' ? 'green' : 'blue'}>{card.skill_type}</Tag>
                            <Tag>{card.status || 'draft'}</Tag>
                            {card.maturity ? <Tag color="gold">{card.maturity}</Tag> : null}
                          </Space>
                        </div>
                      }
                      extra={
                        <Button
                          data-bio-help="hub.activateSkill"
                          size="small"
                          onClick={() => handlePromoteSkillCard(editingWorker.id, card.id)}
                          loading={promotingSkillCardKey === `${editingWorker.id}:${card.id}`}
                        >
                          Activate
                        </Button>
                      }
                    >
                      <Typography.Paragraph style={{ marginBottom: 8 }}>{card.summary || '-'}</Typography.Paragraph>
                      <div className="worker-card-line"><span className="label">Source</span><span className="value">{card.source_kind || '-'} {card.source_ref || ''}</span></div>
                      <div className="worker-card-line"><span className="label">Environment</span><span className="value mono">{jsonObjectToText(card.environment) || '-'}</span></div>
                      <div className="worker-card-block">
                        <span className="label">Steps</span>
                        <Typography.Paragraph ellipsis={{ rows: 5, expandable: true, symbol: 'more' }} style={{ marginBottom: 0 }}>
                          {(card.steps || []).map((step, idx) => `${idx + 1}. ${step}`).join('\n') || '-'}
                        </Typography.Paragraph>
                      </div>
                      <div className="worker-card-block">
                        <span className="label">Packages</span>
                        <Typography.Paragraph style={{ marginBottom: 0 }}>{(card.recommended_packages || []).join(', ') || '-'}</Typography.Paragraph>
                      </div>
                      <div className="worker-card-block">
                        <span className="label">Outputs</span>
                        <Typography.Paragraph ellipsis={{ rows: 2, expandable: true, symbol: 'more' }} style={{ marginBottom: 0 }}>
                          {(card.outputs || []).join('\n') || '-'}
                        </Typography.Paragraph>
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </Card>
                  </div>
                ),
              },
              {
                key: 'create',
                help: 'hub.createSkill',
                label: 'Create',
                children: (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
<Card size="small" title="Create Skill Draft (Manual)">
              <Form form={skillCardForm} layout="vertical" initialValues={{ skill_type: 'analysis', status: 'draft' }}>
                <Form.Item label="Title" name="title" rules={[{ required: true, message: 'Title is required' }]}>
                  <Input placeholder="scRNA-seq QC workflow / Missingness plot recipe" />
                </Form.Item>
                <Form.Item label="Type" name="skill_type">
                  <Input placeholder="analysis / plot / report" />
                </Form.Item>
                <Form.Item label="Summary" name="summary">
                  <Input.TextArea rows={2} />
                </Form.Item>
                <Form.Item label="Steps (one per line)" name="steps">
                  <Input.TextArea rows={4} />
                </Form.Item>
                <Form.Item label="Recommended packages (comma or newline separated)" name="recommended_packages">
                  <Input.TextArea rows={2} />
                </Form.Item>
                <Form.Item label="Code Template" name="code_template">
                  <Input.TextArea rows={5} />
                </Form.Item>
                <Form.Item label="Outputs (one per line)" name="outputs">
                  <Input.TextArea rows={2} />
                </Form.Item>
                <Form.Item label="Judgment Logic / Red Flags" name="judgment_markdown">
                  <Input.TextArea rows={4} placeholder="How to choose thresholds, when to stop, red flags to report..." />
                </Form.Item>
                <Form.Item label="Maturity" name="maturity" initialValue="draft">
                  <Input placeholder="draft / validated / deprecated" />
                </Form.Item>
                <Form.Item label="Triggers JSON" name="triggers">
                  <Input.TextArea rows={3} placeholder='{"data_types":["AnnData"],"questions":["single-cell QC"]}' />
                </Form.Item>
                <Form.Item label="Environment JSON" name="environment">
                  <Input.TextArea rows={3} placeholder='{"conda_env":"scanpy-1.10","docker_image":"project-os/scanpy:1.10"}' />
                </Form.Item>
                <Form.Item label="Input Contract JSON" name="input_contract">
                  <Input.TextArea rows={3} placeholder='{"objects":[{"name":"adata","format":"AnnData"}]}' />
                </Form.Item>
                <Form.Item label="Output Contract JSON" name="output_contract">
                  <Input.TextArea rows={3} placeholder='{"files":[{"path":"qc_report.html","kind":"report"}]}' />
                </Form.Item>
                <Form.Item label="Pitfalls / Checks (one per line)" name="pitfalls">
                  <Input.TextArea rows={2} />
                </Form.Item>
                <Button data-bio-help="hub.draftSkill" type="primary" onClick={handleCreateSkillCard} loading={creatingSkillCard}>Create Draft</Button>
              </Form>
            </Card>
                  </div>
                ),
              },
              {
                key: 'download',
                help: 'hub.downloadSkill',
                label: 'Download',
                children: (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
<Card size="small" title="Download Skill from ClawHub">
              <Space direction="vertical" style={{ width: '100%' }}>
                <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
                  Paste a ClawHub link, install command, prompt, owner/skill, or slug. Example: https://clawhub.ai/pskoett/self-improving-agent
                </Typography.Paragraph>
                <Input.TextArea
                  data-bio-help="hub.skillSource"
                  rows={3}
                  value={clawHubSkillInput}
                  onChange={(e) => setClawHubSkillInput(e.target.value)}
                  placeholder="https://clawhub.ai/pskoett/self-improving-agent or openclaw skills install self-improving-agent"
                />
                <Space wrap>
                  <Input
                    data-bio-help="hub.skillVersion"
                    style={{ width: 140 }}
                    value={clawHubSkillTag}
                    onChange={(e) => setClawHubSkillTag(e.target.value)}
                    placeholder="tag"
                  />
                  <Button
                    data-bio-help="hub.importSkill"
                    type="primary"
                    loading={importingClawHubSkill}
                    disabled={!clawHubSkillInput.trim()}
                    onClick={handleImportClawHubWorkerSkill}
                  >
                    Download / Import Skill
                  </Button>
                </Space>
              </Space>
            </Card>
                  </div>
                ),
              },
            ].map(({ key, label, help, children }) => ({
              key, label: <span data-bio-help={help}>{label}</span>, children,
            }))}
          />
    </section>
  ) : <Typography.Text type="secondary">Create the Specialist profile first, then manage its Skills here.</Typography.Text>;

  return (
    <div className="worker-center-container">
      <div className="worker-center-header">
        <div>
          <Typography.Title level={3} style={{ margin: 0 }}>
            <SaveOutlined /> {heading}
          </Typography.Title>
          {showOverview && <Typography.Text type="secondary">{title}</Typography.Text>}
        </div>
        <Space wrap>
          {!showOverview && <PageTour id="manage" />}
          <Input.Search
            data-bio-help="hub.search"
            allowClear
            placeholder="Search by Specialist name/type/environment..."
            style={{ width: 'min(320px, 75vw)' }}
            enterButton="Search"
            value={query}
            onChange={(e) => {
              const nextValue = e.target.value;
              setQuery(nextValue);
              if (!String(nextValue || '').trim()) {
                fetchSavedWorkers('');
              }
            }}
            onSearch={(value) => fetchSavedWorkers(value)}
          />
          <Button data-bio-help="hub.new" type="primary" icon={<RobotOutlined />} onClick={openCreateWorker} disabled={loading}>
            New Specialist
          </Button>
          <Button data-bio-help="hub.refresh" icon={<ReloadOutlined />} onClick={() => fetchSavedWorkers(query)} disabled={loading}>
            Refresh
          </Button>
        </Space>
      </div>

      {showOverview && <div className="worker-center-summary-grid">
        <Card size="small" className="worker-center-summary-card">
          <div className="summary-label">Specialists</div>
          <div className="summary-value">{summary.total}</div>
        </Card>
        <Card size="small" className="worker-center-summary-card">
          <div className="summary-label">Snapshots</div>
          <div className="summary-value">{summary.snapshots}</div>
        </Card>
        <Card size="small" className="worker-center-summary-card">
          <div className="summary-label">Packages</div>
          <div className="summary-value">{summary.packages}</div>
        </Card>
        <Card size="small" className="worker-center-summary-card">
          <div className="summary-label">MEMORY.md Notes</div>
          <div className="summary-value">{summary.memoryEntries}</div>
        </Card>
        <Card size="small" className="worker-center-summary-card">
          <div className="summary-label">Skills</div>
          <div className="summary-value">{summary.skills}</div>
        </Card>
      </div>}

      <div className="worker-center-body">
        {loading ? (
          <div className="worker-center-loading">
            <Spin size="large" />
          </div>
        ) : sortedItems.length === 0 ? (
          <Empty description={query.trim() ? `No Specialists matched "${query.trim()}"` : 'No Specialist profiles yet'} />
        ) : (
          <div className="worker-card-grid">
            {sortedItems.map((item) => {
              const snapshotTag = getSnapshotTag(item);
              const isSavingSnapshot = savingSnapshotWorkerId === item.id;
              const needsSnapshotSave = snapshotDirtyWorkerIds.has(item.id);
              const profileUpdateNotice = profileUpdateMap[item.id];
              const profileUpdateDescriptions = profileUpdateNotice
                ? describeProfileUpdate(profileUpdateNotice)
                : [];
              return (
              <Card
                key={item.id}
                className="worker-card"
                title={
                  <Space align="start">
                    <RobotOutlined />
                    <div className="worker-card-title-block">
                      <span className="worker-card-title-text" title={item.worker_name || `Specialist ${item.id}`}>
                        {item.worker_name || `Specialist ${item.id}`}
                      </span>
                      <span className="worker-card-subtitle">
                        #{item.id} · Created {formatDateTime(item.created_at)}
                      </span>
                    </div>
                  </Space>
                }
                extra={<Tag color="blue">{item.worker_type || 'unknown'}</Tag>}
              >
                <Space wrap style={{ marginBottom: 10 }}>
                  <Tag data-bio-help="hub.snapshotState" color={snapshotTag.color}>
                    <CloudServerOutlined /> {snapshotTag.text}
                  </Tag>
                  {item.is_saved ? <Tag color="processing">Saved</Tag> : <Tag>Not Saved</Tag>}
                </Space>

                {needsSnapshotSave && !isSavingSnapshot ? (
                  <Alert
                    type="warning"
                    showIcon
                    style={{ marginBottom: 10 }}
                    message="Environment changed — Save to persist new packages."
                  />
                ) : null}

                {profileUpdateNotice ? (
                  <Alert
                    type="success"
                    showIcon
                    closable
                    onClose={() => setProfileUpdateMap((prev) => {
                      const next = { ...prev };
                      delete next[item.id];
                      return next;
                    })}
                    style={{ marginBottom: 10 }}
                    message="Profile updated — saved automatically."
                    description={profileUpdateDescriptions.join(' · ') || 'Specialist Profile files were updated.'}
                  />
                ) : null}

                {isSavingSnapshot ? (
                  <div className="worker-card-progress">
                    <Spin size="small" />
                    <span>Saving environment snapshot… this can take a while for large Specialist containers.</span>
                  </div>
                ) : null}

                <div className="worker-card-line">
                  <span className="label">Snapshot saved</span>
                  <span className="value">{formatDateTime(item.snapshot_saved_at || item.updated_at)}</span>
                </div>


                <div className="worker-card-block">
                  <span className="label" data-bio-help="hub.persona">SOUL.md Persona</span>
                  <Typography.Paragraph
                    ellipsis={{ rows: 3, expandable: true, symbol: 'more' }}
                    style={{ marginBottom: 0 }}
                  >
                    {item.persona_prompt || '-'}
                  </Typography.Paragraph>
                </div>

                <div className="worker-card-actions">
                  <Button data-bio-help="hub.manage" icon={<ExperimentOutlined />} onClick={() => openTrainDrawer(item)} disabled={isSavingSnapshot} style={{ color: '#7c3aed', borderColor: '#7c3aed' }}>
                    Manage
                  </Button>
                  <Button data-bio-help="hub.edit" icon={<EditOutlined />} onClick={() => openEditWorker(item)} disabled={isSavingSnapshot}>
                    Edit
                  </Button>
                  <Button
                    data-bio-help="hub.snapshot"
                    icon={<HddOutlined />}
                    onClick={() => saveWorkerSnapshot(item)}
                    loading={isSavingSnapshot}
                    disabled={isSavingSnapshot}
                    type={needsSnapshotSave ? 'primary' : 'default'}
                    danger={needsSnapshotSave}
                  >
                    Save
                  </Button>
                  <Popconfirm
                    title="Delete this Specialist profile?"
                    description="This removes the compatibility record, local snapshot image, and recipe files. Project instances must be reviewed separately."
                    okText="Delete"
                    cancelText="Cancel"
                    onConfirm={() => handleDeleteWorker(item.id)}
                  >
                    <Button data-bio-help="hub.delete" danger icon={<DeleteOutlined />} loading={deletingWorkerId === item.id} disabled={loading || isSavingSnapshot}>
                      Delete
                    </Button>
                  </Popconfirm>
                </div>
              </Card>
              );
            })}
          </div>
        )}
      </div>

      <Drawer
        title={creatingWorker ? 'New Specialist Profile' : (editingWorker ? `Edit Specialist · ${editingWorker.worker_name || `Specialist ${editingWorker.id}`}` : 'Edit Specialist')}
        placement="right"
        width={960}
        open={creatingWorker || !!editingWorker}
        onClose={() => { if (!workerEditSaving) closeWorkerEditor(); }}
        closable={!workerEditSaving}
        maskClosable={!workerEditSaving}
        destroyOnClose
        extra={
          <Space>
            <Button data-bio-help="hub.closeEditor" onClick={closeWorkerEditor} disabled={workerEditSaving}>
              Cancel
            </Button>
            <Button data-bio-help={creatingWorker ? 'hub.create' : 'hub.saveProfile'} type="primary" icon={<SaveOutlined />} loading={workerEditSaving} onClick={handleSaveWorker}>
              {creatingWorker ? 'Create' : 'Save'}
            </Button>
          </Space>
        }
      >
        <Form form={workerForm} layout="vertical" component="div">
          <Tabs
            items={[
              ...(editingWorker ? [{
                key: 'workspace',
                label: <span data-bio-help="hub.workspace">Workspace</span>,
                children: (
                  <SpecialistWorkspaceEditor
                    apiBaseUrl={API_BASE_URL}
                    workerId={editingWorker.id}
                  />
                ),
              }] : []),
              {
                key: 'basic',
                label: <span data-bio-help="hub.identity">Identity / SOUL.md</span>,
                forceRender: true,
                children: (
                  <>
                    <Form.Item
                      label="Specialist Name"
                      name="worker_name"
                      rules={[{ required: true, message: 'Specialist name is required' }]}
                    >
                      <Input data-bio-help="hub.name" placeholder="Python QC Analyst" />
                    </Form.Item>
                    <Form.Item
                      label="Specialist Type"
                      name="worker_type"
                      rules={[{ required: true, message: 'Specialist type is required' }]}
                    >
                      <Input data-bio-help="hub.type" placeholder="python_qc_worker" />
                    </Form.Item>
                    <Form.Item label="Existing Docker Image Tag (advanced)" name="docker_image_id">
                      <Select
                        data-bio-help="hub.image"
                        allowClear
                        showSearch
                        loading={dockerImagesLoading}
                        options={dockerImageSelectOptions}
                        optionFilterProp="label"
                        placeholder="Leave empty to use biolab-base:latest, or select an existing image"
                        notFoundContent={dockerImagesLoading ? <Spin size="small" /> : 'No local Docker images found'}
                        dropdownRender={(menu) => (
                          <>
                            {menu}
                            <div style={{ padding: 8, borderTop: '1px solid #f0f0f0' }}>
                              <Button size="small" icon={<ReloadOutlined />} onClick={fetchDockerImages} loading={dockerImagesLoading}>
                                Refresh image list
                              </Button>
                            </div>
                          </>
                        )}
                      />
                    </Form.Item>
                    <Typography.Text type="secondary">
                      Optional advanced override. Empty means use <code>biolab-base:latest</code> until the card's Save action creates an environment snapshot.
                    </Typography.Text>
                    <Form.Item label="Saved" name="is_saved" valuePropName="checked" style={{ marginTop: 16 }}>
                      <Switch data-bio-help="hub.saved" />
                    </Form.Item>
                    <Form.Item label="SOUL.md / Persona" name="persona_prompt">
                      <Input.TextArea data-bio-help="hub.persona" rows={12} placeholder="Describe this Specialist's role, preferred libraries, working style, constraints, and acceptance criteria." />
                    </Form.Item>
                  </>
                ),
              },
              {
                key: 'tool-notes',
                label: <span data-bio-help="hub.tools">TOOLS.md</span>,
                children: (
                  <>
                    <Form.Item label="TOOLS.md" name="tool_notes">
                      <Input.TextArea
                        data-bio-help="hub.tools"
                        rows={14}
                        disabled={workerEditSaving || editDocumentStatus.tool_notes !== 'ready'}
                        placeholder={editDocumentStatus.tool_notes === 'loading' ? 'Loading TOOLS.md…' : 'Verified environment facts: installed tools, package versions, paths and runtime limitations.'}
                      />
                    </Form.Item>
                    {editDocumentStatus.tool_notes === 'error' && <Alert type="warning" message="TOOLS.md could not be loaded. Reopen the editor to retry; existing content will not be overwritten." />}
                    <Typography.Text type="secondary">
                      Records verified environment facts. Save updates this Specialist's TOOLS.md directly; it does not rebuild its image or modify existing project instances.
                    </Typography.Text>
                  </>
                ),
              },
              {
                key: 'experience',
                label: <span data-bio-help="hub.memory">MEMORY.md</span>,
                children: (
                  <Form.Item label="MEMORY.md" name="experience_pack">
                    <Input.TextArea data-bio-help="hub.memory" rows={18} disabled={workerEditSaving || editDocumentStatus.experience_pack !== 'ready'}
                      placeholder={editDocumentStatus.experience_pack === 'error' ? 'MEMORY.md could not be loaded. Reopen the editor to retry.' : editDocumentStatus.experience_pack === 'loading' ? 'Loading MEMORY.md…' : 'Specialist MEMORY.md / governed long-term notes.'} />
                  </Form.Item>
                ),
              },
              {
                key: 'registries',
                label: <span data-bio-help="hub.skills">Skills</span>,
                children: skillManagementPanel,
              },
            ]}
          />
        </Form>
      </Drawer>

      {/* ── Train Chat Drawer ────────────────────────────────────────────── */}
      <Drawer
        title={
          <Space>
            <ExperimentOutlined style={{ color: '#8b5cf6' }} />
            <span>Manage Specialist · {trainWorker?.worker_name || 'Specialist'}</span>
          </Space>
        }
        placement="right"
        width={500}
        open={!!trainWorker}
        onClose={() => setTrainWorker(null)}
        destroyOnClose={false}
        extra={
          <Space size={8}>
            <Popconfirm
              title="Start a new package session?"
              description="This clears this Specialist's package-assistant history. It does not delete files, packages, environment snapshots, skills, or MEMORY.md."
              okText="New Session"
              cancelText="Cancel"
              onConfirm={handleTrainAgentReset}
              disabled={!trainWorker || trainHasRunningJob || trainAgentSessionLoading}
            >
              <Tooltip title={trainHasRunningJob ? 'Stop the running job before starting a new session' : 'Clear chat history and start a fresh Specialist package session'}>
                <Button
                  icon={<ReloadOutlined />}
                  size="small"
                  disabled={!trainWorker || trainHasRunningJob}
                  loading={trainAgentSessionLoading}
                >
                  New Session
                </Button>
              </Tooltip>
            </Popconfirm>
            <Tooltip title="Interrupt the current package assistant reply or running command">
              <Button
                danger
                icon={<StopOutlined />}
                size="small"
                onClick={handleTrainStop}
                disabled={!trainWorker || (!trainHasRunningJob && !trainStopping)}
                loading={trainStopping}
              >
                Stop
              </Button>
            </Tooltip>
            <Button data-bio-help="hub.snapshot" icon={<HddOutlined />} size="small" onClick={handleTrainSnapshot} disabled={!trainWorker}>
              Save Snapshot
            </Button>
          </Space>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12, flexShrink: 0 }}
            message="Specialist Management Session"
            description="Install or inspect packages, run environment commands, and manage AGENTS.md, SOUL.md, TOOLS.md, MEMORY.md, and Skills. This session maintains the Specialist itself and does not create project task cards."
          />
          {trainWorker && profileUpdateMap[trainWorker.id] ? (
            <Alert
              type="success"
              showIcon
              closable
              onClose={() => setProfileUpdateMap((prev) => {
                const next = { ...prev };
                delete next[trainWorker.id];
                return next;
              })}
              style={{ marginBottom: 12, flexShrink: 0 }}
              message="Profile updated — already saved"
              description={`${describeProfileUpdate(profileUpdateMap[trainWorker.id]).join(' · ') || 'Specialist Profile files were updated.'} Existing project instances can use Sync latest to receive this change.`}
            />
          ) : null}
          {trainWorker && snapshotDirtyWorkerIds.has(trainWorker.id) ? (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 12, flexShrink: 0 }}
              message="Environment changed — Save Snapshot to persist package changes."
            />
          ) : null}
          {/* Message list */}
          <div ref={trainScrollRef} onScroll={handleTrainScroll} style={{ flex: 1, overflowY: 'auto', paddingBottom: 12, minHeight: 0 }}>
            {!trainAutoFollow && trainHasRunningJob && (
              <div style={{ position: 'sticky', top: 0, zIndex: 2, display: 'flex', justifyContent: 'center', marginBottom: 8 }}>
                <Button size="small" onClick={resumeTrainAutoFollow}>Jump to latest</Button>
              </div>
            )}
            {trainMessages.map((msg, idx) => (
              <div key={idx} style={{ marginBottom: 14 }}>
                <div style={{
                  display: 'flex',
                  justifyContent: msg.role === 'user' ? 'flex-end' : 'flex-start',
                }}>
                  <div style={{
                    maxWidth: '85%',
                    background: msg.role === 'user' ? '#7c3aed' : '#f1f5f9',
                    color: msg.role === 'user' ? '#fff' : '#1e293b',
                    borderRadius: msg.role === 'user' ? '12px 12px 2px 12px' : '12px 12px 12px 2px',
                    padding: '8px 12px',
                    fontSize: 13,
                    lineHeight: 1.5,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                  }}>
                    {msg.content}
                    {Array.isArray(msg.attachments) && msg.attachments.length > 0 && trainWorker ? (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 7 }}>
                        {msg.attachments.map((attachment) => {
                          const url = `${API_BASE_URL}/api/worker/${trainWorker.id}/workspace/attachments/content?path=${encodeURIComponent(attachment.path)}`;
                          return (
                            <a
                              key={`${attachment.attachmentId}-${attachment.path}`}
                              href={url}
                              target="_blank"
                              rel="noreferrer"
                              title={attachment.mountedPath}
                              style={{
                                display: 'flex',
                                alignItems: 'center',
                                gap: 6,
                                minWidth: 0,
                                maxWidth: 230,
                                padding: '4px 6px',
                                borderRadius: 6,
                                background: msg.role === 'user' ? 'rgba(255,255,255,.16)' : '#fff',
                                color: 'inherit',
                                textDecoration: 'none',
                              }}
                            >
                              {attachment.kind === 'image' ? (
                                <img src={url} alt={attachment.name} style={{ width: 30, height: 30, borderRadius: 4, objectFit: 'cover' }} />
                              ) : <FileOutlined />}
                              <span style={{ minWidth: 0 }}>
                                <span style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontSize: 11, fontWeight: 600 }}>
                                  {attachment.name}
                                </span>
                                <span style={{ display: 'block', fontSize: 10, opacity: 0.72 }}>
                                  {formatAttachmentSize(attachment.sizeBytes)}
                                </span>
                              </span>
                            </a>
                          );
                        })}
                      </div>
                    ) : null}
                  </div>
                </div>
                {msg.role === 'assistant' && (
                  <TrainRuntimePanel snapshot={msg.runtimeSnapshot} command={msg.runtimeCommand} streaming={msg.isStreaming} output={msg.output} />
                )}
                {msg.role === 'assistant' && (
                  <TrainPlanTracePanel trace={msg.planTrace} text={msg.planTraceText} />
                )}
                {msg.role === 'assistant' && (
                  <TrainDiagnosticTracePanel trace={msg.diagnosticTrace} />
                )}
                {(msg.output || msg.isStreaming) && (
                  <div style={{
                    marginTop: 6,
                    background: '#0f172a',
                    borderRadius: 6,
                    padding: '8px 10px',
                    fontFamily: 'monospace',
                    fontSize: 11,
                    color: msg.success === false ? '#f87171' : '#86efac',
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-all',
                    maxHeight: 320,
                    overflowY: 'auto',
                  }}>
                    {msg.output || ''}
                    {msg.isStreaming && (
                      <span style={{ color: '#94a3b8', fontStyle: 'italic' }}>
                        {msg.output ? '' : 'Starting…'}<span style={{ animation: 'blink 1s step-end infinite' }}>▋</span>
                      </span>
                    )}
                  </div>
                )}
              </div>
            ))}
            {trainSending && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#94a3b8', fontSize: 12 }}>
                <Spin size="small" /> Working through request… progress appears above.
              </div>
            )}
            <div ref={trainLogEndRef} />
          </div>

          {/* Input row */}
          <div style={{ borderTop: '1px solid #e2e8f0', paddingTop: 10, flexShrink: 0 }}>
            {trainAttachments.length > 0 && trainWorker ? (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 7 }}>
                {trainAttachments.map((attachment) => (
                  <div
                    key={`${attachment.attachmentId}-${attachment.path}`}
                    title={attachment.mountedPath}
                    style={{ display: 'flex', alignItems: 'center', gap: 6, maxWidth: 250, padding: '4px 6px', border: '1px solid #dbe3ee', borderRadius: 6, background: '#f8fafc' }}
                  >
                    <FileOutlined style={{ color: '#64748b' }} />
                    <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontSize: 11 }}>
                      {attachment.name}
                    </span>
                    <Button type="text" size="small" icon={<CloseOutlined />} onClick={() => handleRemoveTrainAttachment(attachment.attachmentId)} />
                  </div>
                ))}
              </div>
            ) : null}
            <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end' }}>
              <Upload
                accept=".png,.jpg,.jpeg,.webp,.gif,.pdf,.docx,.csv,.tsv,.xlsx,.txt,.md,.json,.yaml,.yml"
                multiple
                showUploadList={false}
                beforeUpload={(file) => {
                  void handleTrainAttachmentUpload(file as File).catch((error) => {
                    message.error(error instanceof Error ? error.message : 'Attachment upload failed.');
                  });
                  return Upload.LIST_IGNORE;
                }}
                disabled={trainSending || trainAttachmentUploading || trainAttachments.length >= 8}
              >
                <Tooltip title="Attach to /workspace/media">
                  <Button icon={<PaperClipOutlined />} loading={trainAttachmentUploading} aria-label="Attach file" />
                </Tooltip>
              </Upload>
              <Input.TextArea
                data-bio-help="hub.chat"
                value={trainInput}
                onChange={(e) => setTrainInput(e.target.value)}
                placeholder={trainAgentSessionMode ? "Install a package, inspect the environment, or update AGENTS.md / TOOLS.md..." : "Install scanpy / Is Seurat installed? / Update TOOLS.md..."}
                autoSize={{ minRows: 1, maxRows: 4 }}
                disabled={trainSending}
                onPressEnter={(e) => {
                  if (!e.shiftKey && !trainAttachmentUploading) { e.preventDefault(); handleTrainSend(); }
                }}
                style={{ flex: 1, borderRadius: 8 }}
              />
              {trainHasRunningJob ? (
                <Button
                  data-bio-help="hub.stop"
                  danger
                  icon={<StopOutlined />}
                  onClick={handleTrainStop}
                  disabled={trainStopping}
                  loading={trainStopping}
                  style={{ alignSelf: 'flex-end' }}
                >
                  Stop
                </Button>
              ) : (
                <Button
                  data-bio-help="hub.send"
                  type="primary"
                  onClick={handleTrainSend}
                  disabled={trainSending || trainAttachmentUploading || (!trainInput.trim() && trainAttachments.length === 0)}
                  loading={trainSending}
                  style={{ background: '#7c3aed', borderColor: '#7c3aed', alignSelf: 'flex-end' }}
                >
                  Send
                </Button>
              )}
            </div>
            <div style={{ fontSize: 11, color: '#94a3b8', marginTop: 4 }}>
              Enter to send · Shift+Enter for newline · Profile/Skills save automatically · Package changes require <b>Save Snapshot</b>
            </div>
          </div>
        </div>
      </Drawer>

      <Drawer
        title={experiencePackDrawerWorker ? `MEMORY.md · ${experiencePackDrawerWorker.worker_name || `Specialist ${experiencePackDrawerWorker.id}`}` : 'MEMORY.md'}
        placement="right"
        width={760}
        open={!!experiencePackDrawerWorker}
        onClose={() => setExperiencePackDrawerWorker(null)}
        extra={experiencePackDrawerWorker ? (
          <Space>
            <Button onClick={() => fetchExperiencePack(experiencePackDrawerWorker.id)} disabled={experiencePackLoading || experiencePackSaving}>Refresh</Button>
            <Button type="primary" onClick={handleSaveExperiencePack} loading={experiencePackSaving}>Save</Button>
          </Space>
        ) : null}
      >
        {!experiencePackDrawerWorker ? null : experiencePackLoading ? (
          <div className="worker-center-loading"><Spin /></div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <Typography.Text type="secondary">
              MEMORY.md · Governed long-term notes for this Specialist. Use it for project learnings, mistakes, fixes, and judgment; Observer evidence remains the source of truth.
            </Typography.Text>
            <Input.TextArea
              value={experiencePackMap[experiencePackDrawerWorker.id]?.content || ''}
              onChange={(e) => {
                const content = e.target.value;
                const wid = experiencePackDrawerWorker.id;
                setExperiencePackMap((prev) => ({
                  ...prev,
                  [wid]: { filename: prev[wid]?.filename || 'MEMORY.md', content },
                }));
              }}
              rows={18}
              style={{ fontFamily: 'monospace', fontSize: 12 }}
            />
            <Card size="small" title="Append New Experience Note">
              <Space direction="vertical" style={{ width: '100%' }}>
                <Input
                  value={experiencePackAppendTitle}
                  onChange={(e) => setExperiencePackAppendTitle(e.target.value)}
                  placeholder="Title, e.g. 10X loading pitfall"
                />
                <Input.TextArea
                  value={experiencePackAppendBody}
                  onChange={(e) => setExperiencePackAppendBody(e.target.value)}
                  rows={4}
                  placeholder="What did this Specialist learn? What should it do differently next time?"
                />
                <Button onClick={handleAppendExperiencePack} loading={experiencePackSaving}>Append Note</Button>
              </Space>
            </Card>
          </div>
        )}
      </Drawer>


      <Drawer
        title={editingSkill ? `Edit Skill · ${editingSkill.display_name || editingSkill.id}` : 'Edit Skill'}
        placement="right"
        width={720}
        open={editSkillOpen}
        onClose={() => {
          setEditSkillOpen(false);
          setEditingSkill(null);
          setEditingSkillWorker(null);
          skillForm.resetFields();
        }}
        extra={
          <Space>
            <Button
              onClick={() => {
                setEditSkillOpen(false);
                setEditingSkill(null);
                setEditingSkillWorker(null);
                skillForm.resetFields();
              }}
            >
              Cancel
            </Button>
            <Button
              data-bio-help="hub.saveSkill"
              type="primary"
              onClick={handleUpdateWorkerSkill}
              loading={editingSkillKey === (editingSkillWorker && editingSkill ? `${editingSkillWorker.id}:${editingSkill.id}` : null)}
            >
              Save
            </Button>
          </Space>
        }
      >
        <Form form={skillForm} layout="vertical">
          <Form.Item label="Display Name" name="display_name" rules={[{ required: true, message: 'Required.' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="Description" name="description">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item label="Category" name="category">
            <Input />
          </Form.Item>
          <Form.Item label="Maturity" name="maturity">
            <Input placeholder="draft / validated / deprecated" />
          </Form.Item>
          <Form.Item label="Triggers JSON" name="triggers">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item label="Environment JSON" name="environment">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item label="Input Contract JSON" name="input_contract">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item label="Output Contract JSON" name="output_contract">
            <Input.TextArea rows={3} />
          </Form.Item>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 16 }}>
            <Form.Item label="Enabled" name="enabled" valuePropName="checked">
              <Switch data-bio-help="hub.enableSkill" />
            </Form.Item>
            <Form.Item label="Visible To Specialist" name="visible_to_worker" valuePropName="checked">
              <Switch data-bio-help="hub.showSkill" />
            </Form.Item>
          </div>
          <Form.Item label="Prompt Markdown" name="prompt_markdown">
            <Input.TextArea data-bio-help="hub.skillInstructions" rows={12} />
          </Form.Item>
          <Form.Item label="Examples Markdown" name="examples_markdown">
            <Input.TextArea rows={8} />
          </Form.Item>
        </Form>
      </Drawer>
    </div>
  );
};

export default WorkerCenter;
