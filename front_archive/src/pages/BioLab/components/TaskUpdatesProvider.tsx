import React, { createContext, useContext, useEffect, useState } from 'react';
import { createTaskUpdateRefresher, taskUpdatesWithProposal, type TaskProposalReceipt, type TaskUpdateInfo } from '../TaskUpdateUtils';
import { TASK_FILES_API } from '../../../apis/taskFiles';

const TaskUpdatesContext = createContext<Record<string, TaskUpdateInfo>>({});
export const useTaskUpdate = (actionId: string) => useContext(TaskUpdatesContext)[actionId];

export default function TaskUpdatesProvider({ projectPath, apiBaseUrl, children }: {
  projectPath: string; apiBaseUrl: string; children: React.ReactNode;
}) {
  const [snapshot, setSnapshot] = useState<{ project: string; data: Record<string, TaskUpdateInfo> }>({ project: '', data: {} });
  useEffect(() => {
    if (!projectPath) return;
    let request: AbortController | null = null;
    let previous = '';
    let revision = '';
    let last: Record<string, TaskUpdateInfo> = {};
    let lastFullAt = 0;
    const refresher = createTaskUpdateRefresher<Record<string, TaskUpdateInfo>>({
      isHidden: () => document.hidden,
      load: async () => {
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 8000);
      try {
        const params = new URLSearchParams({ project_path: projectPath, view: 'changes' });
        if (revision && Date.now() - lastFullAt < 120000) params.set('since', revision);
        const response = await fetch(`${apiBaseUrl}${TASK_FILES_API}/updates?${params}`, { signal: controller.signal });
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error('Unable to refresh task updates');
        if (payload.data?.unchanged && payload.data.revision === revision) return last;
        if (payload.data?.updates && payload.data.revision) {
          revision = payload.data.revision;
          lastFullAt = Date.now();
          last = payload.data.updates;
          return last;
        }
        return payload.data;
      } finally { window.clearTimeout(timeout); request = null; }
      },
      publish: data => {
        const serialized = JSON.stringify(data);
        if (serialized !== previous) {
          previous = serialized;
          setSnapshot({ project: projectPath, data });
        }
      },
    });
    const invalidate = (event: Event) => {
      const receipt = (event as CustomEvent<Partial<TaskProposalReceipt>>).detail;
      if (receipt?.projectPath && receipt.projectPath !== projectPath) return;
      if (receipt?.projectPath === projectPath && receipt.actionId && receipt.planningRunId) {
        previous = '';
        setSnapshot(old => ({ project: projectPath, data: taskUpdatesWithProposal(
          old.project === projectPath ? old.data : {}, receipt as TaskProposalReceipt) }));
      }
      revision = '';
      refresher.invalidate();
    };
    void refresher.refresh();
    const timer = window.setInterval(refresher.refresh, 10000);
    window.addEventListener('task-bundle-updated', invalidate);
    document.addEventListener('visibilitychange', refresher.refresh);
    return () => {
      refresher.dispose(); request?.abort(); window.clearInterval(timer);
      window.removeEventListener('task-bundle-updated', invalidate);
      document.removeEventListener('visibilitychange', refresher.refresh);
    };
  }, [projectPath, apiBaseUrl]);
  return <TaskUpdatesContext.Provider value={snapshot.project === projectPath ? snapshot.data : {}}>{children}</TaskUpdatesContext.Provider>;
}
