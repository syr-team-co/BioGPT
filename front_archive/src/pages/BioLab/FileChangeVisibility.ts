type FileChange = {
  status: string;
  managed_change?: boolean;
  authority?: string;
  requested_by?: { kind?: string } | null;
};

const activeStatuses = new Set(['pending', 'queued', 'running', 'partial', 'stopped', 'failed']);

export function visibleFileChanges<T extends FileChange>(items: T[], history = false, chatOnly = false): T[] {
  if (history) return items;
  if (chatOnly) {
    // Card/file-tree commands already have their own human interaction. Chat
    // is only for outstanding Specialist proposals, not a second history view.
    return items.filter(item => activeStatuses.has(item.status)
      && (item.authority !== 'mapcore' || item.requested_by?.kind === 'specialist'));
  }
  const lastSuccess = items.find(item => item.managed_change && item.status === 'succeeded');
  return items.filter(item => activeStatuses.has(item.status) || item === lastSuccess);
}
