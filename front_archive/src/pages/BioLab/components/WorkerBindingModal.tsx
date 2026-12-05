import React from 'react';
import { Button, Modal, Tag } from 'antd';
import { LoadingOutlined } from '@ant-design/icons';
import type { WorkerRecommendationEntry } from '../BioLabTypes';

export interface WorkerBindingDragState {
  workerKey: string;
  workerId: number;
}

export interface WorkerBindingModalProps {
  open: boolean;
  width: number;
  loading: boolean;
  applyLoading: boolean;
  recommendations: WorkerRecommendationEntry[];
  selection: Record<string, number>;
  dragState: WorkerBindingDragState | null;
  getSelectionKey: (workerLike?: any) => string;
  onCancel: () => void;
  onApply: () => void;
  onSelectWorker: (workerKey: string, workerId: number) => void;
  onClearSelection: (workerKey: string) => void;
  onCreateFromTemplate: (workerKey: string) => void;
  onDragStart: (state: WorkerBindingDragState) => void;
  onDragEnd: () => void;
  onDropToSlot: (workerKey: string, workerId: number) => void;
}

const WorkerBindingModal = ({
  open,
  width,
  loading,
  applyLoading,
  recommendations,
  selection,
  dragState,
  getSelectionKey,
  onCancel,
  onApply,
  onSelectWorker,
  onClearSelection,
  onCreateFromTemplate,
  onDragStart,
  onDragEnd,
  onDropToSlot,
}: WorkerBindingModalProps) => {
  return (
    <Modal
      title="Specialist Binding"
      open={open}
      width={width}
      okText="Apply Bindings"
      cancelText="Cancel"
      onOk={onApply}
      onCancel={onCancel}
      confirmLoading={applyLoading}
    >
      <div style={{ marginBottom: 10, color: '#64748b', fontSize: 12, lineHeight: 1.7 }}>
        Select reusable profiles from <strong>Specialist Hub</strong>. Slots proposed by Project Flow are placeholders until you click <strong>Apply Bindings</strong>, at which point stable Specialist identities formally join the project team.
      </div>

      {loading ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#475569' }}>
          <LoadingOutlined spin />
          Loading Specialist recommendations...
        </div>
      ) : null}

      {!loading && recommendations.length === 0 ? (
        <div style={{ color: '#94a3b8' }}>The current plan has no bindable Specialist slots.</div>
      ) : null}

      {!loading && recommendations.length > 0 ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {recommendations.map((entry) => {
            const workerType = String(entry?.worker_type || '').trim();
            const rosterEntryId = String(entry?.roster_entry_id || '').trim();
            const currentWorkerId = Number(entry?.current_worker_id || 0);
            const recommendedWorkerId = Number(entry?.recommended_worker_id || 0);
            const workerKey = getSelectionKey({
              worker_type: workerType,
              roster_entry_id: rosterEntryId,
              worker_id: currentWorkerId || recommendedWorkerId || entry?.candidates?.[0]?.id,
            });
            const selectedWorkerId = Number(selection[workerKey] || 0);
            const recommendedWorkerName = String(entry?.recommended_worker_name || '').trim();
            const recommendedReason = String(entry?.recommended_reason || '').trim();
            const planWorkerName = String(entry?.plan_worker?.worker_name || `Specialist_${workerType}`).trim();
            const canCreateFromTemplate = !!entry?.can_create_from_template;
            const candidates = Array.isArray(entry?.candidates) ? entry.candidates : [];
            const selectedCandidate = candidates.find((item) => Number(item?.id || 0) === selectedWorkerId);
            const selectedCandidateLabel = String(selectedCandidate?.worker_name || '').trim();

            return (
              <div
                key={workerKey || workerType}
                style={{
                  border: '1px solid #e2e8f0',
                  borderRadius: 10,
                  padding: 12,
                  background: '#f8fafc',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 8 }}>
                  <div style={{ fontWeight: 600, color: '#1e293b' }}>{workerType}</div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    {rosterEntryId ? <Tag color="purple">{rosterEntryId}</Tag> : null}
                    {currentWorkerId > 0 ? <Tag color="default">Current #{currentWorkerId}</Tag> : null}
                    {recommendedWorkerId > 0 ? <Tag color="blue">Project Flow Recommended #{recommendedWorkerId}</Tag> : null}
                  </div>
                </div>

                <div style={{ marginBottom: 8, fontSize: 12, color: '#334155', lineHeight: 1.6 }}>
                  <div>
                    <strong>Project Flow Recommendation: </strong>
                    {recommendedWorkerId > 0
                      ? `${recommendedWorkerName || `Specialist #${recommendedWorkerId}`} (#${recommendedWorkerId})`
                      : 'No matching Specialist of this type is currently available in the registry.'}
                  </div>
                  {recommendedReason ? <div style={{ color: '#64748b' }}>Reason: {recommendedReason}</div> : null}
                  <div style={{ color: '#64748b' }}>Plan Template: {planWorkerName}</div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.35fr) minmax(240px, 0.85fr)', gap: 12, alignItems: 'start' }}>
                  <div>
                    <div style={{ fontSize: 12, color: '#475569', marginBottom: 6 }}>
                      Specialist Profile Candidates ({candidates.length})
                    </div>
                    {candidates.length > 0 ? (
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 10 }}>
                        {candidates.map((candidate) => {
                          const candidateId = Number(candidate?.id || 0);
                          const isSelected = candidateId > 0 && candidateId === selectedWorkerId;
                          const candidateName = String(candidate?.worker_name || `Specialist #${candidateId}`).trim();
                          const candidateTags = [
                            candidate?.has_snapshot ? 'Snapshot' : '',
                            candidate?.is_saved ? 'Saved' : '',
                            Number(candidate?.local_skills_count || 0) > 0 ? `Skills ${Number(candidate?.local_skills_count || 0)}` : '',
                            candidate?.low_signal ? 'Weak Match' : '',
                          ].filter(Boolean);

                          return (
                            <div
                              key={`${workerKey}_${candidateId}`}
                              draggable
                              onDragStart={() => onDragStart({ workerKey, workerId: candidateId })}
                              onDragEnd={onDragEnd}
                              onClick={() => onSelectWorker(workerKey, candidateId)}
                              style={{
                                border: isSelected ? '1px solid #1677ff' : '1px solid #dbe4ee',
                                borderRadius: 10,
                                padding: 10,
                                background: isSelected ? '#eff6ff' : '#fff',
                                cursor: 'pointer',
                                boxShadow: isSelected ? '0 0 0 2px rgba(22,119,255,0.12)' : 'none',
                              }}
                            >
                              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 6 }}>
                                <div style={{ fontWeight: 600, color: '#1f2937', fontSize: 13 }}>{candidateName}</div>
                                <Tag color={isSelected ? 'blue' : 'default'} style={{ marginInlineEnd: 0 }}>#{candidateId}</Tag>
                              </div>
                              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                                {candidateTags.length > 0
                                  ? candidateTags.map((tag) => (
                                      <Tag key={`${candidateId}_${tag}`} style={{ marginInlineEnd: 0 }}>{tag}</Tag>
                                    ))
                                  : <Tag style={{ marginInlineEnd: 0 }}>Library</Tag>}
                              </div>
                              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 6, fontSize: 11, color: '#64748b', marginBottom: 8 }}>
                                <div>Packages {Number(candidate?.packages_count || 0)}</div>
                                <div>Skills {Number(candidate?.local_skills_count || 0)}</div>
                              </div>
                              <Button
                                size="small"
                                type={isSelected ? 'primary' : 'default'}
                                block
                                onClick={(event) => {
                                  event.stopPropagation();
                                  onSelectWorker(workerKey, candidateId);
                                }}
                              >
                                {isSelected ? 'Selected' : 'Bind to Slot'}
                              </Button>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div style={{ color: '#94a3b8', fontSize: 12 }}>
                        No available candidates of this type exist in Specialist Hub.
                      </div>
                    )}
                  </div>

                  <div>
                    <div style={{ fontSize: 12, color: '#475569', marginBottom: 6 }}>
                      Project Team Slots
                    </div>
                    <div
                      onDragOver={(event) => {
                        if (dragState?.workerKey === workerKey) event.preventDefault();
                      }}
                      onDrop={(event) => {
                        event.preventDefault();
                        if (dragState?.workerKey === workerKey && Number(dragState?.workerId || 0) > 0) {
                          onDropToSlot(workerKey, Number(dragState.workerId));
                        }
                        onDragEnd();
                      }}
                      style={{
                        border: '1px dashed #94a3b8',
                        borderRadius: 10,
                        padding: 12,
                        background: dragState?.workerKey === workerKey ? '#f8fbff' : '#fff',
                        minHeight: 176,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div style={{ fontWeight: 600, color: '#1e293b' }}>
                        {selectedWorkerId > 0 ? 'Selected Specialist' : 'Drag a candidate here'}
                      </div>

                      {selectedWorkerId > 0 ? (
                        <>
                          <div style={{ fontSize: 13, color: '#0f172a' }}>
                            <strong>{selectedCandidateLabel || recommendedWorkerName || `Specialist #${selectedWorkerId}`}</strong>
                          </div>
                          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>Binding #{selectedWorkerId}</Tag>
                            {currentWorkerId > 0 && currentWorkerId === selectedWorkerId ? (
                              <Tag color="default" style={{ marginInlineEnd: 0 }}>Currently in Use</Tag>
                            ) : null}
                          </div>
                          <div style={{ fontSize: 12, color: '#64748b', lineHeight: 1.6 }}>
                            After you click "Apply Bindings", this Specialist will join the project team and be bound to this task slot.
                          </div>
                          <Button size="small" onClick={() => onClearSelection(workerKey)}>
                            Clear Selection
                          </Button>
                        </>
                      ) : canCreateFromTemplate ? (
                        <>
                          <div style={{ fontSize: 12, color: '#64748b', lineHeight: 1.6 }}>
                            No suitable registered Specialist is available. You can create a new profile from the plan template and add it to the project team.
                          </div>
                          <Tag color="gold" style={{ width: 'fit-content', marginInlineEnd: 0 }}>
                            Template: {planWorkerName}
                          </Tag>
                          <Button
                            size="small"
                            type={selectedWorkerId === -1 ? 'primary' : 'default'}
                            onClick={() => onCreateFromTemplate(workerKey)}
                          >
                            Create and Bind
                          </Button>
                        </>
                      ) : (
                        <div style={{ color: '#94a3b8', fontSize: 12 }}>
                          No candidates are available to drag in right now.
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
    </Modal>
  );
};

export default WorkerBindingModal;
