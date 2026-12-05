import React from 'react';
import { Alert, Button, Card, Checkbox, Dropdown, Form, Input, Select, Space, Switch, Tag, Typography } from 'antd';
import { PlusOutlined, SaveOutlined } from '@ant-design/icons';
import type { CodexOAuthLoginStatusVO, ModelProviderPreset, ModelProviderSetting, ModelProvidersSettings,
  ModelProviderTestVO, ModelRouteSetting } from '../../apis/type';
import ProviderModelPicker from './ProviderModelPicker';
import ClaudeCodeLogin from './ClaudeCodeLogin';
import { canUseTest, testModel } from './ModelProviderUtils';

type Props = {
  providers: ModelProvidersSettings; presets: ModelProviderPreset[]; route: ModelRouteSetting;
  savedRoute?: ModelRouteSetting; saving: boolean; testingId: string; results: Record<string, ModelProviderTestVO | null>;
  vision: Record<string, boolean>; loginStatuses: Record<string, CodexOAuthLoginStatusVO | null>;
  loginStartingId: string; logoutId: string; fixedIds: Set<string>;
  onAdd: (preset: ModelProviderPreset) => void; onRemove: (id: string) => void; onSave: () => void;
  onField: <K extends keyof ModelProviderSetting>(id: string, field: K, value: ModelProviderSetting[K]) => void;
  onSelectProvider: (id: string) => void; onSelectModel: (model: string) => void; onUse: (id: string, model: string) => void;
  onEnabled: (enabled: boolean) => void;
  onTest: (id: string) => void; onVision: (id: string, checked: boolean) => void;
  onLogin: (id: string) => void; onLogout: (id: string) => void; onCancelLogin: (id: string) => void;
};

export function ProbeSummary({ result }: {result?: ModelProviderTestVO | null}) {
  if (!result) return <Typography.Text type="secondary">This model has not been tested in this Settings session.</Typography.Text>;
  const labels = {authentication:'Authentication', chat:'Chat', tool_calls:'Tool Calls', vision:'Images'};
  return <Alert showIcon type={result.ok ? (result.warning ? 'warning' : 'success') : 'error'}
    message={result.ok ? `Verified model: ${result.requested_model}` : 'Model verification failed'}
    description={<div><Space wrap>{Object.entries(labels).map(([key,label]) => {
      const state = result.capabilities?.[key as keyof typeof labels] || 'not_tested';
      return <Tag key={key} color={state === 'verified' ? 'green' : state === 'failed' ? 'red' : 'default'}>
        {label}: {state === 'not_tested' ? 'Not tested' : state === 'verified' ? 'Passed' : 'Failed'}</Tag>;
    })}</Space>{result.tool_protocol ? <div>Tool protocol: {result.tool_protocol}</div> : null}
      {result.hint ? <div><strong>{result.hint}</strong></div> : null}
      {result.error && result.error !== result.hint ? <div>{result.error}</div> : null}{result.warning ? <div>{result.warning}</div> : null}
      {result.error_code === 'token_invalidated' ? <div>Log out, sign in again, and retry the test.</div> : null}
    </div>} />;
}

