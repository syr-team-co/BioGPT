import React from 'react';
import { Button, message } from 'antd';
import { CopyOutlined } from '@ant-design/icons';
import { copyPathToClipboard } from '../WorkspaceFilePath';

export default function CopyPathButton({ path }: { path: string }) {
  return <Button type="text" size="small" className="nodrag nopan"
    icon={<CopyOutlined />} aria-label={`Copy path: ${path}`} title={`Copy path: ${path}`}
    style={{ flexShrink: 0, width: 26, height: 26, color: '#64748b' }}
    onPointerDown={event => event.stopPropagation()}
    onKeyDown={event => event.stopPropagation()}
    onKeyUp={event => event.stopPropagation()}
    onClick={async event => {
      // In a summary/Collapse header, copying must not toggle or open the row.
      event.preventDefault();
      event.stopPropagation();
      try {
        await copyPathToClipboard(path);
        message.success('Path copied');
      } catch {
        message.error('Unable to copy path. Check clipboard permissions and try again.');
      }
    }} />;
}
