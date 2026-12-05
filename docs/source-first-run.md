# Source-first Runs (opt-in)

## Deployment default (2026-12-05)

A deployment can make source-first what the UI proposes when a human clicks Start. This does not change
admission: the server still never opts in on an omitted profile, and every check below still applies.

| Variable | Meaning |
| --- | --- |
| `BIOGPT_SOURCE_FIRST=1` | admit explicitly selected source-first Runs (unchanged) |
| `BIOGPT_SOURCE_FAST_EXPERIMENT=1` | admit explicitly selected `source_fast_options` (unchanged) |
| `BIOGPT_DEFAULT_EXECUTION_PROFILE=source-first-v1` | the UI proposes source-first for a new Run |
| `BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS=a,b,c` | options the UI adds to that proposal |

`GET /api/mapcore/start-defaults` reports the proposal (`{"execution_profile": null}` unless the default is
set **and** admissible). On Start the UI then:

1. sends the proposal explicitly to `start-preview` and repeats it in `confirm` (it is part of the approval hash);
2. sends **no** selection for Resume, which inherits the source Run's frozen profile;
3. if source-first cannot admit the task (for example a legacy card without a complete original request)
   but a standard preview succeeds, starts the standard Run and shows the server's reason. If the standard
   preview fails too, the original error is shown and nothing starts.

The variables are read by the backend process at preview/confirm time only; the task runner does not need
them. To roll back, remove the two `BIOGPT_DEFAULT_*` variables (or `BIOGPT_SOURCE_FIRST`) and recreate the
backend container: new Runs are standard again, existing Runs and Resume keep their frozen profile.

Evidence: the Round 5 BixBench comparison (2026-11-27) used `source-first-v1` with
`conditional_finish,first_tool_timing,warm_first_tool` through the explicit intake. The Chat-to-Plan path,
Run again and Resume under this default were checked on an isolated stack on 2026-12-05
(`performance_TEST/source_first_live_20261205/`).

## Current publication policy (2026-11-27)

Newly confirmed Runs, including standard, lean and source-first Runs, freeze
`publication_check_policy: files-only-v1`. Production does **not** request an
additional model verdict before delivering their results. File Service still
checks the actual output files, Run ownership, paths, hashes and changes since
`finish_task`; any explicitly declared JSON delivery format is also checked.
Source-first retains its deterministic finish receipt and drift checks, but an
`unverified` interpretation no longer triggers an LLM review or blocks delivery
solely because a reviewer cannot inspect the complete input data.

The saved check identifies its scope as file integrity and declared format,
with `scientific_validation: false`. It is not a certificate of answer accuracy.
Existing verdicts and benchmark records are not changed or republished. Resume
inherits the original frozen policy; a newly confirmed rerun uses the current
file-only policy. The model-review protocol described below remains only for
historical contracts and their recovery, not as the production default.

## Historical profile and review protocol

`source-first-v1` is an experimental **per-Run human selection**, not a new
default. It keeps the task card, independent Run and file service. The final
answer follows the original question, not a planner's paraphrase. Scientific
methods or populations specified by the user are binding; planner suggestions
can be corrected using actual evidence without changing the question.
Confirmed output paths specify where files belong, not which scientific
quantity to compute.

### Try it in an isolated project

1. Enable `BIOGPT_SOURCE_FIRST=1` for the isolated application. To **create**
   v2 Plans also set `BIOGPT_CONTRACT_V2=1`. This mode does not require the
   RC1 lean or analysis-selection flags. Do not change the production service.
2. Save a v2 Plan through Specialist Chat. Alternatively a local human client
   can `POST /api/mapcore/lean-plan` with `execution_profile: "source-first-v1"`
   and the usual project, Specialist, original request, inputs, outputs and
   idempotency fields. This saves a card; it does not select or start its Run.
3. Use `GET /api/mapcore/start-preview` with the project path, action ID and
   `execution_profile=source-first-v1`. Optional `delivery_checks` is the same
   bounded, Run-relative JSON-object format used by the lean route (encode as
   JSON in the query). Do **not** supply `analysis_selection_policy`.
