import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Modal, Space, Tag, Typography } from 'antd';
import apis from '../../apis';
import type { CodexOAuthLoginStatusVO, ModelProviderSetting } from '../../apis/type';

export default function CodexConnectionLogin({providerId, provider, onChanged, onBusy, disabled = false}: {
  providerId: string; provider: ModelProviderSetting; onChanged: () => void; onBusy: (busy: boolean) => void; disabled?: boolean;
}) {
  const [login, setLogin] = useState<CodexOAuthLoginStatusVO | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const running = login?.state === 'running';
  const loggedIn = login?.logged_in === false ? false : login?.state === 'success' || provider.has_api_key;
  useEffect(() => {
    generation.current += 1; setLogin(null); setError(''); setWorking(false);
    return () => { generation.current += 1; };
  }, [providerId, provider.oauth_auth_file, provider.command]);
  useEffect(() => { onBusy(running || working); return () => onBusy(false); }, [running, working, onBusy]);
  useEffect(() => {
    if (!running || !login?.session_id) return;
    let disposed = false;
    const epoch = generation.current;
    const timer = window.setInterval(async () => {
      try {
        const res = await apis.getCodexOAuthLoginStatus(login.session_id!);
        if (disposed || epoch !== generation.current) return;
        setLogin(res.data);
        if (res.data?.state !== 'running') onChanged();
      } catch { if (!disposed) setError('Could not check sign-in. Retry or cancel this login.'); }
    }, 1500);
    return () => { disposed = true; window.clearInterval(timer); };
  }, [running, login?.session_id, onChanged]);
  const act = async (operation: 'login' | 'logout' | 'cancel') => {
    if (disabled) return;
    const epoch = generation.current;
    setWorking(true); setError('');
    try {
      const res = operation === 'cancel' ? await apis.cancelCodexOAuthLogin(login?.session_id || '')
        : operation === 'logout' ? await apis.logoutCodexOAuth({provider_id:providerId, provider})
        : await apis.startCodexOAuthLogin({provider_id:providerId, provider});
      if (epoch !== generation.current) return;
      if (res.data?.ok === false && operation !== 'cancel') setError(res.data.error || 'Sign-in failed.');
      setLogin(operation === 'logout' ? {...res.data, logged_in:false} : res.data || null); onChanged();
    } catch { if (epoch === generation.current) setError('Sign-in operation failed. Existing default model is unchanged.'); }
    finally { if (epoch === generation.current) setWorking(false); }
  };
  return <Space direction="vertical" style={{width:'100%'}}>
    <Space wrap><Tag color={loggedIn ? 'green' : 'default'}>
      {loggedIn ? 'Credentials available' : 'Sign-in required'}</Tag>
      <Button data-bio-help="settings.codexSignIn" disabled={disabled || working || running} onClick={() => void act('login')}>Sign in with Codex</Button>
      {running ? <Button data-bio-help="settings.cancelLogin" disabled={working} onClick={() => void act('cancel')}>Cancel login</Button> : null}
      {loggedIn ? <Button data-bio-help="settings.logout" danger disabled={disabled || working || running} onClick={() => Modal.confirm({
        title:'Log out Codex?', content:'This affects connections sharing this account. Active requests may fail.',
        onOk:() => act('logout'), okText:'Logout',
      })}>Logout</Button> : null}
    </Space>
    {running ? <Alert type="info" showIcon message="Complete sign-in" description={<>
      {login?.verification_url ? <Typography.Link data-bio-help="settings.codexAuthorize" href={login.verification_url} target="_blank" rel="noreferrer">Open official sign-in page</Typography.Link> : null}
      {(login?.log_tail || []).slice(-4).map((line, i) => <div key={i}>{line}</div>)}
    </>} /> : null}
    {error || login?.error ? <Alert type="warning" showIcon message={error || login?.error} /> : null}
  </Space>;
}
