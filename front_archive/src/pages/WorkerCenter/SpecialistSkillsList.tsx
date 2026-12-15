import React from 'react';
import { Button, Card, Empty, Popconfirm, Space, Spin, Tag, Typography } from 'antd';
import { DeleteOutlined } from '@ant-design/icons';

export interface SpecialistSkill {
  id: string;
  display_name: string;
  description?: string;
  category?: string;
  enabled?: boolean;
  visible_to_worker?: boolean;
  prompt_markdown?: string;
  examples_markdown?: string;
  triggers?: Record<string, unknown>;
  environment?: Record<string, unknown>;
  input_contract?: Record<string, unknown>;
  output_contract?: Record<string, unknown>;
  maturity?: string;
  binding?: Record<string, unknown>;
  skill_markdown?: string;
  manifest?: Record<string, unknown>;
  state?: Record<string, unknown>;
  lock?: Record<string, unknown>;
  source_kind?: string | null;
  is_builtin?: boolean;
  source_slug?: string | null;
  version?: string | null;
  repo_url?: string | null;
  ref?: string | null;
  package_name?: string | null;
  language_hint?: string | null;
  skill_dir?: string | null;
}

type Props = {
  skills: SpecialistSkill[];
  loading: boolean;
  deletingSkillId?: string | null;
  onEdit: (skill: SpecialistSkill) => void;
  onDelete: (skill: SpecialistSkill) => void;
};

export default function SpecialistSkillsList({ skills, loading, deletingSkillId, onEdit, onDelete }: Props) {
  if (loading) return <div className="worker-center-loading"><Spin /></div>;
  if (!skills.length) return <Empty description="No Skills available to this Specialist" />;
  return <div className="worker-skill-list">
    {skills.map((skill) => <Card key={skill.id} size="small" className="worker-skill-card"
      title={skill.display_name || skill.id}
      extra={<Space size={6} wrap>
        <Tag data-bio-help="hub.skillScope" color={skill.is_builtin ? 'purple' : 'blue'}>{skill.is_builtin ? 'Built-in' : 'Local'}</Tag>
        <Tag color={skill.enabled === false ? 'default' : 'green'}>{skill.enabled === false ? 'Disabled' : 'Active'}</Tag>
        {skill.is_builtin ? <Tag>Read-only</Tag> : <>
          <Button data-bio-help="hub.editSkill" size="small" onClick={() => onEdit(skill)} disabled={deletingSkillId === skill.id}>Edit</Button>
          <Popconfirm title="Delete this Specialist-local skill?" description="This only removes the Specialist-private skill files."
            okText="Delete" cancelText="Cancel" onConfirm={() => onDelete(skill)}>
            <Button data-bio-help="hub.deleteSkill" size="small" danger icon={<DeleteOutlined />} loading={deletingSkillId === skill.id}>Delete</Button>
          </Popconfirm>
        </>}
      </Space>}>
      <Typography.Paragraph style={{ marginBottom: 8 }}>{skill.description || 'No description.'}</Typography.Paragraph>
      <div className="worker-card-line"><span className="label">Skill ID</span><span className="value mono">{skill.id}</span></div>
      <div className="worker-card-line"><span className="label">Source</span><span className="value">
        {skill.source_kind || (skill.is_builtin ? 'built-in' : 'specialist-local')}
        {skill.source_slug ? ` · ${skill.source_slug}` : ''}{skill.version ? ` @ ${skill.version}` : ''}
      </span></div>
      <details className="worker-skill-technical-details">
        <summary>Technical details</summary>
        {Object.entries({
          Category: skill.category, Language: skill.language_hint,
          State: String(skill.state?.status || (skill.enabled === false ? 'disabled' : 'active')),
          Package: skill.package_name, Ref: skill.ref,
          Enabled: skill.enabled === false ? 'No' : 'Yes', Visible: skill.visible_to_worker === false ? 'No' : 'Yes',
          Maturity: skill.maturity, Environment: skill.environment, Binding: skill.binding,
          'Repo URL': skill.repo_url, 'Skill Dir': skill.skill_dir,
        }).map(([label, value]) => <div key={label} className="worker-card-line">
          <span className="label">{label}</span><span className="value mono">
            {value && typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value || '-')}
          </span>
        </div>)}
      </details>
    </Card>)}
  </div>;
}
