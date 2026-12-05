import React from 'react';

/** Explicit file effects stay visible at approval, not hidden in plan diffs. */
export default function TaskPublicationSummary({ publication, root = '' }: { publication?: any; root?: string }) {
  if (!publication) return null;
  const destination = publication.destination || [root, publication.directory].filter(Boolean).join('/') || 'Task Unit folder';
  return <div style={{ fontSize: 13, overflowWrap: 'anywhere' }}>
    <div><strong>Results:</strong> {destination}</div>
    {(publication.replace || []).length > 0 && <div style={{ color: '#b45309' }}>
      <strong>Replace with backup:</strong><ul>{publication.replace.map((path: string) => <li key={path}>{path}</li>)}</ul>
    </div>}
    {(publication.remove || []).length > 0 && <div style={{ color: '#b91c1c' }}>
      <strong>Remove with backup:</strong><ul>{publication.remove.map((path: string) => <li key={path}>{path}</li>)}</ul>
    </div>}
    <div style={{ color: '#64748b' }}>Only reviewed results are published. Unrelated files stay unchanged.</div>
  </div>;
}
