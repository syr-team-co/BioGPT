import React, { useEffect, useState } from 'react';
import { Button, Input, Space, Upload, message } from 'antd';
import { PaperClipOutlined } from '@ant-design/icons';
import type { ExecutionSessionAction } from '../BioLabTypes';
import { TASK_FILES_API } from '../../../apis/taskFiles';

/** References preserve human material uploaded here or selected from bound Chat. */
export default function TaskPlanResources({ action, compact = false, apiBaseUrl = '', projectPath = '' }: {
  action: ExecutionSessionAction; compact?: boolean; apiBaseUrl?: string; projectPath?: string;
}) {
  const skills = action.planned_skills || action.proposal?.planned_skills || [];
  const [refs, setRefs] = useState(action.user_references || []);
  const [currentVersion, setCurrentVersion] = useState(action.version);
  const [uploading, setUploading] = useState(false);
  const [referenceText, setReferenceText] = useState('');
  useEffect(() => {
    setRefs(action.user_references || []);
    setCurrentVersion(action.version);
  }, [action.action_id, action.version, action.user_references]);
  const listStyle: React.CSSProperties = { margin: '4px 0 0', paddingLeft: 18, overflowWrap: 'anywhere' };
  const canUpload = !compact && !!projectPath && action.authority === 'mapcore'
    && action.status === 'awaiting_confirmation' && !action.runtime_active;
  const uploadReference = async (file: File) => {
    setUploading(true);
    try {
      const form = new FormData();
      form.append('project_path', projectPath);
      form.append('expected_action_version', String(currentVersion));
      form.append('request_id', globalThis.crypto?.randomUUID?.() || `reference-${Date.now()}`);
      form.append('file', file);
      const response = await fetch(`${apiBaseUrl}${TASK_FILES_API}/${encodeURIComponent(action.action_id)}/references`, {
        method: 'POST', body: form,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Reference upload failed (${response.status})`);
      }
      setRefs(payload.data?.user_references || []);
      setCurrentVersion(Number(payload.data?.version || currentVersion));
      window.dispatchEvent(new CustomEvent('task-bundle-updated'));
      message.success('Reference attached to this task.');
    } finally {
      setUploading(false);
    }
  };
  const saveTextReference = async () => {
    const text = referenceText.trim();
    if (!text) return;
    setUploading(true);
    try {
      const response = await fetch(`${apiBaseUrl}${TASK_FILES_API}/${encodeURIComponent(action.action_id)}/references`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_path: projectPath,
          expected_action_version: currentVersion,
          request_id: globalThis.crypto?.randomUUID?.() || `reference-${Date.now()}`,
          name: 'Pasted reference',
          text,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || Number(payload?.code || 0) !== 200) {
        throw new Error(payload?.msg || `Reference save failed (${response.status})`);
      }
      setRefs(payload.data?.user_references || []);
      setCurrentVersion(Number(payload.data?.version || currentVersion));
      setReferenceText('');
      window.dispatchEvent(new CustomEvent('task-bundle-updated'));
      message.success('Pasted text attached to this task.');
    } finally {
      setUploading(false);
    }
  };
  return <div style={{ display: 'grid', gap: 8, minWidth: 0 }}>
    <div><span data-bio-help="canvas.skills"><strong>Skills</strong></span>
      {!skills.length ? <div style={{ color: '#64748b' }}>None specified.</div> : compact ? <div>{skills.length} planned</div> : <ul style={listStyle}>
        {skills.map(s => <li key={s.skill_id} title={s.location || s.skill_id}>{s.display_name || s.skill_id}</li>)}
      </ul>}
    </div>
    <div><span data-bio-help="canvas.reference"><strong>Reference</strong></span>
      {!refs.length ? <div style={{ color: '#64748b' }}>{compact ? 'None' : 'No user references added.'}</div> : compact ? <div>{refs.length} added</div> : <ul style={listStyle}>
        {refs.map(r => <li key={r.reference_id} title={r.mounted_path || r.text}>
          {r.source === 'pasted_text' ? `${r.name || 'Pasted reference'} · ${String(r.text || '').slice(0, 100)}` : r.name || r.original_name || r.path}
          {r.origin === 'chat' && <span style={{ color: '#64748b' }}> · From chat</span>}
          {r.purpose && <div style={{ color: '#64748b' }}>{r.purpose}</div>}
        </li>)}
      </ul>}
      {canUpload && <div style={{ display: 'grid', gap: 6, marginTop: 6 }}>
        <Input.TextArea data-bio-help="canvas.pasteReference" className="nodrag nopan" rows={3} maxLength={30000} value={referenceText}
          onChange={event => setReferenceText(event.target.value)}
          placeholder="Paste reference code, instructions, or notes here" />
        <Space size={6} wrap>
          <Upload multiple={false} showUploadList={false} beforeUpload={file => {
            void uploadReference(file as File).catch(error => message.error(String(error)));
            return Upload.LIST_IGNORE;
          }} disabled={uploading}>
            <Button data-bio-help="canvas.uploadReference" size="small" icon={<PaperClipOutlined />} loading={uploading}>Upload file</Button>
          </Upload>
          <Button data-bio-help="canvas.pasteReference" size="small" type="primary" loading={uploading} disabled={!referenceText.trim()}
            onClick={() => void saveTextReference().catch(error => message.error(String(error)))}>
            Add pasted text
          </Button>
        </Space>
      </div>}
    </div>
    {!compact && (action.skill_warnings || []).map((s, i) => <div key={i} style={{ color: '#ad6800' }}>{s}</div>)}
  </div>;
}
