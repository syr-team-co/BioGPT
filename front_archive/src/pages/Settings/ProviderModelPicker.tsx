import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AutoComplete, Button, Space, Typography } from 'antd';
import apis from '../../apis';
import type { ModelProviderSetting } from '../../apis/type';
import CodexModelPicker from './CodexModelPicker';
import { needsEndpoint } from './ModelProviderUtils';

export default function ProviderModelPicker({ providerId, provider, value, onChange, suggestions = [], disabled = false, refreshKey = 0 }: {
  providerId: string; provider: ModelProviderSetting; value: string; onChange: (value: string) => void;
  suggestions?: string[]; disabled?: boolean; refreshKey?: number;
}) {
  const [models, setModels] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [hints, setHints] = useState<string[]>([]);
  const epoch = useRef(0);
  const liveProvider = useRef(provider);
  liveProvider.current = provider;
  const refresh = useCallback(async () => {
    const requestEpoch = ++epoch.current;
    setLoading(true); setError('');
    try {
      const response = await apis.discoverProviderModels({provider_id: providerId, provider: liveProvider.current});
      if (requestEpoch !== epoch.current) return;
      const data = response.data;
      setModels((data?.models || []).map(item => typeof item === 'string' ? item : item.id));
      setHints(data?.suggestions || []);
      setError(data?.error || '');
    } catch {
      if (requestEpoch === epoch.current) setError('Catalog unavailable. You can still enter a Model ID.');
    } finally { if (requestEpoch === epoch.current) setLoading(false); }
  }, [providerId]);
  useEffect(() => {
    epoch.current += 1; setModels([]); setHints([]); setError(''); setLoading(false); setSearch('');
    const canDiscover = (provider.provider_type === 'claude_code' || provider.has_api_key || Boolean(provider.api_key?.trim()))
      && !(needsEndpoint(provider) && !String(provider.base_url || '').trim());
    const timer = canDiscover && provider.provider_type !== 'openai_codex_oauth' && !provider.clear_api_key
      ? window.setTimeout(() => void refresh(), 600) : undefined;
    return () => { if (timer !== undefined) window.clearTimeout(timer); epoch.current += 1; };
  }, [providerId, provider.provider_type, provider.base_url, provider.api_key_source, provider.has_api_key,
      provider.api_key_env, provider.api_key, provider.clear_api_key, provider.claude_config_dir, provider.command, refreshKey, refresh]);
  if (provider.provider_type === 'openai_codex_oauth') return <CodexModelPicker
    providerId={providerId} provider={provider} refreshKey={refreshKey} value={value} onChange={onChange} disabled={disabled} />;
  const options = [...new Set([value, ...models, ...suggestions, ...hints].filter(Boolean))].map(model => ({
    value: model, label: model + (!models.includes(model) ? ' (not verified)' : ' (catalog)')
  }));
  return <div>
    <Space.Compact style={{width:'100%'}}>
      <AutoComplete data-bio-help="settings.modelId" aria-label="Model ID" value={value} options={options} onChange={onChange} disabled={disabled}
        style={{width:'100%'}} placeholder="Choose or enter a Model ID"
        onFocus={() => setSearch('')} onSearch={setSearch} onSelect={() => setSearch('')}
        filterOption={(_, option) => String(option?.value || '').toLowerCase().includes(search.toLowerCase())} />
      <Button data-bio-help="settings.catalog" loading={loading} disabled={disabled} onClick={refresh}>Refresh catalog</Button>
    </Space.Compact>
    <Typography.Text type="secondary" style={{fontSize:12}}>
      {error || 'A catalog is not proof of access. Test the selected model before using it.'}
    </Typography.Text>
  </div>;
}