export default function ModelProviderSettings(props: Props) {
  const [cliLoggingIn, setCliLoggingIn] = React.useState<Record<string, boolean>>({});
  const {providers, presets, route, savedRoute, saving} = props;
  const entries = Object.entries(providers);
  const active = providers[route?.provider_id || ''];
  const pending = savedRoute?.provider_id !== route?.provider_id || savedRoute?.model !== route?.model;
  return <Card title="AI Providers" extra={<Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={props.onSave}>Save</Button>}>
    <Card size="small" title="Default model" style={{marginBottom:16}} extra={<Switch aria-label="Enable default model" checked={route?.enabled}
      checkedChildren="On" unCheckedChildren="Off" onChange={props.onEnabled} />}>
      <Typography.Paragraph type="secondary">
        Signing in or verifying a provider does not select it. Choose a provider and model, then Save.
        The default is shared by Specialist Chat, Manage, and newly launched Task Agents. Active Runs keep their model binding.
      </Typography.Paragraph>
      <Space wrap style={{marginBottom:12}}><Tag color="blue">Saved default: {providers[savedRoute?.provider_id || '']?.display_name || savedRoute?.provider_id || 'None'} / {savedRoute?.model || 'None'}</Tag>
        {pending ? <Tag color="orange">Selection not saved</Tag> : null}</Space>
      <div className="settings-grid">
        <Form.Item label="Provider"><Select aria-label="Default model provider" value={route?.provider_id || undefined}
          options={entries.map(([id,p]) => ({value:id,label:p.display_name || id,disabled:!p.enabled}))}
          onChange={props.onSelectProvider} /></Form.Item>
        <Form.Item label="Model">{active ? <ProviderModelPicker providerId={route.provider_id} provider={active}
          value={route.model || ''} onChange={props.onSelectModel} disabled={saving}
          suggestions={presets.find(p => p.id === active.provider_family)?.models || []} /> : <Input disabled placeholder="Select a provider first" />}</Form.Item>
      </div>
    </Card>
    <Space style={{marginBottom:16}}><Typography.Title level={5} style={{margin:0}}>Provider profiles</Typography.Title>
      <Dropdown menu={{items:presets.map(p => ({key:p.id,label:p.label})),onClick:({key}) => {
        const preset = presets.find(p => p.id === key); if (preset) props.onAdd(preset);
      }}}><Button icon={<PlusOutlined />} disabled={saving || !presets.length}>Add provider</Button></Dropdown>
    </Space>
    <Typography.Paragraph type="secondary">Keys stay in the backend secret store. Leave a saved key blank to keep it.
      Explicit model tests use small synthetic prompts and may incur provider usage; they never read project data.</Typography.Paragraph>
    <Space direction="vertical" size={16} style={{width:'100%'}}>{entries.map(([id,p]) => {
      const model = testModel(p, route.provider_id === id ? route : undefined);
      const result = props.results[id];
      const oauth = p.provider_type === 'openai_codex_oauth';
      const cli = p.provider_type === 'claude_code';
      const login = props.loginStatuses[id];
      return <Card size="small" key={id} title={<Space wrap><span>{p.display_name || id}</span>
        {savedRoute?.provider_id === id ? <Tag color="blue">Current default</Tag> : null}
        <Tag>{cli ? 'Official CLI login' : oauth ? 'OAuth' : 'API key'}</Tag>
        {!cli ? <Tag color={p.has_api_key ? 'green' : 'default'}>{p.has_api_key ? 'Credentials configured' : 'Credentials missing'}</Tag> : null}</Space>}
        extra={<Space><Switch size="small" aria-label="Enable provider" checked={p.enabled} onChange={v => props.onField(id,'enabled',v)} />
          {!props.fixedIds.has(id) ? <Button danger size="small" disabled={savedRoute?.provider_id === id || route.provider_id === id}
            onClick={() => props.onRemove(id)}>Remove</Button> : null}</Space>}>
        {cli ? <ClaudeCodeLogin providerId={id} provider={p} onAuthChange={() => props.onField(id, 'has_api_key', false)}
          onLoginState={running => setCliLoggingIn(previous => previous[id] === running ? previous : {...previous,[id]:running})} /> : oauth ? <Space wrap style={{marginBottom:12}}>
          <Button onClick={() => props.onLogin(id)} loading={props.loginStartingId === id} disabled={login?.state === 'running'}>Sign in / Re-auth</Button>
          <Button danger onClick={() => props.onLogout(id)} loading={props.logoutId === id} disabled={login?.state === 'running'}>Logout</Button>
          {login?.state === 'running' ? <Button onClick={() => props.onCancelLogin(id)}>Cancel login</Button> : null}
        </Space> : <div className="settings-grid">
          <Form.Item label="Credentials"><Select value={p.api_key_source} onChange={v => props.onField(id,'api_key_source',v)}
            options={[{value:'secret',label:'Saved API key'},{value:'env',label:'Environment variable'}]} /></Form.Item>
          {p.api_key_source === 'env' ? <Form.Item label="Environment variable"><Input value={p.api_key_env}
            placeholder="PROVIDER_API_KEY" onChange={e => props.onField(id,'api_key_env',e.target.value)} /></Form.Item>
            : <Form.Item label="API key" style={{marginBottom:12}}><Input.Password value={p.api_key || ''}
              disabled={p.api_key_source !== 'secret'} placeholder={p.has_api_key ? 'Leave blank to keep the saved key' : 'Enter your API key'}
              onChange={e => props.onField(id,'api_key',e.target.value)} /></Form.Item>}
        </div>}
        {login ? <Alert style={{marginBottom:12}} showIcon type={login.state === 'error' ? 'error' : login.state === 'success' ? 'success' : 'info'}
          message={`Login: ${login.state}`} description={<div>
            {login.verification_url ? <Typography.Link href={login.verification_url} target="_blank" rel="noreferrer">Open official sign-in page</Typography.Link> : null}
            {(login.log_tail || []).slice(-6).map((line,index) => <div key={index}><code>{line}</code></div>)}
            {login.error}</div>} /> : null}
        {p.provider_type === 'anthropic' ? <Typography.Paragraph type="secondary">
          Claude API keys only. For subscription sign-in, add the separate Claude Code login provider.
        </Typography.Paragraph> : null}
        <Form.Item label="Test model" style={{marginBottom:12}}><ProviderModelPicker providerId={id} provider={p} value={model}
          onChange={v => props.onField(id,'test_model',v)} disabled={saving || props.testingId === id}
          suggestions={presets.find(preset => preset.id === p.provider_family)?.models || []} /></Form.Item>
        <Space wrap style={{marginBottom:12}}><Button onClick={() => props.onTest(id)} loading={props.testingId === id}
          disabled={!model || !p.enabled || login?.state === 'running' || cliLoggingIn[id] || Boolean(props.testingId && props.testingId !== id)}>Verify model</Button>
          <Checkbox checked={Boolean(props.vision[id])} disabled={props.testingId === id} onChange={e => props.onVision(id,e.target.checked)}>Test image input</Checkbox>
          <Button disabled={!canUseTest(result,model) || !p.enabled} onClick={() => props.onUse(id,model)}>Use this model</Button>
        </Space>
        <ProbeSummary result={result} />
        <details style={{marginTop:12}}><summary style={{cursor:'pointer'}}>Connection and credential settings</summary>
          <div className="settings-grid" style={{marginTop:12}}>
            <Form.Item label="Profile name"><Input value={p.display_name} onChange={e => props.onField(id,'display_name',e.target.value)} /></Form.Item>
            <Form.Item label="Protocol"><Select value={p.provider_type} disabled={id === 'default_openai_codex'} onChange={v => props.onField(id,'provider_type',v)} options={[
              {value:'openai_compatible',label:'OpenAI-compatible API'}, {value:'anthropic',label:'Anthropic Messages API'},
              {value:'gemini',label:'Google Gemini API'},
              {value:'openai_codex_oauth',label:'Codex OAuth'}, {value:'claude_code',label:'Official Claude Code CLI'}, {value:'azure_openai',label:'Azure OpenAI'}]} /></Form.Item>
            {!cli ? <Form.Item label="Base URL"><Input value={p.base_url} onChange={e => props.onField(id,'base_url',e.target.value)} /></Form.Item> : <>
              <Form.Item label="CLI configuration directory"><Input value={p.claude_config_dir} placeholder="instance/claude-code"
                onChange={e => props.onField(id,'claude_config_dir',e.target.value)} /></Form.Item>
              <Form.Item label="CLI executable (optional)"><Input value={p.command} placeholder="claude"
                onChange={e => props.onField(id,'command',e.target.value)} /></Form.Item>
            </>}
            {oauth ? <Form.Item label="OAuth auth file"><Input value={p.oauth_auth_file} onChange={e => props.onField(id,'oauth_auth_file',e.target.value)} /></Form.Item> : <>
              {!cli && p.api_key_source === 'secret' ? <Form.Item label="Clear saved key"><Checkbox checked={Boolean(p.clear_api_key)} onChange={e => props.onField(id,'clear_api_key',e.target.checked)}>Clear on Save</Checkbox></Form.Item> : null}
            </>}
            {p.provider_type === 'azure_openai' ? <Form.Item label="API version"><Input value={p.api_version} onChange={e => props.onField(id,'api_version',e.target.value)} /></Form.Item> : null}
          </div>
        </details>
      </Card>;
    })}</Space>
  </Card>;
}
