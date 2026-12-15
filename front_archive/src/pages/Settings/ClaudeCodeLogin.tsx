import React, { useEffect, useId, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Space, Tag, Typography } from 'antd';
import { ExportOutlined } from '@ant-design/icons';
import apis from '../../apis';
import type { CodexOAuthLoginStatusVO, ModelProviderSetting } from '../../apis/type';

export function ClaudeCodeSignInPrompt({verificationUrl, code, onCodeChange, onSubmit, disabled = false, submitting = false}: {
  verificationUrl?: string; code: string; onCodeChange: (code: string) => void;
  onSubmit: () => void; disabled?: boolean; submitting?: boolean;
}) {
  const inputId = useId();
  const hintId = `${inputId}-hint`;
  const isAddress = /^https?:\/\//i.test(code.trim());
  return <Alert type="info" showIcon message="Complete official Claude Code sign-in" description={
    <Space direction="vertical" size="middle" style={{width:'100%'}}>
      <div>
        <Typography.Paragraph strong style={{marginBottom:8}}>1. Open the official page and authorize</Typography.Paragraph>
        <Button data-bio-help="settings.claudeAuthorize" type="primary" size="large" icon={<ExportOutlined />} href={verificationUrl || undefined}
          target="_blank" rel="noopener noreferrer" disabled={!verificationUrl} loading={!verificationUrl}>
          {verificationUrl ? 'Open official sign-in page' : 'Preparing sign-in link…'}
        </Button>
        <Typography.Paragraph type="secondary" style={{margin:'8px 0 0'}}>
          Opens in a new tab. Complete Claude sign-in there, then return here.
        </Typography.Paragraph>
      </div>
      <div>
        <Typography.Paragraph strong style={{marginBottom:8}}>
          <label htmlFor={inputId}>2. Paste the authorization code shown on that page</label>
        </Typography.Paragraph>
        <Space.Compact style={{width:'100%'}}>
          <Input.Password data-bio-help="settings.claudeCode" id={inputId} aria-label="Claude Code authorization code" aria-describedby={hintId}
            aria-invalid={isAddress} status={isAddress ? 'error' : undefined} value={code}
            autoComplete="off" disabled={disabled || submitting} placeholder="Paste authorization code (not a URL or proxy address)"
            onChange={e => onCodeChange(e.target.value)} />
          <Button data-bio-help="settings.claudeComplete" type="primary" disabled={disabled || !code.trim() || isAddress} loading={submitting} onClick={onSubmit}>
            Complete sign-in
          </Button>
        </Space.Compact>
        <Typography.Paragraph id={hintId} type={isAddress ? 'danger' : 'secondary'} style={{margin:'8px 0 0'}}>
          {isAddress ? 'This is a URL, not an authorization code. Copy the code from the official sign-in page above.'
            : 'Use the code from the official page, not a website or proxy address. It is sent only to this CLI login process and is not saved.'}
        </Typography.Paragraph>
      </div>
    </Space>
  } />;
}

