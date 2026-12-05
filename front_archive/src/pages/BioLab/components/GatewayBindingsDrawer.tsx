import React, { useEffect, useMemo, useState } from 'react';
import {
  Button,
  Drawer,
  Empty,
  Modal,
  Popconfirm,
  Select,
  Space,
  Spin,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import {
  HistoryOutlined,
  ReloadOutlined,
  StopOutlined,
  SwapOutlined,
} from '@ant-design/icons';

interface GatewayBinding {
  binding_id: string;
  binding_version: number;
  status?: string;
  source: string;
  channel_id: string;
  conversation_id: string;
  specialist_instance_id?: string | null;
  worker_name?: string | null;
  worker_type?: string | null;
  binding_source?: string | null;
  updated_at?: string | null;
}

interface SpecialistInstance {
  instance_id: string;
  specialist_name?: string | null;
  specialist_type?: string | null;
  status?: string | null;
}

interface BindingHistoryEntry {
  history_event_id: string;
  event_type: string;
  binding_version: number;
  actor_id?: string | null;
  reason?: string | null;
  recorded_at?: string | null;
  binding?: GatewayBinding | null;
}

export interface GatewayBindingsDrawerProps {
  open: boolean;
  projectPath: string;
  apiBaseUrl: string;
  width: number;
  onClose: () => void;
}

const responseJson = async (response: Response): Promise<any> => {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || Number(payload?.code || response.status) >= 400) {
    const error = new Error(String(payload?.msg || `Request failed (${response.status})`));
    (error as any).status = response.status;
    (error as any).payload = payload;
    throw error;
  }
  return payload;
};

const compactIdentity = (binding: GatewayBinding): string => {
  return [binding.source, binding.channel_id, binding.conversation_id]
    .filter(Boolean)
    .join(' / ');
};

