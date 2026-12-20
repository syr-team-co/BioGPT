import React, { useEffect, useState } from 'react';
import { Button, Input } from 'antd';
import { SendOutlined, StopOutlined } from '@ant-design/icons';

// Keep keystrokes local: typing must not rerender the project graph or transcript.
export default function SpecialistChatComposer({ sending, loadingHistory, uploading, attachmentCount, onSend, onStop,
  children, prefill, initialDraft, rememberDraft }: {
  initialDraft?: string; rememberDraft?: (value: string) => void;
  sending: boolean; loadingHistory: boolean; uploading: boolean; attachmentCount: number;
  onSend: (text: string) => void; onStop?: () => void | Promise<void>; children: React.ReactNode;
  prefill?: { token: number; text: string };
}) {
  const [draft, setDraft] = useState(initialDraft || '');
  const edit = (text: string) => { setDraft(text); rememberDraft?.(text); };
  useEffect(() => {
    if (prefill) setDraft(old => old && !old.includes(prefill.text) ? old + '\n' + prefill.text : (old || prefill.text));
  }, [prefill?.token]);
  const canSend = !sending && !uploading && (!!draft.trim() || attachmentCount > 0);
  const send = () => {
    if (!canSend) return;
    onSend(draft);
    edit('');
  };
  return <div data-testid="specialist-chat-composer" style={{ flexShrink: 0, minWidth: 0 }}>
    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end' }}>
      <div style={{ flexShrink: 0 }}>{children}</div>
      <Input.TextArea value={draft} autoSize={{ minRows: 3, maxRows: 6 }} onChange={(e) => edit(e.target.value)}
        style={{ flex: 1, minWidth: 0, resize: 'none', fontSize: 16, lineHeight: 1.65, padding: '10px 12px', borderRadius: 10 }}
        data-bio-help="canvas.compose"
        aria-label="Message Specialist" placeholder="Message Specialist…"
        onPressEnter={(e) => {
          if (!e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
        }} />
      <Button size="large" type={sending ? 'default' : 'primary'} danger={sending}
        style={{ flexShrink: 0 }}
        aria-label={sending ? 'Stop reply' : 'Send message'} data-bio-help={sending ? 'canvas.stopReply' : 'canvas.send'}
        icon={sending ? <StopOutlined /> : <SendOutlined />}
        onClick={sending ? onStop : send} disabled={sending ? !onStop : !canSend} />
    </div>
    <div style={{ marginTop: 8, fontSize: 13, color: sending ? '#2563eb' : '#64748b' }}>
      {sending ? "Replying… You can keep typing." : loadingHistory ? "Loading history… You can keep typing." : "Enter to send · Shift+Enter for a new line"}
    </div>
  </div>;
}
