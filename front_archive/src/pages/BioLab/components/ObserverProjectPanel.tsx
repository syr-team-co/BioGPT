import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Empty,
  Input,
  Modal,
  Progress,
  Space,
  Spin,
  Statistic,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  FileOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  WarningOutlined,
} from '@ant-design/icons';

interface ObserverProjectState {
  project_id?: string;
  revision?: number;
  status?: string;
  objective?: string | null;
  objective_status?: string;
  active_task_ids?: string[];
  next_action_task_ids?: string[];
  task_status_counts?: Record<string, number>;
  progress?: {
    total?: number;
    completed?: number;
    failed?: number;
    blocked?: number;
    running?: number;
    percent?: number;
  };
}

interface ObserverDiagnostics {
  status?: 'healthy' | 'degraded';
  checked_at?: string;
  recoverable?: boolean;
  ledger?: {
    valid?: boolean;
    valid_events?: number;
    invalid_lines?: Array<{ line?: number; error?: string }>;
    missing_sequences?: number[];
    duplicate_sequences?: number[];
  };
  projection?: {
    state_revision?: number;
    ledger_revision?: number;
    consistent?: boolean;
    repair_recommended?: boolean;
  };
  ingress_coverage?: Record<string, boolean>;
}

interface ObserverRecoveryDrill {
  status?: 'passed' | 'repair_available' | 'repaired' | 'blocked';
  recoverable?: boolean;
  repaired?: boolean;
  projection_matches?: boolean;
  replayed_revision?: number;
  after?: ObserverDiagnostics;
}

interface ObserverTask {
  task_id: string;
  title?: string;
  objective?: string;
  instruction?: string;
  status?: string;
  task_version?: number;
  confirmation_status?: string;
  specialist_instance_id?: string | null;
  execution_session_id?: string | null;
  dispatch_id?: string | null;
  output_files?: string[];
  error?: string | null;
  updated_at?: string | null;
}

interface ObserverArtifact {
  artifact_id: string;
  path: string;
  task_id?: string | null;
  exists?: boolean;
  size_bytes?: number | null;
  updated_at?: string | null;
}

interface ObserverDecision {
  decision_id: string;
  decision_type?: string;
  summary?: string;
  rationale?: string | null;
  actor_id?: string;
  task_id?: string | null;
  recorded_at?: string | null;
}

interface RecoveryAction {
  action?: string;
  label?: string;
  reason?: string;
  task_id?: string | null;
  execution_session_id?: string | null;
  task_version?: number | null;
}

interface ProjectDigestEvidence {
  source?: string;
  subject_type?: string;
  subject_id?: string;
  field?: string;
  value?: any;
  event_id?: string | null;
  event_sequence?: number | null;
  observed_at?: string | null;
}

interface ProjectDigestRisk {
  risk_id?: string;
  code?: string;
  category?: string;
  severity?: string;
  blocking?: boolean;
  status?: string;
  evidence_fingerprint?: string;
  notification_suppressed?: boolean;
  title?: string;
  summary?: string;
  subject?: { type?: string; id?: string };
  evidence?: ProjectDigestEvidence[];
  review?: {
    review_version?: number;
    status?: string;
    recorded_status?: string;
    actor_id?: string | null;
    reason?: string | null;
    snoozed_until?: string | null;
    updated_at?: string | null;
    status_reason?: string | null;
    health_signal_active?: boolean;
  };
  escalations?: Array<{
    escalation_id?: string;
    escalation_version?: number;
    status?: string;
    priority?: string;
    assigned_to?: string;
    reason?: string;
    created_at?: string;
    updated_at?: string;
  }>;
  recommendation?: {
    action?: string;
    label?: string;
    reason?: string;
    requires_user_confirmation?: boolean;
    automatic_dispatch?: boolean;
  };
}

interface ObserverProjectDigest {
  schema?: string;
  digest_id?: string;
  observer_revision?: number;
  summary?: string;
  generation?: {
    method?: string;
    policy_version?: string;
    read_only?: boolean;
    automatic_dispatch?: boolean;
  };
  health?: {
    status?: string;
    recovery_readiness?: string;
    risk_count?: number;
    blocker_count?: number;
    severity_counts?: Record<string, number>;
  };
  risks?: ProjectDigestRisk[];
  blockers?: ProjectDigestRisk[];
  recommended_actions?: Array<{
    action?: string;
    label?: string;
    reason?: string;
    source_risk_id?: string;
    subject?: { type?: string; id?: string };
    requires_user_confirmation?: boolean;
    automatic_dispatch?: boolean;
  }>;
  governance?: {
    schema?: string;
    health_counts_include_all_active_signals?: boolean;
    review_actions_are_non_executing?: boolean;
    automatic_dispatch?: boolean;
    review_counts?: Record<string, number>;
    open_escalation_count?: number;
    resolved_count?: number;
    resolved_risks?: Array<{
      risk_id?: string;
      status?: string;
      resolution_source?: string;
      reason?: string | null;
    }>;
  };
}

interface RiskActionDialogState {
  action: 'snooze' | 'resolve' | 'escalate' | 'close_escalation';
  risk: ProjectDigestRisk;
  escalation?: {
    escalation_id?: string;
    escalation_version?: number;
    assigned_to?: string;
  };
}

interface ObserverResumePack {
  pack_id?: string;
  observer_revision?: number;
  task_status_counts?: Record<string, number>;
  tasks?: ObserverTask[];
  decisions?: ObserverDecision[];
  artifacts?: ObserverArtifact[];
  specialists?: Array<Record<string, any>>;
  runtimes?: RuntimeRecord[];
  bindings?: Array<Record<string, any>>;
  execution_sessions?: Array<Record<string, any>>;
  recovery?: {
    state?: string;
    can_resume_without_chat_history?: boolean;
    recommended_action?: RecoveryAction;
    actions?: RecoveryAction[];
    warnings?: Array<{
      code?: string;
      message?: string;
      items?: string[];
    }>;
  };
  project_digest?: ObserverProjectDigest;
}

interface SessionProjectRecovery {
  recovery_id?: string;
  project_id?: string;
  project_path?: string;
  observer_revision?: number;
  prepared_from_pack_id?: string;
  status?: string;
  summary?: string;
  requires_full_chat_history?: boolean;
  project_digest?: ObserverProjectDigest;
  recommended_action?: RecoveryAction;
  selected_task?: ObserverTask | null;
  execution_session?: Record<string, any> | null;
  checkpoint?: {
    observer_revision?: number;
    task_id?: string | null;
    task_version?: number | null;
    execution_session_id?: string | null;
    execution_checkpoint_id?: string | null;
    execution_checkpoint_path?: string | null;
  };
  session?: LogicalSession | null;
  session_checkpoint?: {
    checkpoint_id?: string;
    session_version?: number;
    kind?: string;
    created_at?: string;
  } | null;
  authorization?: {
    authorization_id?: string;
    status?: string;
    can_confirm?: boolean;
    intended_action?: string;
    blocking_reasons?: Array<{
      code?: string;
      message?: string;
    }>;
    expected?: {
      recovery_id?: string;
      pack_id?: string;
      observer_revision?: number;
      task_id?: string | null;
      task_version?: number | null;
      binding_id?: string | null;
      binding_version?: number | null;
      specialist_instance_id?: string | null;
      execution_session_id?: string | null;
      execution_checkpoint_id?: string | null;
      session_id?: string | null;
      session_version?: number | null;
      session_checkpoint_id?: string | null;
    };
    binding_snapshot?: Record<string, any> | null;
    idempotency_key_suggestion?: string;
  };
  continuation_context?: {
    project?: {
      objective?: string | null;
      constraints?: string[];
    };
  };
  resume_pack?: ObserverResumePack;
}

