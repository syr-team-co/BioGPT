import React, { useEffect, useMemo, useState } from 'react';
import { Alert, Button, Modal, Space, Tag, Typography, message } from 'antd';
import { CloudDownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import apis from '../../apis';
import { SystemUpdateInfoVO, SystemUpdateStatusVO } from '../../apis/type';

const RUNNING_STATES = new Set(['running']);

const SystemUpdateBanner: React.FC = () => {
  const [info, setInfo] = useState<SystemUpdateInfoVO | null>(null);
  const [status, setStatus] = useState<SystemUpdateStatusVO | null>(null);
  const [checking, setChecking] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);

  const currentStatus = status || info?.update_status || null;
  const isRunning = RUNNING_STATES.has(String(currentStatus?.state || ''));
  const hasUpdate = !!info?.has_update;

  const loadInfo = async (fetch = true) => {
    setChecking(true);
    try {
      const res = await apis.checkSystemUpdate(fetch);
      const next = (res?.data || null) as SystemUpdateInfoVO | null;
      setInfo(next);
      setStatus(next?.update_status || null);
    } catch (err) {
      // Keep this quiet during normal app use; failed checks should not interrupt work.
    } finally {
      setChecking(false);
    }
  };

  const pollStatus = async () => {
    try {
      const res = await apis.getSystemUpdateStatus();
      const next = (res?.data || null) as SystemUpdateStatusVO | null;
      setStatus(next);
      if (next?.state === 'success') {
        setUpdating(false);
        message.success('Update complete. Refreshing app...');
        setTimeout(() => window.location.reload(), 2500);
      } else if (next?.state === 'error') {
        setUpdating(false);
        message.error(next?.message || 'Update failed.');
      }
    } catch (err) {
      // The backend may briefly disappear while Docker restarts it.
    }
  };

  useEffect(() => {
    // Keep the global banner lightweight. A real GitHub fetch can block for
    // several seconds on WSL/network hiccups; Settings has the explicit
    // "Check GitHub" button for fresh checks.
    loadInfo(false);
  }, []);

  useEffect(() => {
    if (!isRunning && !updating) return undefined;
    const timer = window.setInterval(pollStatus, 3000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRunning, updating]);

  const changelog = useMemo(() => info?.changelog || [], [info]);

  const startUpdate = () => {
    Modal.confirm({
      title: 'Update syrBioGPT now?',
      content:
        'This will pull the latest GitHub code and rebuild/restart Docker services. The page may be unavailable briefly during restart.',
      okText: 'Update now',
      cancelText: 'Cancel',
      onOk: async () => {
        setUpdating(true);
        try {
          const res = await apis.startSystemUpdate();
          setStatus((res?.data || null) as SystemUpdateStatusVO | null);
          setDetailsOpen(true);
          message.success('Update started.');
        } catch (err: any) {
          setUpdating(false);
          message.error(err?.data?.msg || err?.msg || 'Failed to start update.');
        }
      },
    });
  };

  if (!hasUpdate && !isRunning && currentStatus?.state !== 'error') return null;

  const blocked = hasUpdate && !info?.can_auto_update;
  const alertType = currentStatus?.state === 'error' ? 'error' : isRunning ? 'info' : blocked ? 'warning' : 'success';
  const messageText = isRunning
    ? 'syrBioGPT is updating...'
    : currentStatus?.state === 'error'
      ? 'Update failed'
      : blocked
        ? 'Update available, but auto-update is blocked by local code changes'
        : 'A new syrBioGPT update is available';

  return (
    <div style={{ padding: '10px 16px 0' }}>
      <Alert
        type={alertType as any}
        showIcon
        message={messageText}
        description={
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            <Space wrap>
              {info?.branch ? <Tag color="blue">branch: {info.branch}</Tag> : null}
              {info?.current ? <Tag>current: {info.current}</Tag> : null}
              {info?.latest ? <Tag color="green">latest: {info.latest}</Tag> : null}
              {info?.behind ? <Tag color="orange">{info.behind} commit(s) behind</Tag> : null}
            </Space>
            {blocked ? (
              <Typography.Text type="secondary">
                Local code changes: {(info?.dirty_code_paths || []).slice(0, 5).join(', ')}
              </Typography.Text>
            ) : null}
            {changelog.length > 0 ? (
              <div>
                {changelog.slice(0, 3).map((line) => (
                  <div key={line}>• {line}</div>
                ))}
              </div>
            ) : null}
            {detailsOpen || isRunning || currentStatus?.state === 'error' ? (
              <pre style={{ whiteSpace: 'pre-wrap', margin: 0, maxHeight: 180, overflow: 'auto' }}>
                {[currentStatus?.message, ...(currentStatus?.log_tail || [])].filter(Boolean).join('\n')}
              </pre>
            ) : null}
          </Space>
        }
        action={
          <Space>
            <Button data-bio-help="nav.updates" size="small" icon={<ReloadOutlined />} onClick={() => loadInfo(true)} loading={checking}>
              Check
            </Button>
            <Button data-bio-help="nav.logs" size="small" onClick={() => setDetailsOpen((value) => !value)}>
              Logs
            </Button>
            {hasUpdate ? (
              <Button
                size="small"
                type="primary"
                icon={<CloudDownloadOutlined />}
                data-bio-help="nav.update"
                onClick={startUpdate}
                loading={updating || isRunning}
                disabled={blocked}
              >
                Update
              </Button>
            ) : null}
          </Space>
        }
      />
    </div>
  );
};

export default SystemUpdateBanner;
