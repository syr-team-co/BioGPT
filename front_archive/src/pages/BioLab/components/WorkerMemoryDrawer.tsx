import React, { useState } from 'react';
import { Button, Drawer, Input, List, Space, Tag } from 'antd';
import { LoadingOutlined, SyncOutlined } from '@ant-design/icons';
import type { WorkerMemoryPackage, WorkerMemorySnapshot } from '../BioLabTypes';

export interface WorkerMemoryDrawerProps {
  visible: boolean;
  workerType: string | null;
  workerDisplayName: string;
  memorySnapshot: WorkerMemorySnapshot | null;
  onClose: () => void;
  onRefresh: () => void;
  onImportClawHubSkill?: (payload: { input: string; tag?: string }) => Promise<boolean | void>;
  bindingTag?: React.ReactNode;
  width: number;
}

const WorkerMemoryDrawer = ({
  visible,
  workerType,
  workerDisplayName,
  memorySnapshot,
  onClose,
  onRefresh,
  onImportClawHubSkill,
  bindingTag,
  width,
}: WorkerMemoryDrawerProps) => {
  const [clawHubInput, setClawHubInput] = useState('');
  const [clawHubTag, setClawHubTag] = useState('latest');
  const [clawHubImporting, setClawHubImporting] = useState(false);
  const packages = memorySnapshot?.packages || [];
  const experiencePack = memorySnapshot?.experiencePack;
  const experiencePackContent = experiencePack?.content || '';
  const skillCards = memorySnapshot?.skillCards || [];
  const localSkills = memorySnapshot?.localSkills || [];
  const skillRows = [
    ...skillCards.map((card) => ({ kind: 'draft' as const, card })),
    ...localSkills.map((skill) => ({ kind: 'active' as const, skill })),
  ];
  const hasWorkerId = !!(memorySnapshot?.workerId && memorySnapshot.workerId > 0);

  return (
    <Drawer
      title={`Specialist Context | ${workerDisplayName || workerType || ''}`}
      placement="right"
      width={width}
      open={visible}
      onClose={onClose}
      destroyOnClose={false}
      extra={(
        <Button
          size="small"
          icon={<SyncOutlined spin={!!memorySnapshot?.loading} />}
          onClick={onRefresh}
          disabled={!hasWorkerId}
        >
          Refresh
        </Button>
      )}
    >
      {!memorySnapshot && <div style={{ color: '#94a3b8' }}>No Specialist selected yet.</div>}

      {memorySnapshot && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Tag color="blue">Packages {packages.length}</Tag>
            <Tag color="geekblue">MEMORY.md {experiencePackContent ? '1 file' : 'empty'}</Tag>
            <Tag color="cyan">Skills {skillRows.length}</Tag>
            {bindingTag}
            {!hasWorkerId && <Tag color="default">Unbound Specialist</Tag>}
          </div>

          {memorySnapshot.loading && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#475569' }}>
              <LoadingOutlined spin />
              Loading Specialist context...
            </div>
          )}

          {!memorySnapshot.loading && memorySnapshot.error && (
            <div style={{ color: '#dc2626' }}>{memorySnapshot.error}</div>
          )}

          {!memorySnapshot.loading && !memorySnapshot.error && !hasWorkerId && (
            <div style={{ color: '#64748b' }}>
              This Specialist is not bound yet. Add a reusable profile to the project so the system can establish its stable identity.
            </div>
          )}

          {!memorySnapshot.loading && !memorySnapshot.error && hasWorkerId && (
            <>
              <div style={{ fontWeight: 600, color: '#334155' }}>Installed Packages</div>
              {packages.length === 0 ? (
                <div style={{ color: '#94a3b8' }}>No package profile yet.</div>
              ) : (
                <List
                  size="small"
                  bordered
                  dataSource={packages}
                  renderItem={(pkg) => (
                    <List.Item>
                      <div style={{ display: 'flex', flexDirection: 'column', minWidth: 0 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <Tag color="default">{pkg.name}</Tag>
                          <span style={{ fontSize: 12, color: '#64748b' }}>{pkg.type}</span>
                          {pkg.version && <span style={{ fontSize: 12, color: '#94a3b8' }}>v{pkg.version}</span>}
                        </div>
                        <div style={{ fontSize: 11, color: '#94a3b8' }}>
                          usage_count: {pkg.usage_count ?? pkg.install_count ?? 0}
                        </div>
                      </div>
                    </List.Item>
                  )}
                />
              )}

              <div style={{ fontWeight: 600, color: '#334155', marginTop: 8 }}>Skills</div>
              {onImportClawHubSkill && (
                <div
                  style={{
                    border: '1px solid #e2e8f0',
                    borderRadius: 8,
                    padding: 10,
                    background: '#f8fafc',
                  }}
                >
                  <div style={{ fontSize: 12, color: '#475569', marginBottom: 8 }}>
                    Import AgentSkill from ClawHub — paste a link, install command, prompt, or slug
                  </div>
                  <Space.Compact style={{ width: '100%' }}>
                    <Input
                      placeholder="https://clawhub.ai/pskoett/self-improving-agent or openclaw skills install ..."
                      value={clawHubInput}
                      onChange={(event) => setClawHubInput(event.target.value)}
                      onPressEnter={async () => {
                        if (!clawHubInput.trim() || clawHubImporting) return;
                        setClawHubImporting(true);
                        const ok = await onImportClawHubSkill({ input: clawHubInput, tag: clawHubTag });
                        setClawHubImporting(false);
                        if (ok !== false) setClawHubInput('');
                      }}
                    />
                    <Input
                      style={{ width: 92 }}
                      placeholder="tag"
                      value={clawHubTag}
                      onChange={(event) => setClawHubTag(event.target.value)}
                    />
                    <Button
                      type="primary"
                      loading={clawHubImporting}
                      disabled={!hasWorkerId || !clawHubInput.trim()}
                      onClick={async () => {
                        setClawHubImporting(true);
                        const ok = await onImportClawHubSkill({ input: clawHubInput, tag: clawHubTag });
                        setClawHubImporting(false);
                        if (ok !== false) setClawHubInput('');
                      }}
                    >
                      Import
                    </Button>
                  </Space.Compact>
                </div>
              )}
              {skillRows.length === 0 ? (
                <div style={{ color: '#94a3b8' }}>No Specialist skills yet.</div>
              ) : (
                <List
                  size="small"
                  bordered
                  dataSource={skillRows}
                  renderItem={(row) => {
                    if (row.kind === 'draft') {
                      const card = row.card;
                      return (
                        <List.Item>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, width: '100%' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                              <Tag color={card.skill_type === 'plot' ? 'purple' : card.skill_type === 'report' ? 'green' : 'blue'}>{card.title || `Skill ${card.id}`}</Tag>
                              {card.skill_type && <Tag color="default">{card.skill_type}</Tag>}
                              {card.status && <Tag color="processing">{card.status}</Tag>}
                            </div>
                            {card.summary && <div style={{ fontSize: 12, color: '#334155', whiteSpace: 'pre-wrap' }}>{card.summary}</div>}
                            {(card.steps || []).length > 0 && (
                              <div style={{ fontSize: 11, color: '#64748b', whiteSpace: 'pre-wrap' }}>
                                {(card.steps || []).slice(0, 5).map((step, idx) => `${idx + 1}. ${step}`).join('\n')}
                              </div>
                            )}
                          </div>
                        </List.Item>
                      );
                    }
                    const skill = row.skill;
                    return (
                      <List.Item>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, width: '100%' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                            <Tag color="cyan">{skill.display_name || skill.id}</Tag>
                            <Tag color="success">active</Tag>
                            {skill.category && <Tag color="blue">{skill.category}</Tag>}
                            {skill.language_hint && <Tag color="default">{skill.language_hint}</Tag>}
                            {skill.ref && <Tag color="processing">{skill.ref}</Tag>}
                          </div>
                          {skill.description && (
                            <div style={{ fontSize: 12, color: '#334155', whiteSpace: 'pre-wrap' }}>
                              {skill.description}
                            </div>
                          )}
                          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', fontSize: 11, color: '#64748b' }}>
                            {skill.package_name && <span>Package: {skill.package_name}</span>}
                            {skill.repo_url && <span title={skill.repo_url}>Repo: {skill.repo_url}</span>}
                          </div>
                        </div>
                      </List.Item>
                    );
                  }}
                />
              )}

              <div style={{ fontWeight: 600, color: '#334155', marginTop: 8 }}>MEMORY.md</div>
              {!experiencePackContent.trim() ? (
                <div style={{ color: '#94a3b8' }}>No MEMORY.md notes yet.</div>
              ) : (
                <div
                  style={{
                    border: '1px solid #e2e8f0',
                    borderRadius: 8,
                    padding: 12,
                    background: '#f8fafc',
                    maxHeight: 360,
                    overflowY: 'auto',
                    whiteSpace: 'pre-wrap',
                    fontFamily: 'monospace',
                    fontSize: 12,
                    color: '#334155',
                  }}
                >
                  {experiencePackContent}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Drawer>
  );
};

export default WorkerMemoryDrawer;
