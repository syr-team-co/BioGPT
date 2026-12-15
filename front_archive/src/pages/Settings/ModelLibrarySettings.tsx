import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Card, Checkbox, Empty, Form, Input, Modal, Select, Space, Spin, Switch, Tag, Typography, message } from 'antd';
import { CheckCircleOutlined, DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import apis from '../../apis';
import type { ModelProviderPreset, ModelProviderSetting, ModelProviderTestVO, SavedModel, SavedModelsVO } from '../../apis/type';
import ProviderModelPicker from './ProviderModelPicker';
import ClaudeCodeLogin from './ClaudeCodeLogin';
import CodexConnectionLogin from './CodexConnectionLogin';
import { needsEndpoint, providerDraft } from './ModelProviderUtils';
import { ProbeSummary } from './ModelProviderSettings';

type Draft = {id?: string; choice: string; provider_id: string; provider: ModelProviderSetting;
  model: string; name: string; test_vision: boolean};

function errorText(error: unknown): string {
  const value = error as {data?: {msg?: string}; response?: {data?: {msg?: string}}; message?: string};
  return value?.data?.msg || value?.response?.data?.msg || value?.message || 'The operation could not complete. Please retry.';
}

export function SavedModelCard({model, busy, defaultEnabled, onEdit, onDefault, onRemove}: {
  model: SavedModel; busy: boolean; defaultEnabled: boolean;
  onEdit: () => void; onDefault: () => void; onRemove: () => void;
}) {
  const status = model.verification_status;
  return <Card size="small" className={`saved-model-card${model.is_default ? ' saved-model-card--default' : ''}`}>
    <div className="saved-model-card__main">
      <div className="saved-model-card__identity">
        <Space wrap><Typography.Text strong>{model.name}</Typography.Text>
          {model.is_default ? <Tag color="blue">{defaultEnabled ? 'Default' : 'Default · disabled'}</Tag> : null}
          <Tag data-bio-help="settings.verified" color={status === 'verified' ? 'green' : status === 'stale' || status === 'failed' ? 'orange' : 'default'}>
            {status === 'verified' ? 'Verified' : status === 'stale' ? 'Connection changed · verify again' : status === 'failed' ? 'Verification failed' :
              model.legacy ? 'Verification not recorded' : 'Not verified yet'}</Tag>
        </Space>
        <Typography.Paragraph className="saved-model-card__model" copyable>{model.model}</Typography.Paragraph>
        <Typography.Text type="secondary">{model.provider_name} · {model.provider_type === 'claude_code' ? 'Claude Code login'
          : model.provider_type === 'openai_codex_oauth' ? 'Codex login' : 'API key'}</Typography.Text>
        {status === 'verified' ? <div><Tag>Text + Tool Calls passed</Tag>
          <Tag color={model.verification?.capabilities?.vision === 'verified' ? 'green' :
            model.verification?.capabilities?.vision === 'failed' ? 'orange' : 'default'}>
            {model.verification?.capabilities?.vision === 'verified' ? 'Images passed' :
              model.verification?.capabilities?.vision === 'failed' ? 'Image test failed' : 'Images not tested'}</Tag></div> : null}
        {model.verified_at ? <div><Typography.Text type="secondary">Last checked: {new Date(model.verified_at).toLocaleString()}</Typography.Text></div> : null}
      </div>
      <Space wrap className="saved-model-card__actions">
        <Button data-bio-help="settings.setDefault" type={model.is_default ? 'default' : 'primary'} icon={<CheckCircleOutlined />} disabled={busy ||
          status !== 'verified' || !model.enabled || (model.is_default && defaultEnabled)} onClick={onDefault}>
          {model.is_default && defaultEnabled ? 'Current default' : 'Set as default'}</Button>
        <Button data-bio-help="settings.editModel" icon={<EditOutlined />} disabled={busy} onClick={onEdit}>{status === 'verified' ? 'Edit' : 'Verify / Edit'}</Button>
        <Button data-bio-help="settings.deleteModel" danger icon={<DeleteOutlined />} disabled={busy || model.is_default} onClick={onRemove}>Delete</Button>
      </Space>
    </div>
  </Card>;
}

export default function ModelLibrarySettings({presets, onChanged}: {
  presets: ModelProviderPreset[]; onChanged: (data: SavedModelsVO) => void;
}) {
  const [data, setData] = useState<SavedModelsVO | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [authBusy, setAuthBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [result, setResult] = useState<ModelProviderTestVO | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [dialogError, setDialogError] = useState('');
  const apply = (next: SavedModelsVO) => { setData(next); onChanged(next); };
  const load = async () => {
    setLoading(true); setError('');
    try { const res = await apis.savedModels(); setData(res.data); }
    catch (e) { setError(errorText(e)); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); }, []); // Each Settings visit reloads persisted verification.
  const authChanged = useCallback(() => { setRefreshKey(old => old + 1); setResult(null); }, []);
  const close = () => { setOpen(false); setDraft(null); void load(); };
  const update = <K extends keyof ModelProviderSetting>(key: K, value: ModelProviderSetting[K]) => {
    setDraft(old => old && ({...old, provider:{...old.provider, [key]:value}})); setResult(null);
  };
  const choose = (choice: string) => {
    const preset = choice.startsWith('new:') ? presets.find(p => 'new:' + p.id === choice) : undefined;
    const provider = preset ? providerDraft(preset) : data?.providers[choice];
    if (!provider) return;
    setDraft({choice, provider_id:preset ? `${preset.id}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2,10)}` : choice,
      provider:{...provider, api_key:'', clear_api_key:false}, model:'', name:'', test_vision:true});
    setResult(null); setDialogError('');
  };
  const edit = (model: SavedModel) => {
    const provider = data?.providers[model.provider_id];
    if (!provider) { message.warning('This connection is missing. Add the model again with a new connection.'); return; }
    setDraft({id:model.id, choice:model.provider_id, provider_id:model.provider_id,
      provider:{...provider, api_key:'', clear_api_key:false}, model:model.model, name:model.name,
      test_vision:model.verification?.capabilities?.vision === 'verified'});
    setResult(null); setDialogError(''); setOpen(true);
  };
  const save = async () => {
    if (!draft) return;
    setBusy(true); setDialogError(''); setResult(null);
    try {
      const res = await apis.verifyAndSaveModel({id:draft.id, name:draft.name.trim() || draft.model.trim(),
        model:draft.model.trim(), provider_id:draft.provider_id, provider:draft.provider, test_vision:draft.test_vision});
      setResult(res.data.result);
      if (!res.data.saved) return;
      apply(res.data); setOpen(false); setDraft(null);
      message.success('Model verified and saved. Your default model has not changed.');
    } catch (e) { setDialogError(errorText(e)); }
    finally { setBusy(false); }
  };
  const makeDefault = async (model: SavedModel) => {
    setBusy(true);
    try { const res = await apis.setDefaultSavedModel(model.id); apply(res.data); message.success(`Default model: ${model.name}`); }
    catch (e) { message.error(errorText(e)); }
    finally { setBusy(false); }
  };
  const remove = (model: SavedModel) => Modal.confirm({title:`Delete ${model.name}?`,
    content:'Only this saved model entry is removed. Credentials, project files and running Tasks are not deleted.',
    okText:'Delete model', okButtonProps:{danger:true}, onOk:async () => {
      setBusy(true);
      try { const res = await apis.removeSavedModel(model.id); apply(res.data); }
      catch (e) { message.error(errorText(e)); throw e; }
      finally { setBusy(false); }
    }});
  const current = data?.models.find(m => m.is_default);
  const p = draft?.provider;
  const cli = p?.provider_type === 'claude_code', oauth = p?.provider_type === 'openai_codex_oauth';
  // OpenAI-compatible connections need an explicit endpoint: keep the Base URL visible (presets pre-fill it)
  // instead of hiding it in Advanced, and never verify while it is blank.
  const customEndpoint = Boolean(p) && !cli && !oauth && needsEndpoint(p!);
  const baseUrlMissing = customEndpoint && !String(p?.base_url || '').trim();
  return <Card title="AI Models" extra={<Space wrap>
    <Button data-bio-help="settings.refreshModels" icon={<ReloadOutlined />} disabled={busy || open} loading={loading} onClick={() => void load()}>Refresh</Button>
    <Button data-bio-help="settings.addModel" type="primary" icon={<PlusOutlined />} disabled={loading || busy} onClick={() => {
      setDraft(null); setResult(null); setDialogError(''); setOpen(true);
    }}>Add model</Button>
  </Space>}>
    <div className="model-library-default"><div><Typography.Text type="secondary">Default model</Typography.Text>
      <div><Typography.Text strong>{current?.name || data?.default_route.model || 'None selected'}</Typography.Text>
        {current ? <Typography.Text type="secondary"> · {current.provider_name}</Typography.Text> : null}</div></div>
    <Space><Tag color="blue">Shared across Specialists</Tag><Switch data-bio-help="settings.enableDefault" aria-label="Enable default model"
      checked={data?.default_route.enabled !== false} loading={busy} disabled={!data || open || loading} onChange={async enabled => {
        setBusy(true);
        try { const res = await apis.setDefaultModelEnabled(enabled); apply(res.data); }
        catch (e) { message.error(errorText(e)); }
        finally { setBusy(false); }
      }} /></Space>
    </div>
    <Typography.Paragraph type="secondary">Verify and save models, then switch with Set as default.
      Specialist Chat, Manage and new Task Agents share this choice. Active Runs keep their model binding.</Typography.Paragraph>
    {error ? <Alert showIcon type="error" message={error} style={{marginBottom:16}} /> : null}
    {loading && !data ? <Spin /> : <Space direction="vertical" size={12} style={{width:'100%'}}>
      {(data?.models || []).map(model => <SavedModelCard key={model.id} model={model} busy={busy || loading}
        defaultEnabled={data?.default_route.enabled !== false} onEdit={() => edit(model)}
        onDefault={() => void makeDefault(model)} onRemove={() => remove(model)} />)}
      {data && !data.models.length ? <Empty description="No saved models. Add a connection and model to get started." /> : null}
    </Space>}
    <Modal title={draft?.id ? 'Edit model' : 'Add model'} open={open} width={760} destroyOnClose
      maskClosable={false} closable={!busy && !authBusy} onCancel={close}
      footer={<Space><Button disabled={busy || authBusy} onClick={close}>Cancel</Button>
        <Button data-bio-help="settings.verify" type="primary" loading={busy} disabled={!draft?.model.trim() || busy || authBusy || baseUrlMissing} onClick={() => void save()}>
          {busy ? 'Verifying text and tools…' : 'Verify and save'}</Button></Space>}>
      <Typography.Paragraph type="secondary">Choose a connection, sign in or enter an API key, then select a model.
        Verification sends small synthetic prompts, may incur usage, and never reads project data. Saving does not switch your default.</Typography.Paragraph>
      <Form layout="vertical">
        <Form.Item label="Connection"><Select data-bio-help="settings.connection" aria-label="Model connection" placeholder="Choose a saved connection or add a provider"
          showSearch optionFilterProp="label"
          disabled={busy || authBusy || Boolean(draft?.id)} value={draft?.choice} onChange={choose}
          options={[{label:'Saved connections', options:Object.entries(data?.providers || {}).map(([id, v]) => ({value:id,label:v.display_name}))},
            {label:'New connection', options:presets.map(preset => ({value:'new:' + preset.id,label:preset.label}))}]} /></Form.Item>
        {p && draft ? <>
          {customEndpoint ? <Form.Item label="Base URL" required validateStatus={baseUrlMissing ? 'warning' : undefined}
            help={baseUrlMissing ? "Required. Copy the OpenAI-compatible API address from your provider's documentation; it usually ends with /v1."
              : 'The OpenAI-compatible API address of this provider.'}>
            <Input data-bio-help="settings.endpoint" aria-label="Provider Base URL" disabled={busy} value={p.base_url} placeholder="https://api.example.com/v1"
              onChange={e => update('base_url', e.target.value)} /></Form.Item> : null}
          <div className="model-library-auth">
            {cli ? <ClaudeCodeLogin key={draft.provider_id} providerId={draft.provider_id} provider={p} disabled={busy}
              onAuthChange={authChanged} onLoginState={setAuthBusy} /> : oauth ? <CodexConnectionLogin
              key={draft.provider_id} providerId={draft.provider_id} provider={p} disabled={busy} onChanged={authChanged} onBusy={setAuthBusy} />
              : p.api_key_source === 'env' ? <Alert type="info" message={`Using environment variable: ${p.api_key_env || 'not set'}`}
                description="Change the credential source in Advanced connection settings to enter an API key instead." />
              : <Form.Item label="API key"><Input.Password data-bio-help="settings.key" aria-label="Provider API key" autoComplete="off" disabled={busy}
                value={p.api_key || ''} placeholder={p.has_api_key ? 'Leave blank to keep the saved key' : 'Enter your API key'}
                onChange={e => update('api_key', e.target.value)} /></Form.Item>}
            {p.provider_type === 'gemini' ? <Typography.Paragraph type="secondary">
              Use a Google AI Studio API key. Verification checks text and two sequential Tool Calls;
              image input is tested separately. No Google password or CLI login is required.
            </Typography.Paragraph> : null}
          </div>
          <Form.Item label="Model"><ProviderModelPicker providerId={draft.provider_id} provider={p} value={draft.model}
            disabled={busy || authBusy} refreshKey={refreshKey} suggestions={presets.find(s => s.id === p.provider_family)?.models || []}
            onChange={model => {setDraft(old => old && ({...old, model})); setResult(null);}} /></Form.Item>
          <Form.Item label="Display name (optional)"><Input data-bio-help="settings.alias" value={draft.name} disabled={busy} placeholder={draft.model || 'A name for your model'}
            onChange={e => setDraft(old => old && ({...old, name:e.target.value}))} /></Form.Item>
          <Checkbox data-bio-help="settings.vision" disabled={busy || authBusy} checked={draft.test_vision} onChange={e => {
            setDraft(old => old && ({...old, test_vision:e.target.checked})); setResult(null);
          }}>Also test image input</Checkbox>
          <details className="model-library-advanced"><summary data-bio-help="settings.advanced">Advanced connection settings</summary>
            <Typography.Paragraph type="secondary">Changes affect other models using this connection and require re-verification.
              Credential changes can affect active requests.
              Saved keys stay in the backend secret store; leave the key blank to keep it.</Typography.Paragraph>
            <div className="settings-grid">
              <Form.Item label="Connection name"><Input data-bio-help="settings.connectionName" disabled={busy || authBusy} value={p.display_name} onChange={e => update('display_name', e.target.value)} /></Form.Item>
              <Form.Item label="Enable connection"><Switch data-bio-help="settings.enableConnection" disabled={busy || authBusy} checked={p.enabled} onChange={value => update('enabled', value)} /></Form.Item>
              <Form.Item label="Protocol">{cli || oauth ? <Input disabled value={p.provider_type} />
                : <Select data-bio-help="settings.protocol" disabled={busy} value={p.provider_type} onChange={value => update('provider_type', value)} options={[
                  {value:'openai_compatible',label:'OpenAI-compatible API'}, {value:'anthropic',label:'Anthropic Messages API'},
                  {value:'gemini',label:'Google Gemini API'},
                  {value:'azure_openai',label:'Azure OpenAI'},
                ]} />}</Form.Item>
              {!cli && !oauth ? <>
                {!customEndpoint ? <Form.Item label="Base URL"><Input data-bio-help="settings.endpoint" disabled={busy} value={p.base_url} onChange={e => update('base_url', e.target.value)} /></Form.Item> : null}
                <Form.Item label="Credential source"><Select data-bio-help="settings.keySource" disabled={busy} value={p.api_key_source} onChange={v => update('api_key_source', v)}
                  options={[{value:'secret',label:'Saved API key'},{value:'env',label:'Environment variable'}]} /></Form.Item>
                {p.api_key_source === 'env' ? <Form.Item label="Environment variable"><Input data-bio-help="settings.keyVariable" disabled={busy} value={p.api_key_env} onChange={e => update('api_key_env', e.target.value)} /></Form.Item> : null}
                {p.provider_type === 'azure_openai' ? <Form.Item label="API version"><Input data-bio-help="settings.apiVersion" disabled={busy} value={p.api_version} onChange={e => update('api_version', e.target.value)} /></Form.Item> : null}
              </> : cli ? <>
                <Form.Item label="CLI configuration directory"><Input data-bio-help="settings.cliDirectory" disabled={busy || authBusy} value={p.claude_config_dir} onChange={e => update('claude_config_dir', e.target.value)} /></Form.Item>
                <Form.Item label="CLI executable"><Input data-bio-help="settings.cliCommand" disabled={busy || authBusy} value={p.command} placeholder="claude" onChange={e => update('command', e.target.value)} /></Form.Item>
              </> : <Form.Item label="OAuth auth file"><Input data-bio-help="settings.authPath" disabled={busy || authBusy} value={p.oauth_auth_file} onChange={e => update('oauth_auth_file', e.target.value)} /></Form.Item>}
            </div>
          </details>
        </> : null}
      </Form>
      {busy ? <Alert type="info" showIcon message="Checking text replies and a harmless Tool Call round trip. This can take a few minutes." style={{marginTop:12}} /> : null}
      {result ? <div style={{marginTop:12}}><ProbeSummary result={result} /></div> : null}
      {dialogError ? <Alert type="error" showIcon message={dialogError} style={{marginTop:12}} /> : null}
    </Modal>
  </Card>;
}
