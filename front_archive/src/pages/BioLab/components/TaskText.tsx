import React, { useState } from 'react';
import { Button } from 'antd';

/** Display shortening only: the complete saved text is always available. */
export default function TaskText({ text, limit = 240 }: { text: string; limit?: number }) {
  const [expanded, setExpanded] = useState(false);
  const long = text.length > limit;
  return <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', lineHeight: 1.55 }}>
    {long && !expanded ? text.slice(0, limit).trimEnd() + '…' : text}
    {long && <Button type="link" size="small" style={{ paddingInline: 0, marginLeft: 6 }}
      aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>{expanded ? 'Show less' : 'Read more'}</Button>}
  </div>;
}
