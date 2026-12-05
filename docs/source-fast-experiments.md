# Source-first latency experiments (not a default rollout)

The default, existing Runs and the tagged RC1 have no new experiment selection.
With `BIOGPT_CONTRACT_V2=1`, `BIOGPT_SOURCE_FIRST=1` and
`BIOGPT_SOURCE_FAST_EXPERIMENT=1`, a human may explicitly choose
`execution_profile=source-first-v1` and a JSON array `source_fast_options`
on both start-preview and confirmation. The sorted list is hashed with the
approval snapshot. Resume inherits it from its source Run regardless of new
admission flags; it cannot be changed mid-Run. An environment flag alone does
not select anything. No model submission tool gets this argument.

| Selection | What changes | What does not |
| --- | --- | --- |
| `conditional_finish` | The final standalone `write_and_run` may request `finish_if_verified=true`. It needs a frozen numeric answer field, a declared answer JSON and exactly one explicit results CSV. The server derives the numeric summary from checked bytes; model stdout is not proof. | Script success alone never publishes. File Service verifies **all** declared outputs, binds identity and hashes, and the existing source review / publication check still decides. Ambiguous primary rows fall back to explicit finish on the same files. Installation, batch, corrective or blocked submissions use the ordinary path. |
| `first_tool_timing` | Nested spans break down the first Docker-backed operation in the attempt (including write/read or stream legs). | A project-map lookup has no Docker time. Exit receipt is not DB persistence or model wait. Do not add a child span to its parent. |
| `warm_first_tool` (requires timing) | On an actual environment cache miss, batch the existing probes inside the same container. | No eager container start, interpreter override, shared cache between Specialists, relaxed protection or change to environment invalidation. Historical measurement records are not included in this public snapshot. |
| `compact_first_turn` | Shorter JSON-protocol tool index: current Run gets directly usable common signatures and exact rare-tool schemas on demand via `describe_run_tool`. | Same actual tool validation, user wording, Specialist notes/Skills, history, resume and file policy. Native-function transports retain the full native schema. Measure in separate A/B; a rare lookup can cost a round. |
| `shadow_checks` | **After** the durable authoritative verdict, optionally compare an independently specified arithmetic operation to the verified answer; trace `would_match`, `would_differ`, or `abstain` with the actual review status. | No model call, no prompt hint, output mutation, acceptance override or publication grant. On recovery a previous verdict is reused; telemetry is best effort, not evidence of authority. |

### P2 shadow specification

Optional `BIOGPT_SOURCE_SHADOW_REGISTRY` points to a small operator-controlled
**host** file outside all project/worker write grants, not a path a model supplies.
Registry/envelope example (placeholder identifiers; no expected numeric answer is stored):

```json
{"schema":"source-shadow-registry-v1","sources":{"<sha256 of verbatim request>":{
  "operator":"pooled_fraction","columns":{"numerator":"positive","denominator":"tested"},
  "places":null,
  "input":{"path":"inputs/data.csv","bytes":123,"sha256":"<sha256 of frozen input bytes>"}
}}}
```

Supported operations are precisely a pooled fraction (sums, not an average
of group fractions), count after the latest numeric revision per distinct ID
and exact label match, and median of within-ID follow-up minus baseline for
complete unique pairs. No implicit missing-value exclusion or tie-breaking.
`places` is null for comparison without rounding or 0–12 for decimal ties-to-even.
Only use a spec when those rules match the full human question. The actual
input must be an enumerated launch-time raw input, fit within 256 KiB and
match the specified bytes; both input and answer use bounded no-follow reads.
Missing specs, extra human scope, unbound paths, changed hashes and ambiguous
operations abstain. A match is consistency with this specific calculation,
not independent certification of biological/statistical correctness.

### Experiment interpretation

Keep candidate, tagged RC1 and native CLI separate from real projects. Freeze
questions, independent exact oracles, prompt, input, model, container, output
requirements, timeouts and scoring before revealing any outcomes. Record
format repairs, conditional requests **and actual acceptances**, model turns,
file verification and wall time. Separate the first-response endpoint from
first full response and from total time. Compare identical context A/B pairs
separately from the formal three-arm results. A small pilot is not evidence
of accuracy non-inferiority or grounds to change the default.

### Verification on the candidate worktree

On 2026-11-22, the selected Run/contract/lifecycle/worker/JSON/context suite
passed 241 tests; the related MapCore, publication, handoff and environment
regression suite passed 293. The opt-in Docker cases skipped by those two
commands were run separately: 21 passed on the base image; the remaining
four R cases passed on the local R benchmark image (two storage modes).
These counts are functional regression evidence, **not** model-answer trials.
The shadow fixtures include six positive/negative numerical controls across
three operations, plus stale inputs, hard/symbolic links, missing scope,
ambiguous rows, and a broken observer after each kind of real verdict.
Two additional real MapCore Run fixtures (mock reviewer, real file reads,
receipts and publication) exercise agreement and deliberate disagreement.
Both publish exactly the same unmodified submitted answer on a primary pass;
only the diagnostic trace differs. These are not held-out accuracy samples.
