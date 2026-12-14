import React, { lazy, Suspense } from 'react';
import { Button, Collapse, message } from 'antd';
import { CopyOutlined } from '@ant-design/icons';
import { copyText } from '../../utils/copyText';
import './index.scss';

function PlainCode({ code }: { code: string; language?: string }) {
  return <pre>{code}</pre>;
}

// Load language grammars only when an actual code panel is expanded.
const HighlightedCode = lazy(() => import('./HighlightedCode').catch(() => ({ default: PlainCode })));

interface Props {
  language: string;
  code: string;
  headerText?: string;
}

export default function CodeBlock({ language, code, headerText }: Props) {
  if (!code) return null;
  const copy = async () => {
    try {
      await copyText(code);
      message.success('Code copied');
    } catch {
      message.error('Could not copy code. Select the text to copy it manually.');
    }
  };
  return <Collapse size="small" className="code-block-container" items={[{
    key: 'code',
    label: headerText || language || 'View code',
    extra: <Button type="text" size="small" icon={<CopyOutlined />} onClick={event => {
      event.stopPropagation();
      void copy();
    }}>Copy code</Button>,
    children: <Suspense fallback={<PlainCode code={code} />}>
      <HighlightedCode code={code} language={language} />
    </Suspense>,
  }]} />;
}
