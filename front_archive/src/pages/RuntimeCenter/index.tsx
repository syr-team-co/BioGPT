import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Empty,
  Input,
  message,
  Modal,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
} from 'antd';
import {
  CloudServerOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  StopOutlined,
} from '@ant-design/icons';
import {
  readProjectWorkspaceFolder,
  writeProjectWorkspaceFolder,
} from '../../utils/projectWorkspaceStorage';
import './index.scss';

const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');

interface RuntimeRecord {
  runtime_id: string;
  runtime_kind?: string;
  backend?: string;
  status?: string;
  runtime_version?: number;
  generation?: number;
  session_id?: string;
  specialist_instance_id?: string;
  specialist_profile_id?: string;
  session_sync_status?: string;
  last_error?: string | null;
  started_at?: string | null;
  updated_at?: string | null;
  resource?: {
    container_id?: string | null;
    container_name?: string | null;
    native_status?: string | null;
    image_ref?: string | null;
  };
  health?: {
    status?: string;
    available?: boolean;
    native_status?: string;
  };
}

const parseResponse = async (response: Response) => {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || (payload?.code && Number(payload.code) >= 400)) {
    throw new Error(payload?.msg || `Request failed (${response.status})`);
  }
  return payload;
};

const statusColor = (status?: string) => {
  const normalized = String(status || '').toLowerCase();
  if (normalized === 'running') return 'green';
  if (normalized === 'starting') return 'blue';
  if (normalized === 'degraded' || normalized === 'orphaned') return 'orange';
  if (normalized === 'error' || normalized === 'failed') return 'red';
  return 'default';
};

