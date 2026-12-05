# MapCore tool queries

Specialist Chat and Task Agent use the same validated query boundary in
`backend/services/mapcore/tool_queries.py`. It reads SQL HiRes records only;
an explicitly MapCore-bound project never falls back to legacy task files.

- `explanation` is optional Tool Call receipt metadata. It stays in the recorded
  arguments and is not passed to the database query.
- Unknown arguments/tools are rejected with the supported schema/catalog.
  Nothing is executed as a fallback for an invented tool.
- List pages accept integer `limit` values from 1 to 40, default 20. Invalid
  pages return an actionable error, not silent truncation or coercion. Follow
  the returned `next_offset`; detail continuation also requires its `revision`.
- Chat query results carry the existing `project_task_query` marker so the
  model receives complete bounded JSON pages, not the generic 4k-truncated
  text output used for other tools. Continuation pointers remain readable.

## History identities

`query_project_map(view="versions")` retains its original meaning: immutable
database entity revisions. These are **not** Task Plan versions.

Use `query_project_map(view="task_versions", query="T025")` for Plan/Run history.
Each row includes the exact Run ID, recorded Plan/delivery version, pinned Plan
and contract references, status and output directory. Older Run records derive
missing identity fields from their pinned contract revision, never the current
plan. Large Tool Call traces are not loaded into this history response.

Select `version_plan` with an exact `execution_run_id` to read its frozen plan
in bounded JSON chunks. `version_diff` compares two exact Runs of the same task;
it describes planning changes, not executed changes or scientific verification.
`task_unit` can also select one exact Run. A Run from another task is rejected.

Historical `query_project_tasks` calls remain supported through the same boundary:
`versions` returns Run history, `version_plan` and `version_diff` retain their
selectors, and an exact `tasks` query includes published output paths. The modern
Chat and Task Agent catalogs (native and JSON) advertise only `query_project_map`,
not the compatibility alias. Task Agent dispatch retains the full registry while
its model catalog excludes tools marked `model_visible=False`. Corrective errors
also list only model-visible tools, and query follow-up hints name
`query_project_map` explicitly. Saved old calls and historical receipts are not
deleted or rewritten. Staged files are not published inputs; explicitly selected
historical artifacts can be archived and remain labeled as such.

All queries are read-only: they do not scan result directories, change task
state, acknowledge Session cursors, rerun analysis or publish outputs.
