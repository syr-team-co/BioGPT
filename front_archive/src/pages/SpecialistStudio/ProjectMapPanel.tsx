import React, { useCallback, useEffect, useState } from 'react';
import {
  Button,
  Card,
  Empty,
  Input,
  message,
  Space,
  Spin,
  Typography,
} from 'antd';
import {
  EditOutlined,
  ReloadOutlined,
  RobotOutlined,
  SaveOutlined,
} from '@ant-design/icons';
import './ProjectMapPanel.scss';

import { emptyMap, normalizeMap, ProjectMap, ProjectMapMilestone } from './ProjectMapModel';
import ProjectMapGoals from './ProjectMapGoals';

interface ReviewCapability {
  token: string;
  header_name: string;
  expires_at_unix: number;
  single_use: boolean;
}

interface MilestoneReviewCapabilities {
  milestone_id: string;
  expected_map_version: number;
  actions: Partial<Record<'accept' | 'reject', ReviewCapability>>;
}

interface ProjectMapPanelProps {
  projectPath: string;
  specialistInstanceId: string;
  specialistName?: string;
  apiBaseUrl: string;
}

const ProjectMapPanel: React.FC<ProjectMapPanelProps> = ({
  projectPath,
  specialistInstanceId,
  specialistName,
  apiBaseUrl,
}) => {
  const [projectMap, setProjectMap] = useState<ProjectMap>(emptyMap);
  const [draft, setDraft] = useState<ProjectMap>(emptyMap);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [editing, setEditing] = useState(false);
  const [reviewingMilestoneId, setReviewingMilestoneId] = useState('');
  const [reviewCapabilities, setReviewCapabilities] = useState<
    Record<string, MilestoneReviewCapabilities>
  >({});

  const loadMap = useCallback(async (quiet = false) => {
    const path = projectPath.trim();
    if (!path) {
      setProjectMap(emptyMap());
      setDraft(emptyMap());
      setReviewCapabilities({});
      setEditing(false);
      return;
    }
    if (!quiet) setLoading(true);
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/observer/project-map?project_path=${encodeURIComponent(path)}&specialist_instance_id=${encodeURIComponent(specialistInstanceId)}`,
      );
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || response.status) >= 400) {
        throw new Error(payload?.msg || `Failed to load Project Map (${response.status})`);
      }
      const next = normalizeMap(payload?.data?.project_map);
      const nextCapabilities = payload?.data?.review_capabilities;
      setProjectMap(next);
      setDraft(next);
      setReviewCapabilities(
        nextCapabilities && typeof nextCapabilities === 'object'
          ? nextCapabilities
          : {},
      );
      setEditing(!next.direction);
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Failed to load Project Map.');
    } finally {
      if (!quiet) setLoading(false);
    }
  }, [apiBaseUrl, projectPath, specialistInstanceId]);

  useEffect(() => {
    void loadMap();
  }, [loadMap]);

  const generateMapDraft = async () => {
    setGenerating(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/worker/project-map/draft`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath.trim(),
          specialist_instance_id: specialistInstanceId,
          instruction: projectMap.direction
            ? "Update the Project Map draft using the current project state and latest results."
            : "Generate a Project Map draft using the current project state and latest results.",
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || response.status) >= 400) {
        throw new Error(payload?.msg || `Unable to generate Project Map draft (${response.status})`);
      }
      const expectedVersion = Number(payload?.data?.expected_map_version ?? -1);
      if (expectedVersion !== projectMap.map_version) {
        await loadMap(true);
        throw new Error("Project Map has changed. Generate a draft from the latest version.");
      }
      const nextDraft = normalizeMap(payload?.data?.project_map);
      if (!nextDraft.direction || !nextDraft.milestones.length) {
        throw new Error("The AI returned an incomplete Project Map draft. Please retry.");
      }
      setDraft({ ...nextDraft, map_version: projectMap.map_version });
      setEditing(true);
      message.success("AI draft generated. You can edit it; changes are applied only after saving.");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Unable to generate Project Map draft.");
    } finally {
      setGenerating(false);
    }
  };

  const saveMap = async () => {
    if (!draft.direction.trim()) {
      message.warning("Enter the overall project goal first.");
      return;
    }
    setSaving(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/observer/project-map`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath.trim(),
          specialist_instance_id: specialistInstanceId,
          expected_map_version: projectMap.map_version,
          idempotency_key: `specialist-project-map:${specialistInstanceId}:${projectMap.map_version}:${Date.now()}`,
          project_map: {
            direction: draft.direction.trim(),
            milestones: draft.milestones
              .map((item) => ({ ...item, title: item.title.trim() }))
              .filter((item) => item.title),
          },
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || response.status) >= 400) {
        if (response.status === 409) {
          await loadMap(true);
          throw new Error("Project Map was updated elsewhere. The latest version has been loaded.");
        }
        throw new Error(payload?.msg || `Unable to save Project Map (${response.status})`);
      }
      const next = normalizeMap(payload?.data?.project_map);
      setProjectMap(next);
      setDraft(next);
      setReviewCapabilities({});
      setEditing(false);
      await loadMap(true);
      message.success("Project Map saved.");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Unable to save Project Map.");
    } finally {
      setSaving(false);
    }
  };

  const reviewMilestone = async (
    milestone: ProjectMapMilestone,
    action: 'accept' | 'reject',
  ) => {
    const milestoneId = String(milestone.milestone_id || '').trim();
    if (!milestoneId || milestone.status !== 'awaiting_user_acceptance') return;
    const capabilitySet = reviewCapabilities[milestoneId];
    const capability = capabilitySet?.actions?.[action];
    if (
      !capability?.token
      || capabilitySet.expected_map_version !== projectMap.map_version
    ) {
      await loadMap(true);
      message.warning("Acceptance details refreshed. Please confirm again.");
      return;
    }
    setReviewingMilestoneId(milestoneId);
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/observer/project-map/milestones/${encodeURIComponent(milestoneId)}/${action}`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            [capability.header_name]: capability.token,
          },
          body: JSON.stringify({
            project_path: projectPath.trim(),
            specialist_instance_id: specialistInstanceId,
            expected_map_version: projectMap.map_version,
            idempotency_key: `project-map:${specialistInstanceId}:${milestoneId}:${action}:${projectMap.map_version}`,
          }),
        },
      );
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || response.status) >= 400) {
        if (response.status === 409) {
          await loadMap(true);
          throw new Error("Project Map has changed. Review the latest state and confirm again.");
        }
        throw new Error(payload?.msg || `Unable to accept milestone (${response.status})`);
      }
      const next = normalizeMap(payload?.data?.project_map);
      setProjectMap(next);
      setDraft(next);
      setReviewCapabilities({});
      await loadMap(true);
      message.success(action === 'accept' ? "Completion accepted by you." : "Returned to the Specialist for further work.");
    } catch (error) {
      await loadMap(true);
      message.error(error instanceof Error ? error.message : "Unable to accept milestone.");
    } finally {
      setReviewingMilestoneId('');
    }
  };

  if (!projectPath.trim() || !specialistInstanceId.trim()) return null;

  return (
    <Card
      className="specialist-project-map"
      title={specialistName ? `${specialistName} · Project Map` : 'Project Map'}
      extra={editing ? (
        <Space>
          <Button
            icon={<RobotOutlined />}
            loading={generating}
            disabled={saving || JSON.stringify(draft) !== JSON.stringify(projectMap)}
            title="Save or cancel your edits before updating from project results."
            onClick={() => void generateMapDraft()}
          >
            {projectMap.direction ? "Update" : "Generate"}
          </Button>
          <Button
            onClick={() => {
              setDraft(projectMap);
              setEditing(false);
            }}
            disabled={saving || generating}
          >Cancel</Button>
          <Button
            type="primary"
            icon={<SaveOutlined />}
            loading={saving}
            disabled={generating}
            onClick={() => void saveMap()}
          >

            Save
          </Button>
        </Space>
      ) : (
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void loadMap()} disabled={generating || saving || Boolean(reviewingMilestoneId)} loading={loading}>Refresh</Button>
          <Button
            icon={<RobotOutlined />}
            loading={generating}
            disabled={loading || saving || Boolean(reviewingMilestoneId)}
            onClick={() => void generateMapDraft()}
          >
            {projectMap.direction ? "Update" : "Generate"}
          </Button>
          <Button icon={<EditOutlined />} disabled={generating || loading || Boolean(reviewingMilestoneId)} onClick={() => setEditing(true)}>Edit</Button>
        </Space>
      )}
    >
      <Spin spinning={loading}>
        {editing || projectMap.direction ? (
          <div className={editing ? 'specialist-project-map-editor' : 'specialist-project-map-view'}>
            {editing ? (
              <label>
                <span>Overall goal</span>
                <Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} value={draft.direction}
                  disabled={saving || generating}
                  placeholder="What should this project ultimately achieve?"
                  onChange={(event) => setDraft((current) => ({ ...current, direction: event.target.value }))} />
              </label>
            ) : (
              <div className="specialist-project-map-direction">
                <Typography.Text type="secondary">Overall goal</Typography.Text>
                <Typography.Title level={4}>{projectMap.direction}</Typography.Title>
              </div>
            )}
            <ProjectMapGoals milestones={(editing ? draft : projectMap).milestones}
              editing={editing} disabled={saving || generating || Boolean(reviewingMilestoneId)}
              reviewingMilestoneId={reviewingMilestoneId}
              onChange={(milestones) => setDraft((current) => ({ ...current, milestones }))}
              onReview={(milestone, action) => void reviewMilestone(milestone, action)} />
            <Typography.Text type="secondary">
              {editing ? 'Review the draft, then Save. No tasks will start.'
                : 'Update reviews project progress and suggests goals only when needed. Completed goals require your acceptance.'}
            </Typography.Text>
          </div>
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Define an overall goal to start tracking progress." />
        )}
      </Spin>
    </Card>
  );
};

export default ProjectMapPanel;
