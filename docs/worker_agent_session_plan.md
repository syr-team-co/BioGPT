# WorkerCenter Agent Session Roadmap

## Background

Current WorkerCenter Package Manager uses a temporary LLM planner per request:

```text
User message -> backend calls planner -> JSON action/plan -> execute -> reply
```

This works for structured package/environment tasks, but simple messages such as `hi` still pay the full planner cost. The long-term direction is to build a WorkerCenter session architecture inspired by OpenClaw: persistent worker sessions, scoped tools, traceable tool calls, and later context compaction/memory.

Do not implement fixed-answer shortcuts for conversational messages. The goal is a real session/agent architecture, not hardcoded replies.

## Implementation status

- 2026-06-10: Phase 1 prototype implemented.
  - Added `backend/services/biolab/worker/agent_session_service.py`.
  - Added `POST /api/worker/agent/chat` for chat-only persistent worker agent sessions.
  - Added `GET /api/worker/agent/session` for session inspection.
  - No tools are connected in this phase.
  - Existing Package Manager `/api/worker/train/chat` remains unchanged and separate.
- 2026-06-10: Phase 2 readonly tool bridge prototype implemented.
  - `POST /api/worker/agent/chat` now tries the approved readonly fast-route before ordinary chat.
  - Readonly tool turns execute through the existing Package Manager safety boundary and append to the same agent session history.
  - Tool results return `plan_trace`, `diagnostic_trace`, `runtime_command`, `output`, and `phase=phase2_readonly_tools`.
  - Non-tool messages still use Phase 1 ordinary chat.
  - This does not replace `/api/worker/train/chat`; old Package Manager remains separate.
- 2026-06-10: Phase 3 replacement path started.
  - WorkerCenter Package Manager drawer now defaults to Agent Session mode.
  - Legacy `/api/worker/train/chat` remains available by turning Agent Session off.
  - This is a guarded replacement path, not deletion of the legacy planner.
- 2026-06-10: Phase 3 backend default replacement implemented.
  - `/api/worker/train/chat` now defaults to the Agent Session path when there is no active background job/status follow-up.
  - Clients can force the legacy planner with `legacy_planner=true`.
  - The WorkerCenter UI sends `legacy_planner=true` only when the Agent Session switch is off.
- 2026-06-10: Phase 4 foundation implemented.
  - Agent session prompt now includes bounded context layers: worker `MEMORY.md`, worker `TOOLS.md`, and a project data root snapshot when folder is provided.
  - Agent sessions compact older turns into `agent_sessions/*.summary.md` once history exceeds the threshold.
  - Session inspection includes `session_summary`.
  - This is deterministic foundation compaction; richer LLM summarization can be added later.
- 2026-06-10: Phase 3 autonomous tool-use and mutating package migration implemented.
  - Agent Session now first uses fast readonly routes for common checks, then uses the existing Worker Chat JSON planner as an autonomous tool planner.
  - Planner-selected actions execute through existing `_train_exec_action`, preserving WorkerRuntime/container/shell/R safety boundaries.
  - Readonly planner actions return `phase=phase3_autonomous_readonly_tools`; install/uninstall actions return `phase=phase3_mutating_tools`.
  - Tool turns are written into the persistent agent history with `tool_result` metadata.
  - Legacy planner remains available with `legacy_planner=true`.
- 2026-06-10: Phase 4 UI/context metadata deepened.
  - Agent Session responses and session inspection now include `context_status` for worker memory, tools, project context, and summary availability.
  - WorkerCenter displays context availability in the Agent Session banner.
  - Agent install turns now keep the returned background job marker active in the UI so Stop/status handling remains usable.

## Phase 1: Session store + ordinary chat

Scope:

- Add a WorkerCenter session store keyed by worker identity, e.g.:
  - `worker_id`
  - `roster_entry_id`
  - mode such as `package-manager` or `worker-chat`
- Persist:
  - user/assistant messages
  - basic metadata
  - timestamps
  - worker identity snapshot
- Support ordinary chat only.
- Do not connect tools yet.
- Validate:
  - `hi` / short conversational messages are fast enough
  - conversation continuity works
  - worker identity stays stable
  - no Package Manager tool/planner is invoked for plain chat

