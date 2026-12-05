# Opt-in analysis evidence v3

This path does not change the default, migrate historical contracts, or edit old
results. Admission requires `BIOGPT_LEAN_EXECUTION=1`,
`BIOGPT_LEAN_ANALYSIS_SELECTION=1`, and the additional
`BIOGPT_LEAN_ANALYSIS_V3=1`, plus explicit `execution_profile="lean-v1"`
and a human confirmation policy:

```json
{"version":"analysis-selection-v3","mode":"full","path":"deliverables/analysis_selection.json","answer_field":"answer"}
```

`format` selects mechanical normalization only. `full` additionally checks a
server-derived original-request quantity binding, recorded method consistency,
and the Run's append-only comparison history. The policy and source projection
are in the confirmation hash. Resume inherits them even after admission flags
are disabled; old v1/v2 Runs do not upgrade on Resume.

The minimal-draft `/api/mapcore/lean-plan` entry also requires
`BIOGPT_CONTRACT_V2=1`. To evaluate the shared kernel, explicitly set
`BIOGPT_AGENT_KERNEL_V2=1` as well. Configure both backend and runner; merely
setting flags does not make an ordinary UI Run select v3. Preview and confirmation
must use the same policy and source projection. Historical external evaluation
records are not included in this public source snapshot.

## Changes

- Resolve only unique verified Run-relative / evidence-directory paths. No
  basename search, absolute paths, symlink escape or legacy-result substitution.
- Keep analysis IDs separate from result row IDs. Data-selected analyses require
  an explicit relation verified in the actual CSV, not equal numeric values.
- Derive omitted display values and safely recognized original options in memory.
  Never change the actual final answer, result files or scientific statistic.
- Return independent bounded errors together. Metadata repairs stay in the same
  Run and must not replay completed analysis. Existing retry limits remain.
- Full mode recognizes only conservative count / p-value source syntax; unknown
  wording is not promoted to model-authored authority. Counts require actual
  unique member IDs, including header-only evidence for zero counts. A count
  cannot pass as a p-value merely by matching a numeric answer option.
- Persist comparisons actually observed by the finish validator, including those
  followed by an unresolved-conflict rejection. Removing an optional field cannot
  erase that history. Resume retains it; publication repeats verification without
  writing or generating another model review turn.
- Relevant DESeq2/enrichment hints ask for actual population/contrast/background/
  significance definitions during existing work. Recorded facts are checked
  against current-Run tables; missing dimensions remain explicit unverified
  warnings, not compulsory sensitivity reruns or invented scientific defaults.

## Limits

This is a bounded consistency gate, not independent scientific validation.
Unique IDs prove recorded cardinality, not biological inclusion criteria. A
recorded method table does not prove which parameters executed. Quotation
presence does not prove semantic entailment. Additional target table bindings
do not certify multiple final-answer fields. Comparisons never submitted or
otherwise observed are not detected. Changing a recorded comparison path or
column requires retaining the original evidence rather than silently removing it.

All final file publication, claim ownership, pause/cancel controls, current-Run
hash checks and output write boundaries remain on the existing execution path.
No normal successful v3 check makes an additional model call.

The development-only isolated pilot is stored locally under
`performance_TEST/lean_v3_20261119`; raw questions, answers, trajectories and
results are intentionally not part of the source release. It does not enable
this path in production.
