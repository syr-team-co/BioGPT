import axios from "./base"
import {
  AppSettingsVO, AppSettingsPatch, CreateNewFolderDTO, DeleteFileFolderDTO, FilePreviewVO, FileSystemVO, FileUploadDTO, CodexOAuthLoginStatusVO, ModelProviderSetting, ModelProviderTestVO, ModelProviderPreset, ModelCatalogVO, SavedModelsVO, SaveModelDTO, NetworkProxyTestVO, SetWorkDirDTO, SystemUpdateInfoVO, SystemUpdateStatusVO, WorkflowPlan, WorkflowReference, WorkDirVO
} from "./type";

export const apisReal = {
  generateWorkflowPlan: (data: { userInput: string }) => axios.post<WorkflowPlan>('/api/workflow/plan', data),
  saveWorkflowReference: (data: { plan: WorkflowPlan; workflow_id?: string; source?: Record<string, any>; source_figures?: string[] }) =>
    axios.post<WorkflowReference>('/api/workflow/references', data),
  importWorkflowReference: (data: { folder: string; workflow_id: string; version?: number; selected_step_ids?: string[]; import_mode?: string }) =>
    axios.post<{ reference: Record<string, any>; plan: Record<string, any> }>('/api/workflow/references/import', data),
  /**
   * /api/files GET
   */
  getFileDirs: (path: string, signal: AbortSignal) =>
    axios.get<FileSystemVO & {workDir: string}>('/api/files/children', { params: { path }, signal, timeout: 15000 }),
  /**
   * /api/files/preview GET
   */
  getFilePreview: (name: string, path: string, signal?: AbortSignal) =>
    axios.get<FilePreviewVO>(
      `/api/files/preview?name=${encodeURIComponent(name)}&path=${encodeURIComponent(path)}`,
      { signal },
    ),

  saveNotes: (path: string, notes: string) => axios.post('/api/files/save_notes', { path, notes }),
  saveFigNotes: (path: string, figNotesMarkdown: string) => axios.post('/api/files/save_fig_notes', { path, figNotesMarkdown }),

  /**
   * /api/files/upload POST
   */
  uploadFile: (data: FileUploadDTO) => axios.postForm('/api/files/upload', data),
  /**
   * /api/files/newFolder POST
   */
  createNewFolder: (data: CreateNewFolderDTO) => axios.post('/api/files/newFolder', data),
  /**
   * /api/files/delete POST
   */
  deleteFileFolder: (data: DeleteFileFolderDTO) => axios.post('/api/files/delete', data),
  /**
   * /api/files/workDir POST
   */
  setWorkDir: (data: SetWorkDirDTO) => axios.post('/api/files/workDir', data),
  /**
   * /api/files/workDir GET
   */
  getWorkDir: () => axios.get<WorkDirVO>('/api/files/workDir'),
  /**
   * /api/settings GET
   */
  getAppSettings: () => axios.get<AppSettingsVO>('/api/settings'),
  /**
   * /api/settings PUT
   */
  updateAppSettings: (data: AppSettingsPatch) => axios.put<AppSettingsVO>('/api/settings', data),
  /**
   * /api/settings/reset POST
   */
  resetAppSettings: () => axios.post<AppSettingsVO>('/api/settings/reset'),
  /**
   * /api/settings/model-providers/test POST
   */
  testModelProvider: (data: { provider_id?: string; provider: Partial<ModelProviderSetting>; api_key?: string; model?: string; test_vision?: boolean }) =>
    axios.post<ModelProviderTestVO>('/api/settings/model-providers/test', data, { timeout: 240000 }),
  modelProviderCatalog: () => axios.get<ModelProviderPreset[]>('/api/settings/model-providers/catalog'),
  savedModels: () => axios.get<SavedModelsVO>('/api/settings/models'),
  verifyAndSaveModel: (data: SaveModelDTO) => axios.post<SavedModelsVO & {saved: boolean; result: ModelProviderTestVO}>(
    '/api/settings/models/verify-and-save', data, {timeout: 240000}),
  setDefaultSavedModel: (id: string) => axios.post<SavedModelsVO>(`/api/settings/models/${encodeURIComponent(id)}/default`),
  setDefaultModelEnabled: (enabled: boolean) => axios.post<SavedModelsVO>('/api/settings/models/default-enabled', {enabled}),
  removeSavedModel: (id: string) => axios.delete<SavedModelsVO>(`/api/settings/models/${encodeURIComponent(id)}`),
  discoverProviderModels: (data: { provider_id: string; provider: Partial<ModelProviderSetting> }) =>
    axios.post<ModelCatalogVO>('/api/settings/model-providers/models', data, { timeout: 55000 }),
  /**
   * /api/settings/network-proxy/test POST
   */
  testNetworkProxy: (data: { proxy_url?: string }) =>
    axios.post<NetworkProxyTestVO>('/api/settings/network-proxy/test', data, { timeout: 20000 }),
  /**
   * /api/settings/model-providers/codex-oauth/login POST
   */
  startCodexOAuthLogin: (data: { provider_id?: string; provider?: Partial<ModelProviderSetting> }) =>
    axios.post<CodexOAuthLoginStatusVO>('/api/settings/model-providers/codex-oauth/login', data),
  claudeCodeAuth: (operation: 'login' | 'status' | 'logout', data: {provider_id: string; provider: Partial<ModelProviderSetting>}) =>
    axios.post<CodexOAuthLoginStatusVO>(`/api/settings/model-providers/claude-code/${operation}`, data, {timeout: 25000}),
  claudeCodeLoginStatus: (sessionId: string) =>
    axios.get<CodexOAuthLoginStatusVO>(`/api/settings/model-providers/claude-code/login/${encodeURIComponent(sessionId)}`),
  claudeCodeLoginControl: (sessionId: string, operation: 'cancel' | 'code', code?: string) =>
    axios.post<CodexOAuthLoginStatusVO>(`/api/settings/model-providers/claude-code/login/${encodeURIComponent(sessionId)}/${operation}`, code ? {code} : {}),
  /**
   * /api/settings/model-providers/codex-oauth/login/:session_id GET
   */
  getCodexOAuthLoginStatus: (sessionId: string) =>
    axios.get<CodexOAuthLoginStatusVO>(`/api/settings/model-providers/codex-oauth/login/${encodeURIComponent(sessionId)}`),
  /**
   * /api/settings/model-providers/codex-oauth/login/:session_id/cancel POST
   */
  cancelCodexOAuthLogin: (sessionId: string) =>
    axios.post<CodexOAuthLoginStatusVO>(`/api/settings/model-providers/codex-oauth/login/${encodeURIComponent(sessionId)}/cancel`),
  /**
   * /api/settings/model-providers/codex-oauth/logout POST
   */
  logoutCodexOAuth: (data: { provider_id?: string; provider?: Partial<ModelProviderSetting> }) =>
    axios.post<CodexOAuthLoginStatusVO>('/api/settings/model-providers/codex-oauth/logout', data),
  /**
   * /api/system/update/check GET
   */
  checkSystemUpdate: (fetch = true) => axios.get<SystemUpdateInfoVO>(
    `/api/system/update/check?fetch=${fetch ? '1' : '0'}`,
    { timeout: fetch ? 20000 : 8000 },
  ),
  /**
   * /api/system/update POST
   */
  startSystemUpdate: () => axios.post<SystemUpdateStatusVO>('/api/system/update'),
  /**
   * /api/system/update/status GET
   */
  getSystemUpdateStatus: () => axios.get<SystemUpdateStatusVO>('/api/system/update/status')
}

export default apisReal