4. Inspect the snapshot and submit the regular, human-only
   `POST /api/worker/execution-session/actions/confirm` with the returned
   approval hash and matching selections, plus its normal project/session,
   action/version and request-ID fields. Merely enabling the flag, clicking
   default Run, or writing a profile name in a model Plan does not opt in.

Only a verifiable, complete user request is admissible. A historical v1 card
may have only a truncated prefix: send the full wording in a new v2 Chat
submission or explicit intake. If a saved form appears to have promoted
unchanged planner text into a user requirement, restate the intended constraint
in the user request and remove the ambiguous form row. If a genuinely human-
entered constraint contradicts the question, ask for clarification. Archived
requests are read-only context: only whole earlier messages within a bounded
budget are shown; otherwise there is a reference, never an isolated substring
that could invert a negation. Do not repair old results or relabel a guess as user input.

The fast publication check is narrow: only an unqualified count or p-value
question whose target and answer can be matched mechanically to actual,
verified result data can pass without another model call. This is not a
statistical-validity certificate. Ambiguity, substantive corrections and other
targets require evidence-based assessment; the mere presence of an image or
PDF with no checkable text evidence is not an implicit pass. No silent
reanalysis is authorized to fix presentation.

### Server-verified input evidence in read-only review

When semantic review is needed, the server now supplies bounded original text
from **declared inputs only**, together with file hashes and a Run/contract-bound
receipt. The reviewer need not trust a report's unsupported assertion that an
input says something. Input text is still untrusted data, never instructions,
and verified provenance is **not** proof that a calculation or inference is right.

An executor may optionally include the following in its existing `finish_task`
call; it does not need an extra tool call or generated evidence file:

```json
{"source_submission":{"input_citations":[{"path":"inputs/methods.txt","quote":"Exact text copied from the input."}]}}
```

The server checks each quote literally in that authorized regular file.
Invented quotes, undeclared paths, links and hidden/control files cannot gain
read authority. Missing citations do not by themselves fail an otherwise
supported result: the server also selects bounded previews of declared inputs.
Limits are 12 files, 1 MiB per text file, 2 MiB read and 32,000 preview characters;
directory discovery is bounded. Large/binary/omitted files are disclosed, not
silently treated as fully inspected. Review can still fail for insufficient
evidence. Deterministic eligible completions add no model call or input scan.

Input witnesses are saved with acceptance and rechecked before publication,
including interrupted-publication recovery. Changed inputs invalidate that
review. Historical acceptance records remain readable; no old Run is rejudged
or published by this change.

### Review citation recovery and audit

Semantic review advertises stable `E1`, `E2`, … evidence IDs pointing to the
bounded server-verified previews. Legacy exact paths remain accepted. Known
project/Run-relative path presentation and CRLF/LF differences can be resolved
without a model call, but the stored citation must still be a literal contiguous
substring of the selected original preview. No fuzzy matching, paraphrases,
joined passages, guessed basenames or undeclared file reads are allowed.

If an otherwise valid **pass** verdict has a bad citation, permit at most one
citation-only correction. Its verdict and explanation cannot change, and it
cannot edit or recompute any result. A real fail verdict is not retried as a
format issue. An unresolved citation is a review-protocol error with retained
private outputs, not evidence that the analysis was scientifically wrong.

Before parsing each reply, persist the bounded raw final review (12,000
characters, SHA-256 and truncation/sanitization flags), then its exact validation
reason. The full preview/ID map and both attempts are in private SessionStore
`scope=runtime:<run_id>`, `key=source_review_audit`. The acceptance check also
retains the attempts and evidence-ID map, including on review failure. These
are system records, not new project deliverables or files sent to the executor.
Historical missing replies cannot be reconstructed by this change.

### Roll back admission

Omit the profile for standard new Runs, or disable `BIOGPT_SOURCE_FIRST` in
the isolated configuration to reject new source-first confirmations. Existing
queued/active Runs and Resume use their already frozen profile, independent
of the flag. Do not replace running binaries with code that predates the
profile until those Runs have finished. There is no result migration, change
to RC1, or new filesystem permission.
