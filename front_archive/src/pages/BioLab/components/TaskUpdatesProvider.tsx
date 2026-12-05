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
    const refresher = createTaskUpdateRefresher<Record<string, TaskUpdateInfo>>({
      isHidden: () => document.hidden,
      load: async () => {
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 8000);
      try {
        const response = await fetch(`${apiBaseUrl}${TASK_FILES_API}/updates?${new URLSearchParams({ project_path: projectPath })}`, { signal: controller.signal });
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error('Unable to refresh task updates');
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