Expected result:

```text
User message -> WorkerAgentSession -> normal assistant reply
```

No package/environment execution in this phase.

## Phase 2: Readonly tools

Add a small safe tool registry for readonly worker inspection.

Initial tools:

- `runtime.resolve`
  - Resolve tools such as `conda`, `R`, `Rscript`, `python`, `pip`.
- `package.check`
  - Check whether a package is available through conda/pip/R/auto.
- `package.list`
  - List installed packages from conda or pip.
- `r.eval`
  - Run readonly R inspection only.
  - Must block installs, downloads, system calls, file writes, graphics output, and other mutations.
- `shell.exec` only for narrowly allowed readonly commands such as:
  - `conda env list`
  - safe `which` / version checks

Safety requirements:

- Reuse current WorkerRuntime/container execution boundary.
- Do not let the agent run arbitrary shell directly.
- Keep `.biolab` protection intact.
- Tool outputs must be traceable and user-visible.

Expected result:

```text
User asks: conda 有几个环境？
Agent calls: runtime.resolve + shell.exec(conda env list)
Assistant replies: 当前 conda 只有 1 个环境：base。
```

## Phase 3: Replace Package Manager planner gradually

Goal:

- Let the session agent decide when to call tools instead of requiring the temporary JSON planner for every message.
- Keep the existing Package Manager planner as fallback during migration.

Migration strategy:

```text
WorkerAgentSession available -> use session agent
Session unavailable / timeout / unsupported task -> fallback to old planner
```

Requirements:

- Preserve frontend structures where possible:
  - `Structured plan`
  - `Diagnostic trace`
  - `Analysis Process`
- Map agent tool calls/tool results into the existing trace UI.
- Preserve existing safety rules for install/shell/mutating operations.
- Avoid deterministic fixed-answer shortcuts.

Expected result:

```text
User message -> persistent agent session -> tool calls if needed -> human answer + trace
```

## Phase 4: Context compaction and memory layering

Add OpenClaw-style context management adapted to syrBioGPT.

Layers:

1. Short-term session history
   - Recent WorkerCenter messages and tool traces.
2. Worker memory
   - Worker `MEMORY.md`, `TOOLS.md`, skill notes, package records.
3. Project memory/context
   - Project files, `.biolab` plan state, logs, outputs, project summaries.
4. Compacted summaries
   - Periodically summarize older session turns.
   - Keep important decisions, environment facts, failures, and user preferences.

Requirements:

- Keep worker memory and project memory separate.
- Do not leak private/global assistant memory into worker sessions.
- Maintain token budget controls.
- Store enough evidence for reproducibility: commands, tool results, artifact paths, and timestamps.

## Design principles

- Build a BioLab-specific AgentRuntime inspired by OpenClaw, rather than copying OpenClaw internals directly.
- Session architecture should be similar in spirit:
  - session store
  - context builder
  - tool registry
  - tool executor
  - trace mapper
  - compaction/memory later
- Preserve syrBioGPT’s domain safety boundaries.
- Do not bypass user-approved architecture with ad hoc shortcuts.
- Keep old planner fallback until the session agent is proven stable.

## Proposed modules

Potential backend modules:

```text
backend/services/biolab/worker/agent_session_service.py
backend/services/biolab/worker/agent_context_service.py
backend/services/biolab/worker/agent_tool_registry.py
backend/services/biolab/worker/agent_trace_mapper.py
```

Potential endpoints:

```text
POST /api/worker/agent/chat
GET  /api/worker/agent/session
POST /api/worker/agent/reset
```

## Validation checklist

Phase 1:

- `hi` does not invoke Package Manager planner.
- Response is not hardcoded.
- Session remembers the previous short turn.
- Worker identity is correct.

Phase 2:

- `conda env list` returns actual environment list.
- `R/Rscript` resolve status is accurate.
- `Seurat` check skips R eval if R/Rscript is unavailable.
- Readonly R validation blocks mutating code.

Phase 3:

- Agent tool calls render in WorkerCenter trace UI.
- Old planner fallback works.
- No safety regression for shell/install actions.

Phase 4:

- Old session turns compact correctly.
- Worker memory and project memory stay separated.
- Context size remains bounded.
