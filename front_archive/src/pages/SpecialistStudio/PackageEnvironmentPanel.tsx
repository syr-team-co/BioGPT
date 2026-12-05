import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Empty,
  Input,
  message,
  Popconfirm,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
} from 'antd';
import {
  DeleteOutlined,
  HistoryOutlined,
  PlusOutlined,
  SaveOutlined,
} from '@ant-design/icons';

const API_BASE_URL = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');

interface InstanceOption {
  instance_id: string;
  specialist_name: string;
  specialist_type: string;
  status: string;
  environment_binding_version?: number;
}

interface Requirement {
  package_name: string;
  package_type: 'python' | 'r' | 'system';
  version_spec: string;
  source?: string;
}

interface EnvironmentVersion {
  environment_version_id: string;
  parent_environment_version_id?: string | null;
  image_ref?: string | null;
  manifest_revision: number;
  created_at: string;
  created_by: string;
  reason?: string | null;
  lock?: Array<{ package_name: string; package_type: string; version: string }>;
}

interface PackageState {
  instance: InstanceOption & {
    package_environment_version_id?: string | null;
    environment_binding_version: number;
  };
  manifest: { revision: number; requirements: Requirement[] };
  observed_packages: Array<{
    package_name: string;
    package_type: string;
    version_installed?: string | null;
  }>;
  current_environment?: EnvironmentVersion | null;
  environments: EnvironmentVersion[];
}

const responseJson = async (response: Response) => {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || Number(payload?.code || 200) >= 400) {
    throw new Error(payload?.msg || `Request failed (${response.status})`);
  }
  return payload;
};

const normalizedRequirements = (rows: Requirement[]) => rows
  .filter((row) => row.package_name.trim())
  .map((row) => ({
    package_name: row.package_name.trim().toLowerCase(),
    package_type: row.package_type,
    version_spec: row.version_spec.trim() || '*',
    source: row.source || 'specialist-studio',
  }));

