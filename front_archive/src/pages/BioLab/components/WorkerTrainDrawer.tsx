import React, { useRef, useEffect, useState } from 'react';
import { Button, Drawer, Radio, Select, Space, Tag, Spin, message as antdMessage } from 'antd';
import {
  ExperimentOutlined,
  HddOutlined,
  ClearOutlined,
  PlayCircleOutlined,
  CheckCircleOutlined,
} from '@ant-design/icons';
import type { ExecutionLog } from '../BioLabTypes';

export interface WorkerTrainDrawerProps {
  visible: boolean;
  workerName: string;
  workerId: number | null;
  currentFolder: string;
  apiBaseUrl: string;
  trainLogs: ExecutionLog[];
  onClose: () => void;
  onClearLogs: () => void;
  onSnapshotSave: (workerId: number) => void;
}

const WorkerTrainDrawer: React.FC<WorkerTrainDrawerProps> = ({
  visible,
  workerName,
  workerId,
  currentFolder,
  apiBaseUrl,
  trainLogs,
  onClose,
  onClearLogs,
  onSnapshotSave,
}) => {
  const [packages, setPackages] = useState<string[]>([]);
  const [method, setMethod] = useState<'pip' | 'conda'>('pip');
  const [installing, setInstalling] = useState(false);
  const [lastResult, setLastResult] = useState<{ success: boolean; summary: string } | null>(null);
  const logEndRef = useRef<HTMLDivElement>(null);

  // Auto-scroll log area when new entries arrive
  useEffect(() => {
    if (logEndRef.current) {
      logEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [trainLogs.length]);

  // Reset result when drawer closes
  useEffect(() => {
    if (!visible) {
      setLastResult(null);
      setInstalling(false);
    }
  }, [visible]);

  const handleInstall = async () => {
    if (!workerId || packages.length === 0) {
      antdMessage.warning('Please enter at least one package name.');
      return;
    }
    setInstalling(true);
    setLastResult(null);
    onClearLogs();
    try {
      const res = await fetch(`${apiBaseUrl}/api/worker/train/install`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          worker_id: workerId,
          packages,
          method,
          folder: currentFolder || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      const success = data.success === true || data.exit_code === 0;
      setLastResult({ success, summary: data.summary || (success ? 'Install succeeded.' : 'Install failed.') });
      if (!success) antdMessage.error('Install failed. See log for details.');
    } catch (e) {
      setLastResult({ success: false, summary: 'Network error.' });
      antdMessage.error('Network error during install.');
    } finally {
      setInstalling(false);
    }
  };

  const handleSaveSnapshot = () => {
    if (!workerId) return;
    onSnapshotSave(workerId);
  };

  const logAreaStyle: React.CSSProperties = {
    background: '#0f172a',
    borderRadius: 6,
    padding: '10px 12px',
    minHeight: 200,
    maxHeight: 380,
    overflowY: 'auto',
    fontFamily: 'monospace',
    fontSize: 11,
    lineHeight: 1.6,
    color: '#cbd5e1',
  };

  return (
    <Drawer
      title={
        <Space>
          <ExperimentOutlined style={{ color: '#8b5cf6' }} />
          <span>Specialist Package Environment — {workerName || 'Specialist'}</span>
        </Space>
      }
      placement="right"
      width={480}
      open={visible}
      onClose={onClose}
      destroyOnClose={false}
    >
      <Space direction="vertical" style={{ width: '100%' }} size={16}>
        {/* Package input */}
        <div>
          <div style={{ fontSize: 12, color: '#64748b', marginBottom: 6 }}>Package(s)</div>
          <Select
            mode="tags"
            style={{ width: '100%' }}
            placeholder='Type package names, press Enter to add (e.g. "scanpy", "numpy==1.26")'
            value={packages}
            onChange={setPackages}
            tokenSeparators={[',', ' ']}
            open={false}
            suffixIcon={null}
          />
        </div>

        {/* Method selector */}
        <div>
          <div style={{ fontSize: 12, color: '#64748b', marginBottom: 6 }}>Install method</div>
          <Radio.Group value={method} onChange={(e) => setMethod(e.target.value)} size="small">
            <Radio.Button value="pip">pip</Radio.Button>
            <Radio.Button value="conda">conda</Radio.Button>
          </Radio.Group>
        </div>

        {/* Action row */}
        <Space>
          <Button
            type="primary"
            icon={installing ? <Spin size="small" /> : <PlayCircleOutlined />}
            onClick={handleInstall}
            disabled={installing || !workerId || packages.length === 0}
            style={{ background: '#7c3aed', borderColor: '#7c3aed' }}
          >
            {installing ? 'Installing…' : 'Install'}
          </Button>
          <Button
            icon={<ClearOutlined />}
            size="small"
            onClick={() => { onClearLogs(); setLastResult(null); }}
            disabled={installing}
          >
            Clear log
          </Button>
        </Space>

        {/* Result badge */}
        {lastResult && (
          <Tag
            icon={lastResult.success ? <CheckCircleOutlined /> : undefined}
            color={lastResult.success ? 'success' : 'error'}
            style={{ whiteSpace: 'normal', wordBreak: 'break-all' }}
          >
            {lastResult.summary}
          </Tag>
        )}

        {/* Log area */}
        <div>
          <div style={{ fontSize: 12, color: '#64748b', marginBottom: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
            Install log
            {installing && <Spin size="small" />}
          </div>
          <div style={logAreaStyle}>
            {trainLogs.length === 0 && !installing && (
              <span style={{ color: '#475569', fontStyle: 'italic' }}>
                No logs yet. Enter packages above and click Install.
              </span>
            )}
            {trainLogs.map((log, idx) => {
              const color =
                log.type === 'error' ? '#f87171'
                : log.type === 'done' ? '#4ade80'
                : log.type === 'stdout' ? '#cbd5e1'
                : '#94a3b8';
              return (
                <div key={idx} style={{ color, marginBottom: 1, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                  {log.content}
                </div>
              );
            })}
            <div ref={logEndRef} />
          </div>
        </div>

        {/* Save snapshot */}
        <div style={{ borderTop: '1px solid #e2e8f0', paddingTop: 14 }}>
          <div style={{ fontSize: 12, color: '#64748b', marginBottom: 8 }}>
            After a successful install, save a snapshot to make packages permanent (docker commit).
          </div>
          <Button
            icon={<HddOutlined />}
            onClick={handleSaveSnapshot}
            disabled={installing || !workerId || lastResult?.success !== true}
            type={lastResult?.success ? 'primary' : 'default'}
            ghost={lastResult?.success === true}
          >
            Save Snapshot
          </Button>
        </div>
      </Space>
    </Drawer>
  );
};

export default WorkerTrainDrawer;
