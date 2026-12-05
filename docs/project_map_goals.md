# Project Map: goals and focus

## MapCore implementation status

On the `project-awareness` branch, goal/aim business commands and local-browser
route adapters also support explicitly MapCore-bound SQL projects. Goals are
normalized HiRes records; Awareness supplies their bounded outline and changes.
The Specialist goal tool is registered in native/JSON Chat. Runtime submits
completion claims through the validated result-review callback.
Bladder_scRNA was activated on 2026-10-02. See `mapcore_architecture.md` for native
ownership, deployment and rollback; unmarked projects retain the legacy path.

The Project Map stays in the existing Specialist / Observer / Gateway flow.
It is not a task queue or another engine.

- **Overall goal**: editable by the user; AI Update preserves an existing goal.
- **Unfinished**: the goal list, including goals awaiting human acceptance.
- **Current focus**: a boolean marker on any unfinished goal, editable through
  Edit and Save. Several goals can be focused for parallel work. It does not
  start a task or assert that a Runtime is running.
- **Completed**: user-accepted goals in a disclosure section closed by default.
  Expanding it shows retained completion evidence. Accepted goals cannot be
  renamed, removed or reopened by a normal map update.

## Update

Update asks the bound Specialist for an editable draft based on the saved map,
current project state, latest reviewed result and recent conversation. Save
applies the draft with optimistic map-version checking; Cancel discards it.
Unsaved manual edits must be saved or cancelled before another Update.

An initial draft normally suggests 3–5 measurable goals. Later updates append
only genuinely needed goals (usually 1–3); this is guidance, not a quota. All
existing goals survive omitted model output. There is no seven-goal truncation
or requirement to finish a batch before adding more. Duplicate titles are
deduplicated. A 100-goal safety limit returns an error instead of discarding data.
When the overall outcome is achieved, the model is told not to invent more work.

Update never starts execution or grants acceptance. Evidence-backed completion
claims enter HiRes through validated Specialist requests / reviewed execution
results, become awaiting_user_acceptance, and require the protected
browser acceptance operation. A draft cannot forge claim/review fields.

## Compatibility and context

Milestone IDs, claims, reviews and Observer history are retained. Historical
phase/current_task/next_step fields remain replayable for compatibility but
are absent from the frontend and active map context. Legacy in_progress goals
default to focused unless an explicit focused flag exists. Acceptance clears
focus. Observer's budgeted context prefers focused, unfinished and awaiting
goals before completed goals, retaining completion counts and a paginated
query for the full list. No extra LLM call is needed to construct this context.
