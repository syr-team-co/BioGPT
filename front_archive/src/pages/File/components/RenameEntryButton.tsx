import React, { useState } from 'react';
import { Button, Input, message, Modal } from 'antd';
import { EditOutlined } from '@ant-design/icons';

export default function RenameEntryButton({ path, name, onChanged }: { path: string; name: string; onChanged: () => unknown }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(name);
  const [busy, setBusy] = useState(false);
  const rename = async () => {
    setBusy(true);
    try {
      const api = (process.env.REACT_APP_API_BASE_URL || '').replace(/\/$/, '');
      const response = await fetch(`${api}/api/files/rename`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path, name: value.trim() }) });
      const body = await response.json();
      if (!response.ok || body.code !== 200) throw new Error(body.msg || 'Rename failed');
      message.success('Renamed. File references updated.');
      setOpen(false);
      await onChanged();
      window.dispatchEvent(new CustomEvent('task-bundle-updated'));
    } catch (error) { message.error(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(false); }
  };
  return <><Button data-bio-help="files.rename" aria-label="Rename" className="file-tree-action-btn" type="text" size="small" icon={<EditOutlined />} onClick={() => { setValue(name); setOpen(true); }} />
    <Modal open={open} title="Rename" onCancel={() => setOpen(false)} onOk={() => void rename()} confirmLoading={busy} okButtonProps={{ disabled: !value.trim() || value.trim() === name }}>
      <Input data-bio-help="files.rename" aria-label="New name" value={value} onChange={(event) => setValue(event.target.value)} onPressEnter={() => { if (value.trim() && value.trim() !== name && !busy) void rename(); }} />
    </Modal></>;
}