const RuntimeCenter: React.FC = () => {
  const [projectPath, setProjectPath] = useState(() => readProjectWorkspaceFolder());
  const [runtimes, setRuntimes] = useState<RuntimeRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [actionKey, setActionKey] = useState('');

  const refresh = useCallback(async () => {
    if (!projectPath.trim()) {
      setRuntimes([]);
      return;
    }
    setLoading(true);
    try {
      const payload = await fetch(
        `${API_BASE_URL}/api/runtime/runtimes?project_path=${encodeURIComponent(projectPath.trim())}`,
      ).then(parseResponse);
      setRuntimes(Array.isArray(payload?.data?.runtimes) ? payload.data.runtimes : []);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to load managed Runtimes.');
    } finally {
      setLoading(false);
    }
  }, [projectPath]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const chooseProject = () => {
    writeProjectWorkspaceFolder(projectPath.trim());
    void refresh();
  };

  const replaceRuntime = (record: RuntimeRecord) => {
    setRuntimes((current) => current.map((item) => item.runtime_id === record.runtime_id ? record : item));
  };

  const probeRuntime = async (runtime: RuntimeRecord) => {
    setActionKey(`${runtime.runtime_id}:probe`);
    try {
      const payload = await fetch(
        `${API_BASE_URL}/api/runtime/runtimes/${encodeURIComponent(runtime.runtime_id)}/probe`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_path: projectPath.trim(), actor_id: 'runtime-center' }),
        },
      ).then(parseResponse);
      replaceRuntime(payload?.data || runtime);
      message.success('Runtime health refreshed.');
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Runtime probe failed.');
    } finally {
      setActionKey('');
    }
  };

  const stopRuntime = (runtime: RuntimeRecord) => {
    Modal.confirm({
      title: 'Stop this managed Runtime?',
      content: 'The Docker resource will stop and the durable logical Session will be suspended. Restarting creates a new Runtime generation.',
      okText: 'Stop Runtime',
      okButtonProps: { danger: true },
      onOk: async () => {
        setActionKey(`${runtime.runtime_id}:stop`);
        try {
          const payload = await fetch(
            `${API_BASE_URL}/api/runtime/runtimes/${encodeURIComponent(runtime.runtime_id)}/stop`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                project_path: projectPath.trim(),
                expected_runtime_version: runtime.runtime_version || 0,
                actor_id: 'runtime-center',
                reason: 'Stopped from Runtime Center',
                idempotency_key: `runtime-center:${runtime.runtime_id}:${runtime.runtime_version || 0}`,
              }),
            },
          ).then(parseResponse);
          replaceRuntime(payload?.data?.runtime || runtime);
          message.success('Runtime stopped; logical Session suspended.');
        } catch (error) {
          message.error(error instanceof Error ? error.message : 'Runtime stop failed.');
          await refresh();
        } finally {
          setActionKey('');
        }
      },
    });
  };

  const activeCount = runtimes.filter((item) => ['starting', 'running', 'degraded', 'orphaned'].includes(String(item.status || '').toLowerCase())).length;
  const healthyCount = runtimes.filter((item) => item.health?.available).length;

  const columns = useMemo(() => [
    {
      title: 'Runtime',
      key: 'runtime',
      render: (_: unknown, runtime: RuntimeRecord) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{runtime.resource?.container_name || runtime.runtime_kind || runtime.runtime_id}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>{runtime.runtime_id}</Typography.Text>
        </Space>
      ),
    },
    {
      title: 'State',
      key: 'state',
      render: (_: unknown, runtime: RuntimeRecord) => (
        <Space wrap size={[4, 4]}>
          <Tag color={statusColor(runtime.status)}>{runtime.status || 'unknown'}</Tag>
          <Tag>generation {runtime.generation || 0}</Tag>
          <Tag>v{runtime.runtime_version || 0}</Tag>
        </Space>
      ),
    },
    {
      title: 'Health',
      key: 'health',
      render: (_: unknown, runtime: RuntimeRecord) => (
        <Space direction="vertical" size={0}>
          <Typography.Text type={runtime.health?.available ? 'success' : undefined}>
            {runtime.health?.status || 'unknown'}
          </Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>
            native {runtime.resource?.native_status || runtime.health?.native_status || 'unknown'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: 'Ownership',
      key: 'ownership',
      render: (_: unknown, runtime: RuntimeRecord) => (
        <Space direction="vertical" size={0}>
          <Typography.Text>{runtime.specialist_instance_id || 'platform runtime'}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>
            Session {runtime.session_id || runtime.session_sync_status || 'pending'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: 'Actions',
      key: 'actions',
      render: (_: unknown, runtime: RuntimeRecord) => {
        const active = ['starting', 'running', 'degraded', 'orphaned'].includes(String(runtime.status || '').toLowerCase());
        return (
          <Space>
            <Button
              data-bio-help="runtime.probe"
              size="small"
              icon={<ReloadOutlined />}
              loading={actionKey === `${runtime.runtime_id}:probe`}
              disabled={Boolean(actionKey) || runtime.status === 'stopped'}
              onClick={() => void probeRuntime(runtime)}
            >
              Probe
            </Button>
            {active && (
              <Button
                data-bio-help="runtime.stop"
                size="small"
                danger
                icon={<StopOutlined />}
                loading={actionKey === `${runtime.runtime_id}:stop`}
                disabled={Boolean(actionKey)}
                onClick={() => stopRuntime(runtime)}
              >
                Stop
              </Button>
            )}
          </Space>
        );
      },
    },
  ], [actionKey, projectPath]);

  return (
    <div className="runtime-center">
      <div className="runtime-center-header">
        <div>
          <Typography.Title level={3} style={{ margin: 0 }}><CloudServerOutlined /> Runtime Center</Typography.Title>
          <Typography.Text type="secondary">Operate replaceable execution resources without confusing them with durable Sessions or Specialist identities.</Typography.Text>
        </div>
        <Space wrap>
          <Input
            data-bio-help="runtime.project"
            value={projectPath}
            onChange={(event) => setProjectPath(event.target.value)}
            onPressEnter={chooseProject}
            placeholder="Project path"
            style={{ width: 360 }}
          />
          <Button data-bio-help="runtime.project" onClick={chooseProject}>Use project</Button>
          <Button data-bio-help="runtime.refresh" type="primary" icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>Refresh</Button>
        </Space>
      </div>

      <Alert
        showIcon
        icon={<SafetyCertificateOutlined />}
        type="info"
        message="Identity boundary"
        description="Specialist is the durable capability identity; Session preserves continuity; Runtime owns Docker and other replaceable execution resources. Stopping Runtime never deletes the project identity."
      />

      <div className="runtime-summary-grid">
        <Card size="small"><Statistic title="Managed Runtimes" value={runtimes.length} /></Card>
        <Card size="small"><Statistic title="Active" value={activeCount} /></Card>
        <Card size="small"><Statistic title="Healthy" value={healthyCount} /></Card>
      </div>

      <Card className="runtime-table-card" loading={loading}>
        {projectPath.trim() ? (
          <Table
            rowKey="runtime_id"
            columns={columns}
            dataSource={runtimes}
            pagination={false}
            scroll={{ x: 940 }}
            locale={{ emptyText: <Empty description="No managed Runtime has been recorded for this project." /> }}
          />
        ) : <Empty description="Choose a Research Workspace folder to inspect managed Runtimes." />}
      </Card>
    </div>
  );
};

export default RuntimeCenter;
