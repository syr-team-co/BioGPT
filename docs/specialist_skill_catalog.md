# Specialist Skill catalog and read receipts

The Specialist System owns one catalog derived from the current instance plus enabled platform Skills.
Each entry exposes the canonical `skill_id`, system-owned display name, description and a tool-readable
`location`. Project-local Skills retain priority over a platform Skill with the same ID.

Project Chat reads the catalog using `read_specialist_file`; Manage Specialist and the execution Agent
use `read_file`. These are the existing tools, not a new Skill execution engine or a separate MCP server.
The prompt contains the catalog, not eagerly injected instruction bodies. A successful read returns
the instructions, their content hash, line range and a continuation pointer when needed.

Instance files use `/workspace/skills/...`. Platform Skills use the read-only virtual namespace
`/workspace/.specialist/builtin-skills/...`, resolved only by the catalog-aware read tools. They do not
require copying files into, installing packages in, or restarting the Specialist container. These virtual
locations are not shell paths. Host paths and other instances' files are never exposed through this resolver.

`planned_skills` is optional task-card metadata. New plans copy a catalog location plus reason; the server
supplies names and IDs. Exact legacy IDs and unique display names are supported without regex/fuzzy inference.
Unknown or ambiguous references produce visible warnings, not invented bindings or whole-card rejection.
They remain warnings in the runtime task message; an explicitly required missing capability must not be
silently claimed as available. Task creation does not imply a Skill was read or its procedure performed.

At execution start no planned Skill is automatically marked activated, and Skills are not an execution
whitelist. Successful catalog reads carry server-generated receipts in Tool Calls. Observer records
`specialist.skill.read`, linked to the instance, call and applicable chat/job/action/run IDs, with identity,
hash and line-range evidence rather than duplicated instructions. Failed or ordinary file reads produce
no Skill receipt. The compatibility `activated_skills` projection is updated only from read receipts;
old activation records are not relabeled as new read evidence. The Tool Calls UI shows “已读取 Skill”.

Skill selection does not change the confirmed task plan, input/output scope, authorization, scientific
completion checks or human milestone acceptance. Earlier run receipts/results remain unchanged. A hash
or read receipt proves what instruction text was read, not that the model correctly followed it.

Tests: `tests/test_specialist_skill_catalog.py`, the instance/Agent/Session tests, and targeted worker-route
tests cover title/ID/path references, ambiguity, disabled Skills, instance isolation, symlink escape,
pagination, native/JSON tool transports, Chat reads and preservation of task hashes.
