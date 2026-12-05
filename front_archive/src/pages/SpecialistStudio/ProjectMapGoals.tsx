import React from 'react';
import { Button, Checkbox, Input, Space, Tag, Typography } from 'antd';
import { CheckOutlined, CloseOutlined, DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import type { ProjectMapMilestone } from './ProjectMapModel';

interface Props {
  milestones: ProjectMapMilestone[];
  editing?: boolean;
  disabled?: boolean;
  reviewingMilestoneId?: string;
  onChange: (milestones: ProjectMapMilestone[]) => void;
  onReview: (milestone: ProjectMapMilestone, action: 'accept' | 'reject') => void;
}

const Evidence: React.FC<{ milestone: ProjectMapMilestone }> = ({ milestone }) => (
  <div className="specialist-project-map-evidence">
    {milestone.completion_claim?.reason && <div>{milestone.completion_claim.reason}</div>}
    {(milestone.completion_claim?.evidence || []).map((item, index) => <code key={index}>{item}</code>)}
  </div>
);

export default function ProjectMapGoals({ milestones, editing, disabled, reviewingMilestoneId, onChange, onReview }: Props) {
  const unfinished = milestones.map((item, index) => ({ item, index })).filter(({ item }) => item.status !== 'completed');
  const completed = milestones.filter((item) => item.status === 'completed');
  const change = (index: number, patch: Partial<ProjectMapMilestone>) =>
    onChange(milestones.map((item, i) => i === index ? { ...item, ...patch } : item));
  return (
    <div className="specialist-project-map-milestones">
      <div className="specialist-project-map-label-row">
        <span>Unfinished ({unfinished.length})</span>
        {editing && <Button size="small" type="text" icon={<PlusOutlined />} disabled={disabled}
          onClick={() => onChange([...milestones, { title: '', status: 'pending', focused: false }])}>Add goal</Button>}
      </div>
      {!unfinished.length && <Typography.Text type="secondary">
        {completed.length ? 'All goals accepted. Update only if there is new work.' : 'No goals yet.'}
      </Typography.Text>}
      {unfinished.map(({ item, index }) => {
        const awaiting = item.status === 'awaiting_user_acceptance';
        return <div key={item.milestone_id || index}
          className={`specialist-project-map-milestone-block ${item.status}${item.focused ? ' focused' : ''}`}>
          <div className="specialist-project-map-milestone">
            {editing && !awaiting ? <Input value={item.title} placeholder="A measurable goal" disabled={disabled}
              onChange={(event) => change(index, { title: event.target.value })} /> : <span>{item.title}</span>}
            {!editing && item.focused && <Tag color="blue">Current focus</Tag>}
            {awaiting && <Tag color="gold">Awaiting your acceptance</Tag>}
            {editing && <Checkbox checked={item.focused} disabled={disabled}
              onChange={(event) => change(index, { focused: event.target.checked })}>Focus</Checkbox>}
            {editing && !awaiting && <Button type="text" danger disabled={disabled} aria-label={`Remove goal ${index + 1}`}
              icon={<DeleteOutlined />} onClick={() => onChange(milestones.filter((_, i) => i !== index))} />}
          </div>
          {awaiting && <div className="specialist-project-map-acceptance">
            <Evidence milestone={item} />
            {!editing && <Space size={6} wrap>
              <Button size="small" type="primary" icon={<CheckOutlined />} disabled={disabled}
                loading={reviewingMilestoneId === item.milestone_id} onClick={() => onReview(item, 'accept')}>Accept completion</Button>
              <Button size="small" icon={<CloseOutlined />} disabled={disabled}
                onClick={() => onReview(item, 'reject')}>Return for changes</Button>
            </Space>}
          </div>}
        </div>;
      })}
      {completed.length > 0 && <details className="specialist-project-map-completed">
        <summary>Completed ({completed.length})</summary>
        {completed.map((item, index) => <div className="specialist-project-map-milestone-block completed" key={item.milestone_id || index}>
          <div className="specialist-project-map-milestone"><CheckOutlined /><span>{item.title}</span><Tag color="success">Accepted by you</Tag></div>
          {(item.completion_claim?.reason || item.completion_claim?.evidence?.length) ? (
            <details className="specialist-project-map-completion-evidence">
              <summary>Evidence</summary>
              <Evidence milestone={item} />
            </details>
          ) : null}
        </div>)}
      </details>}
    </div>
  );
}
