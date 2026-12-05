export type TaskChangeAssessment = {
  scope_kind?: string; operations?: string[];
  change_summary?: string; execution_strategy?: 'reuse' | 'rebuild'; proposal_id?: string;
  // Read-only compatibility for old saved proposals and runs.
  scale?: 'full' | 'major' | 'minor'; reason?: string;
  reuse?: string[]; recompute?: string[]; add?: string[]; replace?: string[]; delete?: string[];
};

export const taskOperationLabel = (operation: string) => ({ first_run: 'First run', append: 'Append', modify: 'Modify', remove: 'Remove' } as Record<string, string>)[operation] || operation;

export function taskChangeView(value?: TaskChangeAssessment | null) {
  return { summary: value?.change_summary || value?.reason || "No change summary recorded",
    strategy: value?.execution_strategy === 'rebuild' || (!value?.execution_strategy && value?.scale === 'full')
      ? "Rebuild from scratch" : "Revise existing results" };
}

export const planDiffFieldLabel = (field: string) => ({
  title: "Title", instruction: "Task instructions", specialist_plan: "Execution steps", inputs: "Inputs",
  expected_outputs: "Expected outputs", completion_criteria: "Completion criteria", planned_skills: 'Skills',
  code_provenance: "Reference code", target_milestone_ids: "Linked milestones", risk_level: "Risk level",
  resource_request: "Resource requirements", execution_mode: "Execution strategy", staged_notebook: "Legacy notebook",
} as Record<string, string>)[field] || field;
