import React, { useState } from 'react';
import { Button, Input, Select, Tooltip } from 'antd';
import { MessageOutlined, PlusOutlined, ArrowUpOutlined } from '@ant-design/icons';
import type { WorkerScopeRef, WorkerChatSessionState } from '../BioLabTypes';
import { chatDraftKey } from '../WorkspaceRoster';

type Props = {
  project: string;
  workers: WorkerScopeRef[];
  selected: string;
  onSelect: (key: string) => void;
  sessions: Record<string, WorkerChatSessionState>;
  drafts: Map<string, string>;
  drawerOpen: boolean;
  onAdd: () => void;
  onOpen: (worker: WorkerScopeRef) => void;
  onSend: (worker: WorkerScopeRef, text: string) => void;
  onFocusWorker: (worker: WorkerScopeRef) => void;
  hasAttachments: (key: string) => boolean;
};

function WorkspaceMessage({ worker, draftKey, drafts, onOpen, onSend, onFocusWorker, sessions, hasAttachments }:
  Props & { worker: WorkerScopeRef; draftKey: string }) {
  const [text, setText] = useState(() => drafts.get(draftKey) || '');
  const session = sessions[worker.scopeKey];
  const review = hasAttachments(draftKey) || session?.sending;
  const send = () => {
    if (!text.trim() || review) return onOpen(worker);
    // This action sends a chat turn, never a Run or a plan modification.
    onSend(worker, text.trim());
  };
  const name = worker.workerName || worker.workerType;
  return <>
    <Input.TextArea
      data-bio-help="canvas.compose" aria-label="Ask a Specialist" placeholder={'Ask ' + name + ' about this project…'}
      variant="borderless" autoSize={{ minRows: 1, maxRows: 4 }} value={text}
      onFocus={() => onFocusWorker(worker)}
      onChange={event => {
        const next = event.target.value;
        setText(next);
        if (next) drafts.set(draftKey, next); else drafts.delete(draftKey);
      }}
      onPressEnter={event => {
        if (event.shiftKey || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
        event.preventDefault();
        if (!event.repeat) send();
      }} />
    {review && <button type="button" className="workspace-draft-notice" onClick={() => onOpen(worker)}>
      {session?.sending ? 'Replying…' : 'Review files'}
    </button>}
    <Tooltip title="Open chat history and attachments">
      <Button type="text" aria-label="Open Specialist Chat" icon={<MessageOutlined />} onClick={() => onOpen(worker)} />
    </Tooltip>
    <Button type="primary" shape="circle" aria-label="Send to Specialist" data-bio-help="canvas.send"
      disabled={!text.trim() || Boolean(review)} icon={<ArrowUpOutlined />} onClick={send} />
  </>;
}

/** Independent of the worker selected for inspecting Tool Calls. */
export default function WorkspaceChatBar(props: Props) {
  const { project, workers, selected, onSelect } = props;
  const worker = workers.find(item => item.scopeKey === selected) || workers[0];
  if (!worker) return <div className="workspace-chat-invite">
    <Button type="text" data-bio-help="canvas.add" icon={<PlusOutlined />} onClick={props.onAdd}>Add Specialist</Button>
  </div>;
  const key = chatDraftKey(project, worker.scopeKey);
  return <section className="workspace-chat-bar" aria-label="Project chat">
    <Select aria-label="Chat Specialist" className="workspace-chat-worker" variant="borderless"
      value={worker.scopeKey} onChange={onSelect} popupMatchSelectWidth={220}
      options={workers.map(item => {
        const name = item.workerName || item.workerType;
        const duplicate = workers.some(other => other !== item && (other.workerName || other.workerType) === name);
        return { value: item.scopeKey, label: duplicate ? name + ' · #' + item.workerId : name };
      })} />
    {!props.drawerOpen && <WorkspaceMessage key={key} {...props} worker={worker} draftKey={key} />}
  </section>;
}