export default function ClaudeCodeLogin({providerId, provider, onAuthChange, onLoginState, disabled = false}: {
  providerId: string; provider: ModelProviderSetting; onAuthChange: () => void; onLoginState?: (running: boolean) => void; disabled?: boolean;
}) {
  const [status, setStatus] = useState<CodexOAuthLoginStatusVO | null>(null);
  const [login, setLogin] = useState<CodexOAuthLoginStatusVO | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [code, setCode] = useState('');
  const generation = useRef(0);
  const invalidate = useRef(onAuthChange);
  invalidate.current = onAuthChange;
  const stateCallback = useRef(onLoginState);
  stateCallback.current = onLoginState;
  useEffect(() => {stateCallback.current?.(login?.state === 'running');
    return () => stateCallback.current?.(false);
  }, [login?.state]);
  const refresh = async () => {
    const epoch = generation.current;
    setBusy('status'); setError('');
    try {
      const res = await apis.claudeCodeAuth('status', {provider_id: providerId, provider});
      if (epoch === generation.current) setStatus(res.data || null);
    } catch { if (epoch === generation.current) setError('Could not check Claude Code login.'); }
    finally { if (epoch === generation.current) setBusy(''); }
  };
  useEffect(() => {
    generation.current += 1; setLogin(null); setStatus(null); setCode(''); setBusy('');
    void refresh();
    return () => { generation.current += 1; };
    // Only connection identity changes invalidate a login status.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [providerId, provider.claude_config_dir, provider.command]);
  useEffect(() => {
    if (login?.state !== 'running' || !login.session_id) return;
    const epoch = generation.current;
    const timer = window.setInterval(async () => {
      try {
        const res = await apis.claudeCodeLoginStatus(login.session_id!);
        if (epoch !== generation.current) return;
        setLogin(res.data || null);
        if (res.data?.state !== 'running') {
          setCode(''); invalidate.current(); void refresh();
        }
      } catch { if (epoch === generation.current) setError('Login status unavailable. Check login again.'); }
    }, 1500);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [login?.state, login?.session_id]);
  const act = async (operation: 'login' | 'logout' | 'code' | 'cancel') => {
    if (disabled) return;
    const epoch = generation.current;
    setBusy(operation); setError(''); invalidate.current();
    try {
      const res = operation === 'code' || operation === 'cancel'
        ? await apis.claudeCodeLoginControl(login?.session_id || '', operation, code.trim())
        : await apis.claudeCodeAuth(operation, {provider_id: providerId, provider});
      if (epoch !== generation.current) return;
      setCode('');
      if (!res.data?.ok && operation !== 'cancel') { setError(res.data?.error || 'Claude Code sign-in failed.'); return; }
      if (operation === 'logout') { setLogin(null); void refresh(); }
      else setLogin(res.data || null);
    } catch { if (epoch === generation.current) setError('Claude Code login operation failed.'); }
    finally { if (epoch === generation.current) setBusy(''); }
  };
  const running = login?.state === 'running';
  return <div style={{marginBottom:16}}>
    <Typography.Paragraph type="secondary">
      Sign in through the official Claude Code CLI on this server. Claude Code owns credentials and refresh;
      BioGPT never imports subscription tokens. This does not switch the default provider or fall back to the API.
    </Typography.Paragraph>
    <Space wrap style={{marginBottom:12}}>
      <Tag color={status?.logged_in ? 'green' : 'default'}>
        {status?.logged_in ? 'Claude Code signed in' : status ? 'Not signed in' : 'Checking login'}</Tag>
      {status?.subscription_type ? <Tag>{status.subscription_type}</Tag> : null}
      <Button data-bio-help="settings.claudeSignIn" disabled={disabled || running || Boolean(busy)} onClick={() => void act('login')}>Sign in with Claude Code</Button>
      <Button data-bio-help="settings.checkLogin" loading={busy === 'status'} disabled={disabled || running || Boolean(busy)} onClick={() => {invalidate.current(); void refresh();}}>Check login</Button>
      <Button data-bio-help="settings.logout" danger disabled={disabled || running || Boolean(busy) || !status?.logged_in} onClick={() => Modal.confirm({
        title:'Log out Claude Code?', content:'This logs out all provider profiles sharing this CLI configuration directory. Active model requests may fail.',
        okText:'Logout', onOk:() => act('logout')})}>Logout</Button>
      {running ? <Button data-bio-help="settings.cancelLogin" disabled={disabled || Boolean(busy)} onClick={() => void act('cancel')}>Cancel login</Button> : null}
    </Space>
    {running ? <ClaudeCodeSignInPrompt verificationUrl={login.verification_url} code={code} onCodeChange={setCode}
      onSubmit={() => void act('code')} disabled={disabled || Boolean(busy)} submitting={busy === 'code'} /> : null}
    {login?.state === 'success' ? <Alert type="success" showIcon message="Claude Code login completed. Verify a model before selecting it." /> : null}
    {error || login?.error || (!status?.logged_in && status?.error) ? <Alert type="warning" showIcon
      message={error || login?.error || status?.error} /> : null}
  </div>;
}
