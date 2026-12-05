export type TaskPlanningChatContext = {
  action_id: string; expected_action_version: number; operation: 'modify' | 'regenerate';
  task_no?: string; title?: string;
};
export const TASK_PLANNING_CHAT_EVENT = 'specialist-task-planning-chat';
export function taskPlanningForScope<T extends { scopeKey: string }>(planning: T | null, scopeKey?: string): T | null {
  return planning && scopeKey && planning.scopeKey === scopeKey ? planning : null;
}
export function taskPlanningRequest(context: TaskPlanningChatContext) {
  return { action_id: context.action_id, expected_action_version: context.expected_action_version, operation: context.operation };
}
export function taskPlanningPrefill(context: TaskPlanningChatContext) {
  const label = context.task_no || context.title || context.action_id;
  return context.operation === 'regenerate'
    ? `Please regenerate and save the plan for ${label} based on the current requirements. I will check the updated Task Plan and select Run when ready; do not start execution.`
    : `Please modify ${label}: `;
}
