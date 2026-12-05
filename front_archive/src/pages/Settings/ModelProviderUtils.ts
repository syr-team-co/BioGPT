import type { ModelProviderPreset, ModelProviderSetting, ModelProviderTestVO, ModelRouteSetting } from '../../apis/type';

export function providerDraft(preset: ModelProviderPreset): ModelProviderSetting {
  return {
    display_name: preset.label, provider_family: preset.id, provider_type: preset.provider_type,
    base_url: preset.base_url, api_key_source: preset.auth !== 'api_key' ? 'none' : 'secret',
    api_key_env: preset.api_key_env, oauth_auth_file: preset.auth === 'oauth' ? 'instance/codex/auth.json' : '',
    api_version: '', enabled: true, has_api_key: false, api_key: '', test_model: '',
    claude_config_dir: preset.auth === 'cli' ? 'instance/claude-code' : '',
  };
}

// Mirrors the backend rule (model_provider_registry.missing_base_url): without a Base URL the OpenAI SDK
// would fall back to api.openai.com, so only a connection explicitly declared as OpenAI may leave it blank.
export function needsEndpoint(provider: ModelProviderSetting): boolean {
  const kind = provider.provider_type || 'openai_compatible';
  if (kind !== 'openai_compatible' && kind !== 'azure_openai') return false;
  return kind === 'azure_openai' || provider.provider_family !== 'openai';
}

export function testModel(provider: ModelProviderSetting, route?: ModelRouteSetting): string {
  return (provider.test_model || route?.model || '').trim();
}

export function canUseTest(result: ModelProviderTestVO | null | undefined, model: string): boolean {
  return Boolean(result?.ok && model && result.requested_model === model
    && result.capabilities?.chat === 'verified' && result.capabilities?.tool_calls === 'verified');
}

export function selectionForProvider(route: ModelRouteSetting, providerId: string, provider?: ModelProviderSetting): ModelRouteSetting {
  return { ...route, provider_id: providerId, enabled: true,
    model: route.provider_id === providerId ? route.model : (provider?.test_model || '') };
}

// Client-only stale-response key. Never put this string in logs or send it back
// to the server: drafts can include a not-yet-saved secret.
export function probeKey(provider: ModelProviderSetting, model: string, vision: boolean): string {
  return JSON.stringify([provider.provider_type, provider.base_url, provider.api_version,
    provider.api_key_source, provider.api_key_env, provider.api_key, provider.clear_api_key,
    provider.oauth_auth_file, provider.claude_config_dir, provider.command, model, vision]);
}
