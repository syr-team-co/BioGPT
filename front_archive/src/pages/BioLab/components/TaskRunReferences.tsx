import React from 'react';

type RunReference = {
  reference_id?: string; path?: string; title?: string; source_type?: string;
  origin?: string; provided?: boolean; usage_status?: string; call_id?: string;
  text?: string; purpose?: string;
};

/** Render the selected Run's snapshot, never the Task's current reference list. */
export default function TaskRunReferences({ references, emptyText }: {
  references: RunReference[]; emptyText: string;
}) {
  return <div><strong>Ref</strong>{references.length > 0 ? <ul style={{ paddingLeft: 18, overflowWrap: 'anywhere' }}>
    {references.map((reference, index) => {
      const read = !!reference.call_id && reference.usage_status !== 'provided';
      const source = reference.origin === 'chat' ? 'From chat' : reference.source_type === 'pasted_text'
        ? 'Pasted text' : reference.source_type === 'upload' ? 'Uploaded file' : '';
      return <li key={reference.reference_id || reference.path || index} style={{ marginTop: 6 }}>
        <div>{reference.title || reference.path || 'Reference'}</div>
        <div style={{ color: '#64748b', fontSize: 12 }}>
          {source && <span>{source} · </span>}
          {reference.provided && <span>Provided for this run{read ? ' · ' : ''}</span>}
          {read && <span title={`Read in Tool Call ${reference.call_id}`}>Read</span>}
        </div>
        {reference.path && reference.title && <div style={{ color: '#64748b', fontSize: 12 }}>{reference.path}</div>}
        {reference.purpose && <div>{reference.purpose}</div>}
        {reference.text && <details style={{ marginTop: 4 }}>
          <summary style={{ cursor: 'pointer' }}>View reference text</summary>
          <pre className="nodrag nopan nowheel" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere',
            maxHeight: 260, overflow: 'auto', padding: 8, background: '#f8fafc', fontSize: 12 }}>{reference.text}</pre>
        </details>}
      </li>;
    })}
  </ul> : <div style={{ color: '#64748b', marginTop: 4 }}>{emptyText}</div>}</div>;
}