const PackageEnvironmentPanel: React.FC<{
  projectPath: string;
  instances: InstanceOption[];
  onInstanceChange: () => Promise<void>;
}> = ({ projectPath, instances, onInstanceChange }) => {
  const [selectedId, setSelectedId] = useState('');
  const [state, setState] = useState<PackageState | null>(null);
  const [draft, setDraft] = useState<Requirement[]>([]);
  const [reason, setReason] = useState('Verified package environment');
  const [loading, setLoading] = useState(false);
  const [action, setAction] = useState('');

  useEffect(() => {
    if (!instances.some((item) => item.instance_id === selectedId)) {
      setSelectedId(instances[0]?.instance_id || '');
    }
  }, [instances, selectedId]);

  const load = useCallback(async () => {
    if (!projectPath.trim() || !selectedId) {
      setState(null);
      setDraft([]);
      return;
    }
    setLoading(true);
    try {
      const payload = await fetch(
        `${API_BASE_URL}/api/specialist/instances/${encodeURIComponent(selectedId)}/packages?project_path=${encodeURIComponent(projectPath.trim())}`,
      ).then(responseJson);
      const next = payload.data as PackageState;
      setState(next);
      setDraft(Array.isArray(next?.manifest?.requirements) ? next.manifest.requirements : []);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to load package environment.');
    } finally {
      setLoading(false);
    }
  }, [projectPath, selectedId]);

  useEffect(() => {
    void load();
  }, [load]);

  const manifestDirty = useMemo(() => (
    JSON.stringify(normalizedRequirements(draft))
      !== JSON.stringify(normalizedRequirements(state?.manifest?.requirements || []))
  ), [draft, state]);

  const saveManifest = async () => {
    if (!state) return;
    setAction('manifest');
    try {
      await fetch(
        `${API_BASE_URL}/api/specialist/instances/${encodeURIComponent(selectedId)}/packages/manifest`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_path: projectPath.trim(),
            expected_revision: state.manifest.revision,
            requirements: normalizedRequirements(draft),
            actor_id: 'specialist-studio',
          }),
        },
      ).then(responseJson);
      message.success('Package Manifest saved.');
      await load();
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to save package Manifest.');
    } finally {
      setAction('');
    }
  };

  const createVersion = async () => {
    if (!state) return;
    setAction('capture');
    try {
      await fetch(
        `${API_BASE_URL}/api/specialist/instances/${encodeURIComponent(selectedId)}/environments`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_path: projectPath.trim(),
            actor_id: 'specialist-studio',
            reason: reason.trim(),
            activate: true,
            expected_binding_version: state.instance.environment_binding_version,
          }),
        },
      ).then(responseJson);
      message.success('Immutable environment version created and activated.');
      await Promise.all([load(), onInstanceChange()]);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to create environment version.');
    } finally {
      setAction('');
    }
  };

  const activateVersion = async (environmentId: string) => {
    if (!state) return;
    setAction(`activate:${environmentId}`);
    try {
      await fetch(
        `${API_BASE_URL}/api/specialist/instances/${encodeURIComponent(selectedId)}/environments/${encodeURIComponent(environmentId)}/activate`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_path: projectPath.trim(),
            actor_id: 'specialist-studio',
            action: 'rollback',
            expected_binding_version: state.instance.environment_binding_version,
          }),
        },
      ).then(responseJson);
      message.success('Specialist environment binding switched.');
      await Promise.all([load(), onInstanceChange()]);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to switch environment.');
    } finally {
      setAction('');
    }
  };

  if (!instances.length) {
    return <Empty description="Create a project Specialist instance before managing packages." />;
  }

  const requirementColumns = [
    {
      title: 'Ecosystem',
      width: 130,
      render: (_: unknown, row: Requirement, index: number) => (
        <Select
          value={row.package_type}
          style={{ width: 110 }}
          options={['python', 'r', 'system'].map((value) => ({ value, label: value }))}
          onChange={(value) => setDraft((current) => current.map((item, itemIndex) => (
            itemIndex === index ? { ...item, package_type: value } : item
          )))}
        />
      ),
    },
    {
      title: 'Package',
      render: (_: unknown, row: Requirement, index: number) => (
        <Input
          value={row.package_name}
          placeholder="e.g. scanpy"
          onChange={(event) => setDraft((current) => current.map((item, itemIndex) => (
            itemIndex === index ? { ...item, package_name: event.target.value } : item
          )))}
        />
      ),
    },
    {
      title: 'Requested version',
      width: 210,
      render: (_: unknown, row: Requirement, index: number) => (
        <Input
          value={row.version_spec}
          placeholder="*, ==1.10.4, >=1.10"
          onChange={(event) => setDraft((current) => current.map((item, itemIndex) => (
            itemIndex === index ? { ...item, version_spec: event.target.value } : item
          )))}
        />
      ),
    },
    {
      title: '',
      width: 52,
      render: (_: unknown, _row: Requirement, index: number) => (
        <Button
          type="text"
          danger
          icon={<DeleteOutlined />}
          onClick={() => setDraft((current) => current.filter((_item, itemIndex) => itemIndex !== index))}
        />
      ),
    },
  ];

  const environmentColumns = [
    {
      title: 'Version',
      render: (_: unknown, row: EnvironmentVersion) => (
        <Space direction="vertical" size={0}>
          <Space>
            <Typography.Text code>{row.environment_version_id}</Typography.Text>
            {state?.instance.package_environment_version_id === row.environment_version_id && <Tag color="green">active</Tag>}
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>
            {row.parent_environment_version_id ? `parent ${row.parent_environment_version_id}` : 'baseline'}
          </Typography.Text>
        </Space>
      ),
    },
    { title: 'Image', dataIndex: 'image_ref', render: (value: string | null) => value || 'default image' },
    { title: 'Manifest', dataIndex: 'manifest_revision', width: 100, render: (value: number) => `r${value}` },
    { title: 'Locked', dataIndex: 'lock', width: 90, render: (value: unknown[]) => value?.length || 0 },
    {
      title: 'Created',
      width: 190,
      render: (_: unknown, row: EnvironmentVersion) => (
        <Space direction="vertical" size={0}>
          <span>{row.created_at ? new Date(row.created_at).toLocaleString() : '-'}</span>
          <Typography.Text type="secondary">{row.reason || row.created_by}</Typography.Text>
        </Space>
      ),
    },
    {
      title: 'Action',
      width: 140,
      render: (_: unknown, row: EnvironmentVersion) => {
        const active = state?.instance.package_environment_version_id === row.environment_version_id;
        return active ? <Tag>Current</Tag> : (
          <Popconfirm
            title="Switch this Specialist to the selected environment?"
            description="The instance identity and history stay intact. A stopped Runtime will use this image next start."
            onConfirm={() => void activateVersion(row.environment_version_id)}
          >
            <Button
              size="small"
              icon={<HistoryOutlined />}
              loading={action === `activate:${row.environment_version_id}`}
              disabled={Boolean(action)}
            >
              Switch / rollback
            </Button>
          </Popconfirm>
        );
      },
    },
  ];

  return (
    <Spin spinning={loading}>
      <Space direction="vertical" size={14} style={{ width: '100%' }}>
        <Card size="small">
          <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
            <Space>
              <Typography.Text strong>Specialist instance</Typography.Text>
              <Select
                value={selectedId}
                style={{ minWidth: 280 }}
                onChange={setSelectedId}
                options={instances.map((item) => ({
                  value: item.instance_id,
                  label: `${item.specialist_name} · ${item.instance_id}`,
                }))}
              />
            </Space>
            <Space>
              <Tag color={state?.current_environment ? 'green' : 'default'}>
                {state?.current_environment?.environment_version_id || 'no immutable version'}
              </Tag>
              <Tag>binding #{state?.instance.environment_binding_version || 0}</Tag>
            </Space>
          </Space>
        </Card>

        <Alert
          type="info"
          showIcon
          message="Manifest is intent; Lock is evidence"
          description="Edit direct package requirements here. Creating a version records exact observed versions, the Docker image, its parent, and an immutable content-addressed ID."
        />

        <Card
          size="small"
          title={`Package Manifest · revision ${state?.manifest.revision || 0}`}
          extra={(
            <Space>
              <Button
                icon={<PlusOutlined />}
                onClick={() => setDraft((current) => [...current, {
                  package_name: '', package_type: 'python', version_spec: '*', source: 'specialist-studio',
                }])}
              >
                Add requirement
              </Button>
              <Button
                type="primary"
                icon={<SaveOutlined />}
                disabled={!manifestDirty || Boolean(action)}
                loading={action === 'manifest'}
                onClick={() => void saveManifest()}
              >
                Save Manifest
              </Button>
            </Space>
          )}
        >
          <Table
            rowKey={(_row, index) => String(index)}
            size="small"
            pagination={false}
            columns={requirementColumns}
            dataSource={draft}
            locale={{ emptyText: 'No direct requirements. The environment can still lock observed transitive packages.' }}
          />
          {!!state?.observed_packages?.length && (
            <div className="specialist-observed-packages">
              <Typography.Text type="secondary">Observed in this instance: </Typography.Text>
              {state.observed_packages.map((item) => (
                <Tag key={`${item.package_type}:${item.package_name}`}>
                  {item.package_type}:{item.package_name}{item.version_installed ? `@${item.version_installed}` : '@unknown'}
                </Tag>
              ))}
            </div>
          )}
        </Card>

        <Card
          size="small"
          title="Immutable environment versions"
          extra={(
            <Space>
              <Input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Why create this version?" style={{ width: 260 }} />
              <Button
                type="primary"
                icon={<SaveOutlined />}
                loading={action === 'capture'}
                disabled={manifestDirty || Boolean(action)}
                onClick={() => void createVersion()}
              >
                Create & activate version
              </Button>
            </Space>
          )}
        >
          {manifestDirty && <Alert type="warning" showIcon message="Save the Manifest before creating a version." style={{ marginBottom: 12 }} />}
          <Table
            rowKey="environment_version_id"
            size="small"
            pagination={false}
            columns={environmentColumns}
            dataSource={state?.environments || []}
            scroll={{ x: 980 }}
            locale={{ emptyText: 'No immutable environment version has been captured yet.' }}
          />
        </Card>
      </Space>
    </Spin>
  );
};

export default PackageEnvironmentPanel;