interface ProjectRecoveryDispatch {
  status?: string;
  recovery_id?: string;
  authorization_id?: string;
  dispatch_id?: string;
  task_id?: string;
  intended_action?: string;
  reused_authorization?: boolean;
  reused_dispatch?: boolean;
  gateway_session_id?: string | null;
  binding_snapshot?: Record<string, any> | null;
  session?: LogicalSession | null;
}

interface LogicalSession {
  session_id?: string;
  session_type?: string;
  status?: string;
  session_version?: number;
  active_checkpoint_id?: string | null;
  runtime_generation?: number;
  runtime_handle?: {
    runtime_kind?: string;
    generation?: number;
    dispatch_id?: string | null;
    gateway_session_id?: string | null;
    execution_session_id?: string | null;
    state?: string;
    attached_at?: string;
  } | null;
  pending_recovery?: {
    recovery_id?: string;
    authorization_id?: string;
    checkpoint_id?: string;
    prepared_session_version?: number;
  } | null;
  updated_at?: string;
}

interface RuntimeRecord {
  runtime_id: string;
  runtime_kind?: string;
  backend?: string;
  status?: string;
  runtime_version?: number;
  generation?: number;
  session_id?: string;
  specialist_instance_id?: string;
  specialist_profile_id?: string;
  worker_id?: number | null;
  resource?: {
    container_id?: string | null;
    container_name?: string | null;
    native_status?: string | null;
    image_ref?: string | null;
  };
  health?: {
    status?: string;
    available?: boolean;
    native_status?: string;
  };
  session_sync_status?: string;
  last_error?: string | null;
  started_at?: string | null;
  stopped_at?: string | null;
  updated_at?: string | null;
}

export interface ObserverProjectPanelProps {
  projectPath: string;
  apiBaseUrl: string;
}

class ApiResponseError extends Error {
  status: number;

  data: any;

  constructor(message: string, status: number, data: any) {
    super(message);
    this.name = 'ApiResponseError';
    this.status = status;
    this.data = data;
  }
}

const parseResponse = async (response: Response): Promise<any> => {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || Number(payload?.code || response.status) >= 400) {
    throw new ApiResponseError(
      String(payload?.msg || `Request failed (${response.status})`),
      response.status,
      payload?.data,
    );
  }
  return payload;
};

const statusColor = (status?: string): string => {
  switch (String(status || '').toLowerCase()) {
    case 'succeeded': return 'green';
    case 'running': return 'processing';
    case 'starting': return 'blue';
    case 'degraded': return 'gold';
    case 'stopping': return 'gold';
    case 'stopped': return 'default';
    case 'orphaned': return 'volcano';
    case 'queued': return 'blue';
    case 'ready': return 'cyan';
    case 'awaiting_confirmation': return 'gold';
    case 'failed': return 'red';
    case 'blocked': return 'orange';
    case 'cancelled': return 'default';
    default: return 'default';
  }
};

const digestStatusColor = (status?: string): string => {
  switch (String(status || '').toLowerCase()) {
    case 'critical': return 'red';
    case 'blocked': return 'volcano';
    case 'attention': return 'gold';
    case 'complete': return 'green';
    case 'stable': return 'cyan';
    default: return 'default';
  }
};

const digestAlertType = (status?: string): 'success' | 'info' | 'warning' | 'error' => {
  switch (String(status || '').toLowerCase()) {
    case 'critical':
    case 'blocked': return 'error';
    case 'attention': return 'warning';
    case 'complete':
    case 'stable': return 'success';
    default: return 'info';
  }
};

const evidenceValue = (value: any): string => {
  if (value == null) return 'missing';
  if (Array.isArray(value)) return value.join(', ') || 'empty';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
};

const formatBytes = (value?: number | null): string => {
  const bytes = Number(value || 0);
  if (!bytes) return 'size unknown';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
};