const GatewayBindingsDrawer = ({
  open,
  projectPath,
  apiBaseUrl,
  width,
  onClose,
}: GatewayBindingsDrawerProps) => {
  const [bindings, setBindings] = useState<GatewayBinding[]>([]);
  const [specialists, setSpecialists] = useState<SpecialistInstance[]>([]);
  const [selectedTargets, setSelectedTargets] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [mutatingBindingId, setMutatingBindingId] = useState('');
  const [historyBinding, setHistoryBinding] = useState<GatewayBinding | null>(null);
  const [history, setHistory] = useState<BindingHistoryEntry[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const specialistById = useMemo(() => {
    return new Map(specialists.map((item) => [item.instance_id, item]));
  }, [specialists]);

  const loadBindings = async () => {
    if (!projectPath) {
      setBindings([]);
      setSpecialists([]);
      return;
    }
    setLoading(true);
    try {
      const query = `project_path=${encodeURIComponent(projectPath)}`;
      const [bindingResponse, specialistResponse] = await Promise.all([
        fetch(`${apiBaseUrl}/api/gateway/bindings?${query}`).then(responseJson),
        fetch(`${apiBaseUrl}/api/specialist/instances?${query}`).then(responseJson),
      ]);
      const nextBindings = Array.isArray(bindingResponse?.data?.bindings)
        ? bindingResponse.data.bindings
        : [];
      const nextSpecialists = Array.isArray(specialistResponse?.data)
        ? specialistResponse.data
        : [];
      setBindings(nextBindings);
      setSpecialists(nextSpecialists);
      setSelectedTargets((previous) => {
        const next = { ...previous };
        nextBindings.forEach((binding: GatewayBinding) => {
          if (!next[binding.binding_id] && binding.specialist_instance_id) {
            next[binding.binding_id] = binding.specialist_instance_id;
          }
        });
        return next;
      });
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to load conversation bindings.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) void loadBindings();
  }, [open, projectPath]);

  const mutationPayload = (binding: GatewayBinding) => ({
    project_path: projectPath,
    source: binding.source,
    channel_id: binding.channel_id,
    conversation_id: binding.conversation_id,
    expected_binding_version: binding.binding_version,
    actor_id: 'user',
  });

  const runMutation = async (
    binding: GatewayBinding,
    operation: 'rebind' | 'revoke',
  ) => {
    const specialistInstanceId = selectedTargets[binding.binding_id];
    if (operation === 'rebind' && !specialistInstanceId) {
      message.warning('Choose a Specialist before rebinding this conversation.');
      return;
    }
    setMutatingBindingId(binding.binding_id);
    try {
      const response = await fetch(`${apiBaseUrl}/api/gateway/bindings/${operation}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...mutationPayload(binding),
          ...(operation === 'rebind'
            ? {
                specialist_instance_id: specialistInstanceId,
                reason: 'Rebound from the Conversation Bindings UI.',
              }
            : { reason: 'Revoked from the Conversation Bindings UI.' }),
        }),
      });
      const payload = await responseJson(response);
      const changed = payload?.data?.changed !== false;
      message.success(
        operation === 'revoke'
          ? 'Conversation binding revoked.'
          : changed
            ? 'Future messages will use the selected Specialist.'
            : 'This conversation already uses the selected Specialist.',
      );
      await loadBindings();
    } catch (error) {
      const status = Number((error as any)?.status || 0);
      const actualVersion = Number(
        (error as any)?.payload?.data?.actual_binding_version || 0,
      );
      if (status === 409 && actualVersion > 0) {
        message.warning('The binding changed elsewhere. The latest version has been loaded.');
        await loadBindings();
      } else {
        message.error(error instanceof Error ? error.message : `Failed to ${operation} binding.`);
      }
    } finally {
      setMutatingBindingId('');
    }
  };

  const openHistory = async (binding: GatewayBinding) => {
    setHistoryBinding(binding);
    setHistory([]);
    setHistoryLoading(true);
    try {
      const query = new URLSearchParams({
        project_path: projectPath,
        binding_id: binding.binding_id,
        limit: '200',
      });
      const payload = await fetch(
        `${apiBaseUrl}/api/gateway/bindings/history?${query.toString()}`,
      ).then(responseJson);
      setHistory(Array.isArray(payload?.data?.history) ? payload.data.history : []);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to load binding history.');
    } finally {
      setHistoryLoading(false);
    }
  };

  const specialistLabel = (instanceId?: string | null): string => {
    if (!instanceId) return 'No Specialist';
    const specialist = specialistById.get(instanceId);
    return specialist?.specialist_name || specialist?.specialist_type || instanceId;
  };

  return (
    <>
      <Drawer
        title="Conversation Bindings"
        open={open}
        width={width}
        onClose={onClose}
        extra={(
          <Tooltip title="Refresh bindings and project Specialists">
            <Button icon={<ReloadOutlined />} onClick={() => void loadBindings()} loading={loading}>
              Refresh
            </Button>
          </Tooltip>
        )}
      >
        <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
          Each Gateway conversation is pinned to one project Specialist. Rebinding only affects
          future messages; commands already accepted keep their original routing decision.
        </Typography.Paragraph>

        {loading && bindings.length === 0 ? (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 36 }}>
            <Spin />
          </div>
        ) : bindings.length === 0 ? (
          <Empty description="No conversation bindings have been created for this project." />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {bindings.map((binding) => {
              const status = String(binding.status || 'active').toLowerCase();
              const isMutating = mutatingBindingId === binding.binding_id;
              return (
                <div
                  key={binding.binding_id}
                  style={{
                    border: '1px solid #e2e8f0',
                    borderRadius: 10,
                    padding: 14,
                    background: status === 'revoked' ? '#f8fafc' : '#ffffff',
                  }}
                >
                  <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                    <Space wrap>
                      <Tag color={status === 'active' ? 'green' : 'default'}>{status}</Tag>
                      <Tag color="blue">v{binding.binding_version}</Tag>
                      <Typography.Text strong>{compactIdentity(binding)}</Typography.Text>
                    </Space>
                    <Button
                      size="small"
                      icon={<HistoryOutlined />}
                      onClick={() => void openHistory(binding)}
                    >
                      History
                    </Button>
                  </Space>

                  <div style={{ marginTop: 10, color: '#64748b', fontSize: 12 }}>
                    Current target: <strong>{specialistLabel(binding.specialist_instance_id)}</strong>
                    {binding.binding_source ? ` · ${binding.binding_source}` : ''}
                  </div>

                  <Space.Compact style={{ width: '100%', marginTop: 12 }}>
                    <Select
                      style={{ flex: 1 }}
                      value={selectedTargets[binding.binding_id] || undefined}
                      placeholder="Choose project Specialist"
                      onChange={(value) => setSelectedTargets((previous) => ({
                        ...previous,
                        [binding.binding_id]: value,
                      }))}
                      options={specialists.map((specialist) => ({
                        value: specialist.instance_id,
                        label: `${specialist.specialist_name || specialist.specialist_type || specialist.instance_id} · ${specialist.status || 'unknown'}`,
                      }))}
                    />
                    <Button
                      icon={<SwapOutlined />}
                      loading={isMutating}
                      disabled={!selectedTargets[binding.binding_id]}
                      onClick={() => void runMutation(binding, 'rebind')}
                    >
                      Rebind
                    </Button>
                    <Popconfirm
                      title="Revoke this conversation binding?"
                      description="Implicit routing will stop until this conversation is explicitly rebound."
                      okText="Revoke"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void runMutation(binding, 'revoke')}
                      disabled={status === 'revoked'}
                    >
                      <Button
                        danger
                        icon={<StopOutlined />}
                        loading={isMutating}
                        disabled={status === 'revoked'}
                      >
                        Revoke
                      </Button>
                    </Popconfirm>
                  </Space.Compact>
                </div>
              );
            })}
          </div>
        )}
      </Drawer>

      <Modal
        title={historyBinding ? `Binding History · ${compactIdentity(historyBinding)}` : 'Binding History'}
        open={Boolean(historyBinding)}
        footer={null}
        width={720}
        onCancel={() => setHistoryBinding(null)}
      >
        {historyLoading ? (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 32 }}><Spin /></div>
        ) : history.length === 0 ? (
          <Empty description="No lifecycle history is available." />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 480, overflowY: 'auto' }}>
            {[...history].reverse().map((entry) => (
              <div
                key={entry.history_event_id}
                style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: '10px 12px' }}
              >
                <Space wrap>
                  <Tag>{entry.event_type}</Tag>
                  <Tag color="blue">v{entry.binding_version}</Tag>
                  <Typography.Text>{specialistLabel(entry.binding?.specialist_instance_id)}</Typography.Text>
                </Space>
                <div style={{ color: '#64748b', fontSize: 12, marginTop: 5 }}>
                  {entry.recorded_at || 'Unknown time'} · {entry.actor_id || 'system'}
                  {entry.reason ? ` · ${entry.reason}` : ''}
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>
    </>
  );
};

export default GatewayBindingsDrawer;
