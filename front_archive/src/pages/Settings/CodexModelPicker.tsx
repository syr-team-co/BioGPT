import React, { useEffect, useState } from 'react';
import { AutoComplete, Button, Space, Typography } from 'antd';
import apis from '../../apis';
import type { ModelProviderSetting } from '../../apis/type';

type CatalogModel = { id: string; label: string; source: string };

export function codexModelOptions(models: CatalogModel[], value: string, retiredModels: string[]) {
  const options = models.filter(model => !retiredModels.includes(model.id)).map(model => ({
    value: model.id, disabled: false,
    label: `${model.label} · ${model.id} ${model.source === 'local_cache' ? '(local catalog)' : '(suggested)'}`,
  }));
  if (value && !options.some(option => option.value === value)) options.unshift({
    value, disabled: retiredModels.includes(value),
    label: `${value} ${retiredModels.includes(value) ? '(retired for ChatGPT sign-in)' : '(current configuration)'}`,
  });
  return options;
}

export default function CodexModelPicker({ providerId, provider, refreshKey = 0, value, onChange, disabled = false, label = "Model version" }: {
  providerId: string; value: string; onChange: (value: string) => void; disabled?: boolean; label?: string;
  provider?: ModelProviderSetting; refreshKey?: number;
}) {
  const [models, setModels] = useState<CatalogModel[]>([]);
  const [retiredModels, setRetiredModels] = useState<string[]>([]);
  const [recommendedModel, setRecommendedModel] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [error, setError] = useState('');
  const [fetchedAt, setFetchedAt] = useState<string>();
  useEffect(() => {
    const controller = new AbortController();
    let disposed = false;
    setLoading(true); setError(''); setModels([]); setFetchedAt(undefined);
    setRetiredModels([]); setRecommendedModel('');
    const timeout = window.setTimeout(() => controller.abort(), 8000);
    const base = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
    const request = provider
      ? apis.discoverProviderModels({provider_id: providerId, provider}).then(res => ({ok:true, json:async () => res}))
      : fetch(`${base}/api/settings/model-providers/codex-oauth/models?${new URLSearchParams({ provider_id: providerId })}`, { signal: controller.signal });
    request
      .then(async (response) => {
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error("Unable to load catalog");
        if (!disposed) {
          setModels((payload.data.models || []).map((item: string | Partial<CatalogModel>) => typeof item === 'string'
            ? {id:item, label:item, source:'suggested'}
            : {id:item.id || '', label:item.label || item.id || '', source:item.source || 'suggested'}));
          setFetchedAt(payload.data.cache_fetched_at || undefined);
          setRetiredModels(payload.data.retired_models || []);
          setRecommendedModel(payload.data.recommended_model || '');
        }
      })
      .catch(() => { if (!disposed) setError("Catalog unavailable. Enter a Model ID manually, then verify and save."); })
      .finally(() => { window.clearTimeout(timeout); if (!disposed) setLoading(false); });
    return () => { disposed = true; controller.abort(); window.clearTimeout(timeout); };
  }, [providerId, provider?.oauth_auth_file, provider?.command, refreshKey, refresh]);
  const options = codexModelOptions(models, value, retiredModels);
  return <div>
    <Space.Compact style={{ width: '100%' }}>
      <AutoComplete data-bio-help="settings.modelId" aria-label={label} value={value} disabled={disabled} style={{ width: '100%' }}
        options={options} onChange={onChange} placeholder="Select a model version or enter a Model ID"
        onFocus={() => setSearch('')} onSearch={setSearch} onSelect={() => setSearch('')}
        filterOption={(_, option) => String(option?.value || '').toLowerCase().includes(search.toLowerCase())} />
      <Button data-bio-help="settings.catalog" loading={loading} disabled={disabled} onClick={() => setRefresh((old) => old + 1)}>Refresh catalog</Button>
    </Space.Compact>
    {retiredModels.includes(value) ? <Typography.Text type="warning" style={{display:'block', marginTop:5}}>
      {value} has retired from Codex with ChatGPT sign-in. Verify an available model{recommendedModel ? ` such as ${recommendedModel}` : ''}, then use it and Save. API-key access is separate.
    </Typography.Text> : null}
    <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 5 }}>
      {error || "Catalog entries are suggestions, not proof of account access. Enter another Model ID and use Verify model to test it."}
      {fetchedAt ? ` Cached on: ${fetchedAt.slice(0, 10)}.` : ''}
    </Typography.Text>
  </div>;
}
