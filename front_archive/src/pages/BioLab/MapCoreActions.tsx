import type { ExecutionSessionAction } from './BioLabTypes';

/** Per-Run selections bound by the approval hash; they must be sent unchanged to confirm. */
export type StartSelection = { execution_profile?: string; source_fast_options?: string[] };
export type VerifiedStart = { approvalHash: string; selection: StartSelection; notice?: string };

type Preview = { ok: boolean; msg: string; data?: { approval_hash?: unknown; snapshot?: { action_id?: string; action_version?: number } } };

/** The deployment's proposed profile for a new Run. An older or unreachable backend means standard Runs. */
export async function startDefaults(api: string): Promise<StartSelection> {
  try {
    const response = await fetch(`${api}/api/mapcore/start-defaults`);
    const payload = await response.json();
    const data = response.ok && payload.code === 200 ? payload.data : null;
    if (!data || typeof data.execution_profile !== 'string' || !data.execution_profile) return {};
    const options = Array.isArray(data.source_fast_options)
      ? data.source_fast_options.filter((item: unknown): item is string => typeof item === 'string') : [];
    return { execution_profile: data.execution_profile, ...(options.length ? { source_fast_options: options } : {}) };
  } catch {
    return {};
  }
}

async function requestPreview(api: string, project: string, action: ExecutionSessionAction, selection: StartSelection): Promise<Preview> {
  const query = new URLSearchParams({ project_path: project, action_id: action.action_id });
  if (selection.execution_profile) query.set('execution_profile', selection.execution_profile);
  if (selection.source_fast_options?.length) query.set('source_fast_options', JSON.stringify(selection.source_fast_options));
  const response = await fetch(`${api}/api/mapcore/start-preview?${query}`);
  const payload = await response.json().catch(() => ({}));
  return { ok: response.ok && payload.code === 200, msg: String(payload.msg || ''), data: payload.data };
}

/**
 * Clicking Start is approval; still pin the displayed plan and current input evidence.
 *
 * A new Run asks for the deployment's default profile. Resume sends no selection: it inherits the source
 * Run's frozen profile. If the default profile cannot admit this task (for example a legacy card without a
 * complete original request) but a standard Run can start, start the standard Run and say why.
 */
export async function verifyMapCoreStart(api: string, project: string, action: ExecutionSessionAction): Promise<VerifiedStart | undefined> {
  if (action.authority !== 'mapcore') return undefined;
  let selection: StartSelection = action.execution_intent === 'resume' ? {} : await startDefaults(api);
  let result = await requestPreview(api, project, action, selection);
  let notice: string | undefined;
  if (!result.ok && selection.execution_profile) {
    const standard = await requestPreview(api, project, action, {});
    if (standard.ok) {
      notice = `This task started as a standard Run because ${selection.execution_profile} could not admit it: ${result.msg || 'no reason was given'}`;
      result = standard;
      selection = {};
    }
  }
  if (!result.ok) throw new Error(result.msg || 'Unable to verify the current plan');
  const preview = result.data;
  if (preview?.snapshot?.action_id !== action.action_id || preview.snapshot.action_version !== action.version) {
    throw new Error('Task changed. Refresh and review the current plan.');
  }
  if (typeof preview.approval_hash !== 'string' || !preview.approval_hash.trim()) {
    throw new Error('Unable to verify the current plan. Refresh and try again.');
  }
  return { approvalHash: preview.approval_hash, selection, ...(notice ? { notice } : {}) };
}