const ObserverProjectPanel = ({ projectPath, apiBaseUrl }: ObserverProjectPanelProps) => {
  const [project, setProject] = useState<ObserverProjectState>({});
  const [tasks, setTasks] = useState<ObserverTask[]>([]);
  const [artifacts, setArtifacts] = useState<ObserverArtifact[]>([]);
  const [decisions, setDecisions] = useState<ObserverDecision[]>([]);
  const [runtimes, setRuntimes] = useState<RuntimeRecord[]>([]);
  const [resumePack, setResumePack] = useState<ObserverResumePack | null>(null);
  const [projectDigest, setProjectDigest] = useState<ObserverProjectDigest | null>(null);
  const [diagnostics, setDiagnostics] = useState<ObserverDiagnostics | null>(null);
  const [recoveryDrill, setRecoveryDrill] = useState<ObserverRecoveryDrill | null>(null);
  const [sessionRecovery, setSessionRecovery] = useState<SessionProjectRecovery | null>(null);
  const [logicalSession, setLogicalSession] = useState<LogicalSession | null>(null);
  const [recoveryDispatch, setRecoveryDispatch] = useState<ProjectRecoveryDispatch | null>(null);
  const [confirmationOpen, setConfirmationOpen] = useState(false);
  const [riskActionDialog, setRiskActionDialog] = useState<RiskActionDialogState | null>(null);
  const [riskActionReason, setRiskActionReason] = useState('');
  const [riskActionLoading, setRiskActionLoading] = useState('');
  const [streamStatus, setStreamStatus] = useState<'connecting' | 'live' | 'reconnecting' | 'polling'>('connecting');
  const [activeTab, setActiveTab] = useState('recovery');
  const [loading, setLoading] = useState(false);
  const [recoveryLoading, setRecoveryLoading] = useState(false);
  const [confirmationLoading, setConfirmationLoading] = useState(false);
  const [sessionActionLoading, setSessionActionLoading] = useState(false);
  const [integrityLoading, setIntegrityLoading] = useState(false);
  const [runtimeActionLoading, setRuntimeActionLoading] = useState('');
  const [error, setError] = useState('');

  const loadState = async (quiet = false) => {
    if (!projectPath) {
      setProject({});
      setTasks([]);
      setArtifacts([]);
      setDecisions([]);
      setRuntimes([]);
      setResumePack(null);
      setProjectDigest(null);
      setDiagnostics(null);
      setRecoveryDrill(null);
      setSessionRecovery(null);
      setLogicalSession(null);
      setRecoveryDispatch(null);
      setConfirmationOpen(false);
      setRiskActionDialog(null);
      setRiskActionReason('');
      return;
    }
    if (!quiet) setLoading(true);
    try {
      const query = `project_path=${encodeURIComponent(projectPath)}`;
      const [projectPayload, taskPayload, artifactPayload, decisionPayload, resumePayload, digestPayload, diagnosticsPayload, sessionPayload, runtimePayload] = await Promise.all([
        fetch(`${apiBaseUrl}/api/observer/project?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/tasks?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/artifacts?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/decisions?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/resume-pack?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/project/digest?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/observer/diagnostics?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/session/project?${query}`).then(parseResponse),
        fetch(`${apiBaseUrl}/api/runtime/runtimes?${query}`).then(parseResponse),
      ]);
      setProject(projectPayload?.data || {});
      setTasks(Array.isArray(taskPayload?.data?.tasks) ? taskPayload.data.tasks : []);
      setArtifacts(
        Array.isArray(artifactPayload?.data?.artifacts)
          ? artifactPayload.data.artifacts
          : [],
      );
      setDecisions(
        Array.isArray(decisionPayload?.data?.decisions)
          ? decisionPayload.data.decisions
          : [],
      );
      const nextResumePack = resumePayload?.data || null;
      setResumePack(nextResumePack);
      setProjectDigest(digestPayload?.data || nextResumePack?.project_digest || null);
      setDiagnostics(diagnosticsPayload?.data || null);
      setLogicalSession(sessionPayload?.data || null);
      setRuntimes(
        Array.isArray(runtimePayload?.data?.runtimes)
          ? runtimePayload.data.runtimes
          : [],
      );
      setSessionRecovery((current) => (
        current && Number(current.observer_revision || 0) === Number(nextResumePack?.observer_revision || 0)
          ? current
          : null
      ));
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Failed to load Observer state.');
    } finally {
      if (!quiet) setLoading(false);
    }
  };

  const replaceRuntime = (runtime: RuntimeRecord) => {
    setRuntimes((current) => current.map((row) => (
      row.runtime_id === runtime.runtime_id ? runtime : row
    )));
  };

  const probeRuntime = async (runtime: RuntimeRecord) => {
    if (!projectPath || !runtime.runtime_id) return;
    setRuntimeActionLoading(`${runtime.runtime_id}:probe`);
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/runtime/runtimes/${encodeURIComponent(runtime.runtime_id)}/probe`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_path: projectPath, actor_id: 'observer-ui' }),
        },
      );
      const payload = await parseResponse(response);
      replaceRuntime(payload?.data || runtime);
      setError('');
      await loadState(true);
    } catch (runtimeError) {
      setError(runtimeError instanceof Error ? runtimeError.message : 'Runtime probe failed.');
    } finally {
      setRuntimeActionLoading('');
    }
  };

  const confirmStopRuntime = (runtime: RuntimeRecord) => {
    Modal.confirm({
      title: 'Stop this Runtime?',
      content: 'The Docker resource will be stopped and its logical Session will be suspended. A later start creates a new Runtime generation.',
      okText: 'Stop Runtime',
      okButtonProps: { danger: true },
      onOk: async () => {
        setRuntimeActionLoading(`${runtime.runtime_id}:stop`);
        try {
          const response = await fetch(
            `${apiBaseUrl}/api/runtime/runtimes/${encodeURIComponent(runtime.runtime_id)}/stop`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                project_path: projectPath,
                expected_runtime_version: runtime.runtime_version,
                actor_id: 'observer-ui',
                reason: 'Stopped from Observer Runtime panel',
              }),
            },
          );
          const payload = await parseResponse(response);
          replaceRuntime(payload?.data?.runtime || runtime);
          setError('');
          await loadState(true);
        } catch (runtimeError) {
          setError(
            runtimeError instanceof ApiResponseError && runtimeError.status === 409
              ? 'Runtime state changed. Refresh and review the latest generation before stopping it.'
              : runtimeError instanceof Error
                ? runtimeError.message
                : 'Runtime stop failed.',
          );
          await loadState(true);
          throw runtimeError;
        } finally {
          setRuntimeActionLoading('');
        }
      },
    });
  };

  const runObserverRecoveryDrill = async (repairProjection = false) => {
    if (!projectPath) return;
    setIntegrityLoading(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/observer/recovery-drill`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath,
          repair_projection: repairProjection,
          confirm_repair: repairProjection,
        }),
      });
      const payload = await parseResponse(response);
      const drill = payload?.data || null;
      setRecoveryDrill(drill);
      if (drill?.after) setDiagnostics(drill.after);
      setError('');
      await loadState(true);
    } catch (drillError) {
      setError(
        drillError instanceof Error
          ? drillError.message
          : 'Observer recovery drill failed.',
      );
    } finally {
      setIntegrityLoading(false);
    }
  };

  const confirmProjectionRepair = () => {
    Modal.confirm({
      title: 'Repair Observer projection files?',
      content: 'The append-only ledger will not be changed. Observer will replay validated events and atomically replace derived projection files.',
      okText: 'Repair projection',
      onOk: () => runObserverRecoveryDrill(true),
    });
  };

  useEffect(() => {
    setSessionRecovery(null);
    setLogicalSession(null);
    setRecoveryDispatch(null);
    setConfirmationOpen(false);
    setRiskActionDialog(null);
    setRiskActionReason('');
    setStreamStatus('connecting');
    void loadState();
    let source: EventSource | null = null;
    let refreshTimer: number | null = null;
    const fallbackTimer = window.setInterval(() => {
      setStreamStatus((current) => (current === 'live' ? current : 'polling'));
      void loadState(true);
    }, 15000);
    if (projectPath && typeof EventSource !== 'undefined') {
      const query = `project_path=${encodeURIComponent(projectPath)}`;
      source = new EventSource(`${apiBaseUrl}/api/observer/project/stream?${query}`);
      source.onopen = () => setStreamStatus('live');
      source.onmessage = (message) => {
        try {
          const payload = JSON.parse(message.data || '{}');
          if (payload?.type !== 'observer_snapshot') return;
          const snapshot = payload?.data || {};
          if (snapshot.project) setProject(snapshot.project);
          if (snapshot.project_digest) setProjectDigest(snapshot.project_digest);
          setStreamStatus('live');
          if (refreshTimer != null) window.clearTimeout(refreshTimer);
          refreshTimer = window.setTimeout(() => void loadState(true), 350);
        } catch (streamError) {
          console.warn('[Observer Stream] Invalid payload', streamError);
        }
      };
      source.onerror = () => setStreamStatus('reconnecting');
    } else {
      setStreamStatus('polling');
    }
    return () => {
      source?.close();
      if (refreshTimer != null) window.clearTimeout(refreshTimer);
      window.clearInterval(fallbackTimer);
    };
  }, [projectPath, apiBaseUrl]);

  useEffect(() => {
    if (!sessionRecovery) setConfirmationOpen(false);
  }, [sessionRecovery]);

  const prepareProjectRecovery = async () => {
    if (!projectPath) return;
    setRecoveryLoading(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/session/project/resume`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_path: projectPath }),
      });
      const payload = await parseResponse(response);
      const prepared = payload?.data || null;
      setSessionRecovery(prepared);
      setLogicalSession(prepared?.session || null);
      setConfirmationOpen(Boolean(prepared?.authorization?.can_confirm));
      setActiveTab('recovery');
      setError('');
    } catch (recoveryError) {
      setError(
        recoveryError instanceof Error
          ? recoveryError.message
          : 'Failed to prepare project recovery context.',
      );
    } finally {
      setRecoveryLoading(false);
    }
  };

  const confirmProjectRecovery = async () => {
    if (!projectPath || !sessionRecovery?.authorization?.can_confirm) return;
    const authorization = sessionRecovery.authorization;
    const expected = authorization.expected || {};
    setConfirmationLoading(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/session/project/resume/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath,
          recovery_id: sessionRecovery.recovery_id,
          authorization_id: authorization.authorization_id,
          prepared_from_pack_id: sessionRecovery.prepared_from_pack_id,
          observer_revision: sessionRecovery.observer_revision,
          task_id: expected.task_id,
          expected_task_version: expected.task_version,
          intended_action: authorization.intended_action,
          binding_id: expected.binding_id,
          binding_version: expected.binding_version,
          specialist_instance_id: expected.specialist_instance_id,
          execution_session_id: expected.execution_session_id,
          execution_checkpoint_id: expected.execution_checkpoint_id,
          session_id: expected.session_id,
          expected_session_version: expected.session_version,
          idempotency_key: authorization.idempotency_key_suggestion,
          actor_id: 'user',
          reason: 'Confirmed from the Project Recovery card.',
        }),
      });
      const payload = await parseResponse(response);
      setRecoveryDispatch(payload?.data || null);
      setLogicalSession(payload?.data?.session || null);
      setConfirmationOpen(false);
      setError('');
      await loadState(true);
    } catch (confirmationError) {
      if (
        confirmationError instanceof ApiResponseError
        && confirmationError.status === 409
        && confirmationError.data?.current_recovery
      ) {
        setSessionRecovery(confirmationError.data.current_recovery);
        setConfirmationOpen(true);
        setError('Project state changed. The recovery card was refreshed; review it before confirming again.');
      } else {
        setError(
          confirmationError instanceof Error
            ? confirmationError.message
            : 'Failed to dispatch project recovery.',
        );
      }
    } finally {
      setConfirmationLoading(false);
    }
  };

  const transitionLogicalSession = async (targetStatus: 'active' | 'suspended') => {
    if (!projectPath || !logicalSession?.session_id || !logicalSession.session_version) return;
    setSessionActionLoading(true);
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/session/sessions/${encodeURIComponent(logicalSession.session_id)}/transition`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_path: projectPath,
            target_status: targetStatus,
            expected_session_version: logicalSession.session_version,
            actor_id: 'user',
            idempotency_key: `session-ui:${logicalSession.session_id}:${targetStatus}:v${logicalSession.session_version}`,
            reason: `User changed the logical Project Session to ${targetStatus}.`,
          }),
        },
      );
      const payload = await parseResponse(response);
      setLogicalSession(payload?.data || null);
      setError('');
    } catch (sessionError) {
      setError(
        sessionError instanceof Error
          ? sessionError.message
          : 'Failed to update the logical Session.',
      );
      await loadState(true);
    } finally {
      setSessionActionLoading(false);
    }
  };

  const acknowledgeRisk = async (risk: ProjectDigestRisk) => {
    const riskId = String(risk.risk_id || '');
    if (!projectPath || !riskId) return;
    const loadingKey = `${riskId}:acknowledge`;
    setRiskActionLoading(loadingKey);
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/observer/project/risks/${encodeURIComponent(riskId)}/review`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_path: projectPath,
            action: 'acknowledge',
            expected_review_version: Number(risk.review?.review_version || 0),
            actor_id: 'user',
            idempotency_key: `risk-review:${riskId}:acknowledge:v${Number(risk.review?.review_version || 0)}`,
          }),
        },
      );
      const payload = await parseResponse(response);
      if (payload?.data?.project_digest) setProjectDigest(payload.data.project_digest);
      setError('');
      await loadState(true);
    } catch (actionError) {
      setError(
        actionError instanceof ApiResponseError && actionError.status === 409
          ? 'Risk review changed in another view. The latest Project Digest has been loaded.'
          : actionError instanceof Error
            ? actionError.message
            : 'Failed to acknowledge the risk.',
      );
      await loadState(true);
    } finally {
      setRiskActionLoading('');
    }
  };

  const submitRiskAction = async () => {
    if (!projectPath || !riskActionDialog?.risk?.risk_id) return;
    const { action, risk, escalation } = riskActionDialog;
    const riskId = String(risk.risk_id);
    const reason = riskActionReason.trim();
    if (!reason) {
      setError('A reason is required so the Observer audit trail explains this review action.');
      return;
    }
    const loadingKey = `${riskId}:${action}`;
    setRiskActionLoading(loadingKey);
    try {
      const isEscalation = action === 'escalate';
      const isClosingEscalation = action === 'close_escalation';
      const endpoint = isClosingEscalation
        ? `${apiBaseUrl}/api/observer/project/escalations/${encodeURIComponent(String(escalation?.escalation_id || ''))}/close`
        : isEscalation
          ? `${apiBaseUrl}/api/observer/project/risks/${encodeURIComponent(riskId)}/escalate`
          : `${apiBaseUrl}/api/observer/project/risks/${encodeURIComponent(riskId)}/review`;
      const body = isClosingEscalation
        ? {
            project_path: projectPath,
            expected_escalation_version: Number(escalation?.escalation_version || 0),
            reason,
            actor_id: 'user',
          }
        : isEscalation
        ? {
            project_path: projectPath,
            reason,
            assigned_to: 'project_owner',
            priority: risk.severity === 'critical' ? 'critical' : 'high',
            actor_id: 'user',
          }
        : {
            project_path: projectPath,
            action,
            reason,
            expected_review_version: Number(risk.review?.review_version || 0),
            snoozed_until: action === 'snooze'
              ? new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString()
              : undefined,
            actor_id: 'user',
            idempotency_key: `risk-review:${riskId}:${action}:v${Number(risk.review?.review_version || 0)}`,
          };
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const payload = await parseResponse(response);
      if (payload?.data?.project_digest) setProjectDigest(payload.data.project_digest);
      setRiskActionDialog(null);
      setRiskActionReason('');
      setError('');
      await loadState(true);
    } catch (actionError) {
      setError(
        actionError instanceof ApiResponseError && actionError.status === 409
          ? 'Risk governance state changed. Review the refreshed Digest before trying again.'
          : actionError instanceof Error
            ? actionError.message
            : 'Failed to record the risk governance action.',
      );
      await loadState(true);
    } finally {
      setRiskActionLoading('');
    }
  };

  const progress = project.progress || {};
  const activeCount = Number(progress.running || 0);
  const actionCount = Array.isArray(project.next_action_task_ids)
    ? project.next_action_task_ids.length
    : 0;
  const taskTabs = useMemo(() => [
    {
      key: 'digest',
      label: `Digest (${Number(projectDigest?.health?.risk_count || 0)})`,
      children: !projectDigest ? (
        <Empty description="No Project Digest is available yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
          <Alert
            showIcon
            type={digestAlertType(projectDigest.health?.status)}
            message={projectDigest.summary || 'Observer project health digest'}
            description={(
              <Space wrap style={{ marginTop: 5 }}>
                <Tag color={digestStatusColor(projectDigest.health?.status)}>
                  {projectDigest.health?.status || 'idle'}
                </Tag>
                <Tag>{projectDigest.health?.recovery_readiness || 'insufficient_evidence'}</Tag>
                <Tag color={Number(projectDigest.health?.blocker_count || 0) > 0 ? 'red' : 'default'}>
                  {Number(projectDigest.health?.blocker_count || 0)} blocker(s)
                </Tag>
                <Tag>{Number(projectDigest.health?.risk_count || 0)} risk signal(s)</Tag>
                <Tag color={Number(projectDigest.governance?.open_escalation_count || 0) > 0 ? 'volcano' : 'default'}>
                  {Number(projectDigest.governance?.open_escalation_count || 0)} human escalation(s)
                </Tag>
                <Tag color={Number(projectDigest.governance?.resolved_count || 0) > 0 ? 'green' : 'default'}>
                  {Number(projectDigest.governance?.resolved_count || 0)} evidence-resolved
                </Tag>
                <Tag color="blue">deterministic · read only</Tag>
              </Space>
            )}
          />
          <Alert
            type="info"
            showIcon
            message="Risk review changes notification and accountability state—not project health."
            description="Acknowledging, snoozing or requesting resolution never dispatches a Specialist and never hides an active deterministic signal. Resolution is verified only after the underlying signal disappears."
          />
          {Array.isArray(projectDigest.risks) && projectDigest.risks.length > 0 ? (
            projectDigest.risks.map((risk) => (
              <div
                key={risk.risk_id || `${risk.code}:${risk.subject?.id}`}
                style={{ border: '1px solid #e2e8f0', borderRadius: 9, padding: '10px 12px', background: '#fff' }}
              >
                <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                  <Space wrap>
                    <Tag color={risk.severity === 'critical' || risk.severity === 'high' ? 'red' : risk.severity === 'medium' ? 'gold' : 'blue'}>
                      {risk.severity || 'info'}
                    </Tag>
                    {risk.blocking && <Tag color="volcano">blocker</Tag>}
                    <Tag>{risk.category || 'project'}</Tag>
                    <Tag color={risk.status === 'resolution_pending' ? 'purple' : risk.status === 'snoozed' ? 'gold' : risk.status === 'acknowledged' ? 'cyan' : risk.status === 'reopened' ? 'red' : 'default'}>
                      {risk.status || 'open'}
                    </Tag>
                    <Typography.Text strong>{risk.title || risk.code}</Typography.Text>
                  </Space>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>{risk.code}</Typography.Text>
                </Space>
                <Typography.Paragraph style={{ margin: '7px 0 5px', fontSize: 12 }}>
                  {risk.summary}
                </Typography.Paragraph>
                {Array.isArray(risk.evidence) && risk.evidence.map((evidence, index) => (
                  <Typography.Text
                    key={`${risk.risk_id}:evidence:${index}`}
                    type="secondary"
                    style={{ display: 'block', fontSize: 11 }}
                  >
                    Evidence: {evidence.subject_type}:{evidence.subject_id}
                    {' · '}{evidence.field} = {evidenceValue(evidence.value)}
                    {evidence.event_sequence != null ? ` · event #${evidence.event_sequence}` : ''}
                  </Typography.Text>
                ))}
                {risk.recommendation?.label && (
                  <Typography.Text style={{ display: 'block', marginTop: 7, fontSize: 12 }}>
                    Suggested review: {risk.recommendation.label}
                    {' · no automatic dispatch'}
                  </Typography.Text>
                )}
                {risk.review?.reason && (
                  <Typography.Text type="secondary" style={{ display: 'block', marginTop: 5, fontSize: 11 }}>
                    Review note: {risk.review.reason}
                    {risk.review.snoozed_until ? `; snoozed until ${risk.review.snoozed_until}` : ''}
                  </Typography.Text>
                )}
                {Array.isArray(risk.escalations) && risk.escalations.map((escalation) => (
                  <Alert
                    key={escalation.escalation_id}
                    type="warning"
                    showIcon
                    message={`Escalated to ${escalation.assigned_to || 'project_owner'}`}
                    description={`${escalation.priority || 'high'} priority; ${escalation.reason || 'Human review requested'}`}
                    action={(
                      <Button
                        size="small"
                        loading={riskActionLoading === `${risk.risk_id}:close_escalation`}
                        onClick={() => {
                          setRiskActionReason('');
                          setRiskActionDialog({ action: 'close_escalation', risk, escalation });
                        }}
                      >
                        Close
                      </Button>
                    )}
                    style={{ marginTop: 7 }}
                  />
                ))}
                <Space wrap size={[6, 6]} style={{ marginTop: 9 }}>
                  <Button
                    size="small"
                    disabled={risk.status === 'acknowledged'}
                    loading={riskActionLoading === `${risk.risk_id}:acknowledge`}
                    onClick={() => void acknowledgeRisk(risk)}
                  >
                    Acknowledge
                  </Button>
                  <Button
                    size="small"
                    disabled={risk.status === 'snoozed'}
                    loading={riskActionLoading === `${risk.risk_id}:snooze`}
                    onClick={() => {
                      setRiskActionReason('');
                      setRiskActionDialog({ action: 'snooze', risk });
                    }}
                  >
                    Snooze 24h
                  </Button>
                  <Button
                    size="small"
                    disabled={risk.status === 'resolution_pending'}
                    loading={riskActionLoading === `${risk.risk_id}:resolve`}
                    onClick={() => {
                      setRiskActionReason('');
                      setRiskActionDialog({ action: 'resolve', risk });
                    }}
                  >
                    Request resolved
                  </Button>
                  <Button
                    size="small"
                    danger
                    disabled={Boolean(risk.escalations?.length)}
                    loading={riskActionLoading === `${risk.risk_id}:escalate`}
                    onClick={() => {
                      setRiskActionReason('');
                      setRiskActionDialog({ action: 'escalate', risk });
                    }}
                  >
                    Escalate to owner
                  </Button>
                </Space>
              </div>
            ))
          ) : (
            <Empty description="No active evidence-linked risk signal was detected." />
          )}
        </div>
      ),
    },
    {
      key: 'runtimes',
      label: `Runtimes (${runtimes.length})`,
      children: runtimes.length === 0 ? (
        <Empty description="No managed Runtime has been observed for this project yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
          {runtimes.map((runtime) => {
            const active = ['starting', 'running', 'degraded', 'orphaned'].includes(
              String(runtime.status || '').toLowerCase(),
            );
            return (
              <div
                key={runtime.runtime_id}
                style={{ border: '1px solid #e2e8f0', borderRadius: 9, padding: '10px 12px', background: '#fff' }}
              >
                <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                  <Space wrap>
                    <Tag color={statusColor(runtime.status)}>{runtime.status || 'unknown'}</Tag>
                    <Tag>generation {runtime.generation || 0}</Tag>
                    <Tag>v{runtime.runtime_version || 0}</Tag>
                    <Typography.Text strong>
                      {runtime.resource?.container_name || runtime.runtime_kind || runtime.runtime_id}
                    </Typography.Text>
                  </Space>
                  <Space wrap>
                    <Button
                      size="small"
                      icon={<ReloadOutlined />}
                      loading={runtimeActionLoading === `${runtime.runtime_id}:probe`}
                      disabled={runtimeActionLoading !== '' || runtime.status === 'stopped'}
                      onClick={() => void probeRuntime(runtime)}
                    >
                      Probe
                    </Button>
                    {active && (
                      <Button
                        size="small"
                        danger
                        loading={runtimeActionLoading === `${runtime.runtime_id}:stop`}
                        disabled={runtimeActionLoading !== ''}
                        onClick={() => confirmStopRuntime(runtime)}
                      >
                        Stop
                      </Button>
                    )}
                  </Space>
                </Space>
                <Space wrap size={[6, 4]} style={{ marginTop: 8 }}>
                  <Tag color={runtime.health?.available ? 'green' : 'default'}>
                    health {runtime.health?.status || 'unknown'}
                  </Tag>
                  <Tag>native {runtime.resource?.native_status || runtime.health?.native_status || 'unknown'}</Tag>
                  <Tag>session {runtime.session_sync_status || 'pending'}</Tag>
                  {runtime.specialist_instance_id && (
                    <Tag color="purple">{runtime.specialist_instance_id}</Tag>
                  )}
                  {runtime.session_id && <Tag color="geekblue">{runtime.session_id}</Tag>}
                </Space>
                <Typography.Text type="secondary" style={{ display: 'block', marginTop: 7, fontSize: 11 }}>
                  {runtime.runtime_id}
                  {runtime.resource?.container_id ? ` · container ${runtime.resource.container_id}` : ''}
                </Typography.Text>
                {runtime.last_error && (
                  <Alert type="error" showIcon message={runtime.last_error} style={{ marginTop: 8 }} />
                )}
              </div>
            );
          })}
        </div>
      ),
    },
    {
      key: 'recovery',
      label: 'Recovery',
      children: !resumePack ? (
        <Empty description="No Resume Pack is available yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
          <Alert
            showIcon
            type={resumePack.recovery?.can_resume_without_chat_history ? 'success' : 'info'}
            message={resumePack.recovery?.recommended_action?.label || 'Define the next project action'}
            description={resumePack.recovery?.recommended_action?.reason}
          />
          <Space wrap>
            <Tag color="blue">{resumePack.recovery?.state || 'idle'}</Tag>
            <Tag>revision {resumePack.observer_revision || 0}</Tag>
            <Tag>{resumePack.pack_id || 'resume pack pending'}</Tag>
            <Tag color={resumePack.recovery?.can_resume_without_chat_history ? 'green' : 'default'}>
              {resumePack.recovery?.can_resume_without_chat_history
                ? 'full chat history not required'
                : 'more project facts required'}
            </Tag>
          </Space>
          {Array.isArray(resumePack.recovery?.warnings) && resumePack.recovery!.warnings!.map((warning) => (
            <Alert
              key={warning.code || warning.message}
              type="warning"
              showIcon
              message={warning.message || warning.code}
              description={Array.isArray(warning.items) ? warning.items.join(', ') : undefined}
            />
          ))}
          {logicalSession && (
            <div style={{ border: '1px solid #d9f7be', borderRadius: 9, padding: '10px 12px', background: '#f6ffed' }}>
              <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                <Space wrap>
                  <Typography.Text strong>Logical Project Session</Typography.Text>
                  <Tag color={statusColor(logicalSession.status)}>{logicalSession.status || 'unknown'}</Tag>
                  <Tag>v{logicalSession.session_version || 0}</Tag>
                </Space>
                <Space wrap>
                  {['active', 'recovering', 'awaiting_confirmation'].includes(logicalSession.status || '') && (
                    <Button
                      size="small"
                      loading={sessionActionLoading}
                      onClick={() => void transitionLogicalSession('suspended')}
                    >
                      Pause Session
                    </Button>
                  )}
                  {['suspended', 'failed'].includes(logicalSession.status || '') && (
                    <Button
                      size="small"
                      type="primary"
                      loading={sessionActionLoading}
                      onClick={() => void transitionLogicalSession('active')}
                    >
                      Mark Active
                    </Button>
                  )}
                </Space>
              </Space>
              <Typography.Text type="secondary" style={{ display: 'block', marginTop: 5, fontSize: 11 }}>
                {logicalSession.session_id}
              </Typography.Text>
              <Space wrap style={{ marginTop: 7 }}>
                {logicalSession.active_checkpoint_id && (
                  <Tag color="purple">checkpoint {logicalSession.active_checkpoint_id}</Tag>
                )}
                {logicalSession.runtime_handle?.dispatch_id && (
                  <Tag color="blue">runtime dispatch {logicalSession.runtime_handle.dispatch_id}</Tag>
                )}
                {logicalSession.runtime_handle?.execution_session_id && (
                  <Tag color="geekblue">execution {logicalSession.runtime_handle.execution_session_id}</Tag>
                )}
                {logicalSession.runtime_generation ? (
                  <Tag>runtime generation {logicalSession.runtime_generation}</Tag>
                ) : null}
              </Space>
            </div>
          )}
          {sessionRecovery && (
            <div style={{ border: '1px solid #bae6fd', borderRadius: 9, padding: '10px 12px', background: '#f0f9ff' }}>
              <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                <Typography.Text strong>
                  {sessionRecovery.authorization?.can_confirm
                    ? 'Recovery context awaits confirmation'
                    : 'Recovery context prepared'}
                </Typography.Text>
                {sessionRecovery.authorization?.can_confirm && (
                  <Button size="small" onClick={() => setConfirmationOpen(true)}>
                    Review confirmation
                  </Button>
                )}
              </Space>
              <Typography.Paragraph style={{ margin: '5px 0 8px' }}>
                {sessionRecovery.summary}
              </Typography.Paragraph>
              <Space wrap>
                <Tag color="cyan">{sessionRecovery.status || 'ready'}</Tag>
                {sessionRecovery.selected_task?.task_id && (
                  <Tag color="blue">task {sessionRecovery.selected_task.task_id}</Tag>
                )}
                {sessionRecovery.execution_session?.session_id && (
                  <Tag color="geekblue">
                    session {String(sessionRecovery.execution_session.session_id)}
                  </Tag>
                )}
                {sessionRecovery.checkpoint?.execution_checkpoint_id && (
                  <Tag color="purple">
                    checkpoint {sessionRecovery.checkpoint.execution_checkpoint_id}
                  </Tag>
                )}
              </Space>
              {Array.isArray(sessionRecovery.authorization?.blocking_reasons)
                && sessionRecovery.authorization!.blocking_reasons!.map((reason) => (
                  <Alert
                    key={reason.code || reason.message}
                    type="warning"
                    showIcon
                    message={reason.message || reason.code}
                    style={{ marginTop: 8 }}
                  />
                ))}
            </div>
          )}
          {recoveryDispatch && (
            <Alert
              type="success"
              showIcon
              message={recoveryDispatch.reused_authorization
                ? 'Recovery authorization was already dispatched'
                : 'Project recovery dispatched'}
              description={(
                <Space wrap>
                  {recoveryDispatch.task_id && <Tag>task {recoveryDispatch.task_id}</Tag>}
                  {recoveryDispatch.dispatch_id && <Tag color="blue">dispatch {recoveryDispatch.dispatch_id}</Tag>}
                  {recoveryDispatch.gateway_session_id && (
                    <Tag color="purple">gateway {recoveryDispatch.gateway_session_id}</Tag>
                  )}
                  {recoveryDispatch.reused_dispatch && <Tag color="gold">active dispatch reused</Tag>}
                </Space>
              )}
            />
          )}
        </div>
      ),
    },
    {
      key: 'tasks',
      label: `Tasks (${tasks.length})`,
      children: tasks.length === 0 ? (
        <Empty description="No task lifecycle events have been observed yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
          {tasks.map((task) => (
            <div
              key={task.task_id}
              style={{ border: '1px solid #e2e8f0', borderRadius: 9, padding: '10px 12px', background: '#fff' }}
            >
              <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                <Space wrap>
                  <Tag color={statusColor(task.status)}>{task.status || 'unknown'}</Tag>
                  <Tag>v{task.task_version || 0}</Tag>
                  <Typography.Text strong>{task.title || task.task_id}</Typography.Text>
                </Space>
                <Typography.Text type="secondary" style={{ fontSize: 11 }}>{task.task_id}</Typography.Text>
              </Space>
              {(task.objective || task.instruction) && (
                <Typography.Paragraph ellipsis={{ rows: 2 }} style={{ margin: '7px 0 0', fontSize: 12 }}>
                  {task.objective || task.instruction}
                </Typography.Paragraph>
              )}
              <Space wrap size={[6, 4]} style={{ marginTop: 6, fontSize: 11 }}>
                {task.confirmation_status && <Tag>{task.confirmation_status}</Tag>}
                {task.specialist_instance_id && <Tag color="purple">{task.specialist_instance_id}</Tag>}
                {task.execution_session_id && <Tag color="geekblue">{task.execution_session_id}</Tag>}
                {task.dispatch_id && <Tag>{task.dispatch_id}</Tag>}
              </Space>
              {task.error && <Alert type="error" showIcon message={task.error} style={{ marginTop: 8 }} />}
              {Array.isArray(task.output_files) && task.output_files.length > 0 && (
                <div style={{ marginTop: 8, color: '#475569', fontSize: 12 }}>
                  Outputs: {task.output_files.join(', ')}
                </div>
              )}
            </div>
          ))}
        </div>
      ),
    },
    {
      key: 'artifacts',
      label: `Artifacts (${artifacts.length})`,
      children: artifacts.length === 0 ? (
        <Empty description="No task artifacts have been registered yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {artifacts.map((artifact) => (
            <div key={artifact.artifact_id} style={{ borderBottom: '1px solid #e2e8f0', padding: '8px 2px' }}>
              <Space wrap>
                <FileOutlined />
                <Typography.Text strong>{artifact.path}</Typography.Text>
                <Tag color={artifact.exists ? 'green' : 'orange'}>{artifact.exists ? 'verified' : 'missing'}</Tag>
                <Typography.Text type="secondary">{formatBytes(artifact.size_bytes)}</Typography.Text>
                {artifact.task_id && <Tag>{artifact.task_id}</Tag>}
              </Space>
            </div>
          ))}
        </div>
      ),
    },
    {
      key: 'decisions',
      label: `Decisions (${decisions.length})`,
      children: decisions.length === 0 ? (
        <Empty description="No explicit project decisions have been recorded yet." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {decisions.map((decision) => (
            <div key={decision.decision_id} style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: '9px 11px' }}>
              <Space wrap>
                <Tag color="purple">{decision.decision_type || 'general'}</Tag>
                <Typography.Text strong>{decision.summary}</Typography.Text>
              </Space>
              {decision.rationale && (
                <Typography.Paragraph type="secondary" style={{ margin: '5px 0 0', fontSize: 12 }}>
                  {decision.rationale}
                </Typography.Paragraph>
              )}
            </div>
          ))}
        </div>
      ),
    },
  ], [tasks, artifacts, decisions, runtimes, resumePack, projectDigest, sessionRecovery, recoveryDispatch, logicalSession, riskActionLoading, sessionActionLoading, runtimeActionLoading]);

  if (!projectPath) {
    return <Empty description="Open a project to view its Observer state." />;
  }

  return (
    <div style={{ height: '100%', overflowY: 'auto', padding: '12px 16px', background: '#f8fafc' }}>
      <Space wrap style={{ width: '100%', justifyContent: 'space-between', marginBottom: 10 }}>
        <div>
          <Typography.Title level={5} style={{ margin: 0 }}>Project State</Typography.Title>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            Replayable Observer projection · revision {project.revision || 0}
          </Typography.Text>
        </div>
        <Space wrap>
          <Tag color={streamStatus === 'live' ? 'green' : streamStatus === 'reconnecting' ? 'gold' : 'blue'}>
            Observer {streamStatus}
          </Tag>
          <Tag color={diagnostics?.status === 'healthy' ? 'green' : 'red'}>
            Integrity {diagnostics?.status || 'checking'}
          </Tag>
          {recoveryDrill?.status && (
            <Tag color={recoveryDrill.status === 'blocked' ? 'red' : recoveryDrill.status === 'repair_available' ? 'gold' : 'green'}>
              Drill {recoveryDrill.status}
            </Tag>
          )}
          <Button
            icon={<CheckCircleOutlined />}
            loading={integrityLoading}
            onClick={() => void runObserverRecoveryDrill(false)}
          >
            Verify Observer
          </Button>
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={recoveryLoading}
            onClick={() => void prepareProjectRecovery()}
          >
            Continue Project
          </Button>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadState()}>
            Refresh
          </Button>
        </Space>
      </Space>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 10 }} />}
      {diagnostics?.status === 'degraded' && (
        <Alert
          type={diagnostics.ledger?.valid ? 'warning' : 'error'}
          showIcon
          message={diagnostics.ledger?.valid
            ? 'Observer projection is inconsistent with the durable ledger.'
            : 'Observer ledger integrity validation failed.'}
          description={diagnostics.ledger?.valid
            ? `Ledger revision ${Number(diagnostics.projection?.ledger_revision || 0)}; state revision ${Number(diagnostics.projection?.state_revision || 0)}.`
            : `${diagnostics.ledger?.invalid_lines?.length || 0} invalid ledger line(s); automatic repair is blocked.`}
          action={diagnostics.ledger?.valid && diagnostics.projection?.repair_recommended ? (
            <Button size="small" loading={integrityLoading} onClick={confirmProjectionRepair}>
              Repair projection
            </Button>
          ) : undefined}
          style={{ marginBottom: 10 }}
        />
      )}
      {loading && tasks.length === 0 ? (
        <div style={{ display: 'flex', justifyContent: 'center', padding: 30 }}><Spin /></div>
      ) : (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 2fr) repeat(4, minmax(90px, 1fr))', gap: 10 }}>
            <div style={{ border: '1px solid #e2e8f0', borderRadius: 9, background: '#fff', padding: '10px 12px' }}>
              <Space wrap>
                <Tag color={statusColor(project.status)}>{project.status || 'idle'}</Tag>
                <Tag>{project.objective_status || 'objective unset'}</Tag>
              </Space>
              <Typography.Paragraph ellipsis={{ rows: 2 }} style={{ margin: '7px 0 0' }}>
                {project.objective || 'No confirmed project objective has been observed yet.'}
              </Typography.Paragraph>
              <Progress percent={Number(progress.percent || 0)} size="small" />
            </div>
            <div style={{ border: '1px solid #e2e8f0', borderRadius: 9, background: '#fff', padding: 10 }}>
              <Statistic title="Total" value={Number(progress.total || 0)} />
            </div>
            <div style={{ border: '1px solid #e2e8f0', borderRadius: 9, background: '#fff', padding: 10 }}>
              <Statistic title="Active" value={activeCount} prefix={<ClockCircleOutlined />} />
            </div>
            <div style={{ border: '1px solid #e2e8f0', borderRadius: 9, background: '#fff', padding: 10 }}>
              <Statistic title="Completed" value={Number(progress.completed || 0)} prefix={<CheckCircleOutlined />} />
            </div>
            <div style={{ border: '1px solid #e2e8f0', borderRadius: 9, background: '#fff', padding: 10 }}>
              <Statistic title="Needs action" value={actionCount} prefix={<WarningOutlined />} />
            </div>
          </div>
          {projectDigest && (
            <Alert
              showIcon
              type={digestAlertType(projectDigest.health?.status)}
              message={projectDigest.summary || 'Observer project health digest'}
              description={(
                <Space wrap>
                  <Tag color={digestStatusColor(projectDigest.health?.status)}>
                    {projectDigest.health?.status || 'idle'}
                  </Tag>
                  <Tag>{Number(projectDigest.health?.blocker_count || 0)} blocker(s)</Tag>
                  <Tag>{Number(projectDigest.health?.risk_count || 0)} risk signal(s)</Tag>
                  <Button type="link" size="small" onClick={() => setActiveTab('digest')}>
                    Review evidence
                  </Button>
                </Space>
              )}
              style={{ marginTop: 10 }}
            />
          )}
          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            items={taskTabs}
            style={{ marginTop: 8 }}
          />
        </>
      )}
      <Modal
        title={riskActionDialog?.action === 'snooze'
          ? 'Snooze risk notifications for 24 hours'
          : riskActionDialog?.action === 'resolve'
            ? 'Request evidence-verified resolution'
            : riskActionDialog?.action === 'close_escalation'
              ? 'Close human escalation'
              : 'Escalate risk to the project owner'}
        open={Boolean(riskActionDialog)}
        confirmLoading={Boolean(riskActionLoading)}
        okText={riskActionDialog?.action === 'snooze'
          ? 'Snooze notifications'
          : riskActionDialog?.action === 'resolve'
            ? 'Request resolved'
            : riskActionDialog?.action === 'close_escalation'
              ? 'Close escalation'
              : 'Create escalation'}
        cancelText="Cancel"
        okButtonProps={{
          danger: riskActionDialog?.action === 'escalate',
          disabled: !riskActionReason.trim(),
        }}
        onOk={() => void submitRiskAction()}
        onCancel={() => {
          setRiskActionDialog(null);
          setRiskActionReason('');
        }}
        destroyOnClose
      >
        <Alert
          type={riskActionDialog?.action === 'escalate' ? 'warning' : 'info'}
          showIcon
          message={riskActionDialog?.action === 'resolve'
            ? 'The risk remains active until its deterministic signal disappears.'
            : riskActionDialog?.action === 'snooze'
              ? 'Snoozing suppresses notifications only; health and blocker counts do not change.'
              : riskActionDialog?.action === 'close_escalation'
                ? 'Closing the human escalation does not resolve or hide the underlying risk signal.'
                : 'Escalation creates a human accountability record and does not execute any task.'}
          style={{ marginBottom: 10 }}
        />
        <Typography.Text strong>
          {riskActionDialog?.risk?.title || riskActionDialog?.risk?.code}
        </Typography.Text>
        <Input.TextArea
          value={riskActionReason}
          onChange={(event) => setRiskActionReason(event.target.value)}
          placeholder="Explain why this governance action is appropriate."
          autoSize={{ minRows: 3, maxRows: 6 }}
          style={{ marginTop: 8 }}
        />
      </Modal>
      <Modal
        title="Confirm project recovery"
        open={confirmationOpen}
        confirmLoading={confirmationLoading}
        okText="Confirm & Continue"
        cancelText="Not now"
        onOk={() => void confirmProjectRecovery()}
        onCancel={() => setConfirmationOpen(false)}
        okButtonProps={{ disabled: !sessionRecovery?.authorization?.can_confirm }}
        width={680}
        destroyOnClose
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <Alert
            type="warning"
            showIcon
            message="This confirmation can start or resume real Specialist execution."
            description="Before dispatch, the server will re-check the Resume Pack, Observer revision, Task version, Binding snapshot, Execution Session and checkpoint. A stale card is rejected."
          />
          {sessionRecovery?.project_digest && (
            <Alert
              type={digestAlertType(sessionRecovery.project_digest.health?.status)}
              showIcon
              message={`Observer risk review: ${sessionRecovery.project_digest.health?.status || 'idle'}`}
              description={(
                <div>
                  <Typography.Paragraph style={{ margin: '0 0 5px' }}>
                    {sessionRecovery.project_digest.summary}
                  </Typography.Paragraph>
                  {(sessionRecovery.project_digest.blockers || []).slice(0, 3).map((risk) => (
                    <Typography.Text
                      key={risk.risk_id || risk.code}
                      style={{ display: 'block', fontSize: 12 }}
                    >
                      • {risk.title || risk.code}: {risk.summary}
                      {risk.status ? ` [review: ${risk.status}]` : ''}
                      {risk.escalations?.length ? ` [${risk.escalations.length} human escalation(s)]` : ''}
                    </Typography.Text>
                  ))}
                  <Typography.Text type="secondary" style={{ display: 'block', marginTop: 5, fontSize: 11 }}>
                    This digest is evidence-linked and read only; review state cannot dispatch a Specialist or hide an active blocker.
                  </Typography.Text>
                </div>
              )}
            />
          )}
          <div style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: '10px 12px' }}>
            <Typography.Text type="secondary">Project objective</Typography.Text>
            <Typography.Paragraph style={{ margin: '4px 0 0' }}>
              {sessionRecovery?.continuation_context?.project?.objective
                || project.objective
                || 'No confirmed objective is recorded.'}
            </Typography.Paragraph>
          </div>
          <div style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: '10px 12px' }}>
            <Space wrap>
              <Tag color={statusColor(sessionRecovery?.selected_task?.status)}>
                {sessionRecovery?.selected_task?.status || 'unknown'}
              </Tag>
              <Tag>Task v{sessionRecovery?.selected_task?.task_version || 0}</Tag>
              <Tag color="blue">{sessionRecovery?.authorization?.intended_action || 'review'}</Tag>
            </Space>
            <Typography.Title level={5} style={{ margin: '8px 0 3px' }}>
              {sessionRecovery?.selected_task?.title
                || sessionRecovery?.selected_task?.task_id
                || 'No selected task'}
            </Typography.Title>
            <Typography.Paragraph style={{ margin: 0 }}>
              {sessionRecovery?.selected_task?.instruction || 'No durable instruction recorded.'}
            </Typography.Paragraph>
          </div>
          <Space wrap>
            <Tag>Observer r{sessionRecovery?.observer_revision || 0}</Tag>
            <Tag>{sessionRecovery?.prepared_from_pack_id || 'pack unavailable'}</Tag>
            {sessionRecovery?.authorization?.expected?.session_id && (
              <Tag color="green">
                Logical Session v{sessionRecovery.authorization.expected.session_version || 0}
              </Tag>
            )}
            {sessionRecovery?.authorization?.expected?.specialist_instance_id && (
              <Tag color="purple">
                Specialist {sessionRecovery.authorization.expected.specialist_instance_id}
              </Tag>
            )}
            {sessionRecovery?.authorization?.expected?.binding_version != null && (
              <Tag>Binding v{sessionRecovery.authorization.expected.binding_version}</Tag>
            )}
            {sessionRecovery?.authorization?.expected?.execution_session_id && (
              <Tag color="geekblue">
                Session {sessionRecovery.authorization.expected.execution_session_id}
              </Tag>
            )}
            {sessionRecovery?.authorization?.expected?.execution_checkpoint_id && (
              <Tag color="magenta">
                Checkpoint {sessionRecovery.authorization.expected.execution_checkpoint_id}
              </Tag>
            )}
          </Space>
          {Array.isArray(sessionRecovery?.resume_pack?.recovery?.warnings)
            && sessionRecovery!.resume_pack!.recovery!.warnings!.map((warning) => (
              <Alert
                key={warning.code || warning.message}
                type="warning"
                showIcon
                message={warning.message || warning.code}
                description={Array.isArray(warning.items) ? warning.items.join(', ') : undefined}
              />
            ))}
        </div>
      </Modal>
    </div>
  );
};

export default ObserverProjectPanel;
