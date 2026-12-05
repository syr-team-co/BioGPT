---
name: write-scientific-manuscript
description: Plan, draft, revise, and quality-check evidence-based scientific manuscripts or article-style reports. Use when a user requests a paper, manuscript, journal-style article, Methods/Results/Discussion narrative, figure-integrated scientific report, manuscript revision, or publication-ready DOCX/PDF based on project results.
---

# Write Scientific Manuscript

Turn verified project evidence into a coherent scientific argument. Treat manuscript writing as an evidence-synthesis workflow; use file-format tools only after the scientific content is sound.

## Workflow

1. Confirm the requested deliverable, audience, language, scope, and any journal/template constraints. Do not invent missing requirements.
2. Inspect the actual reports, tables, figures, scripts, parameters, and limitations. Build a claim-to-evidence map before drafting Results.
3. Define one central question and a short result storyline. Include only analyses that support that storyline or are necessary for reproducibility.
4. Select figures and tables by scientific role: cohort/input, quality control, main result, validation/comparison, and limitations where relevant. Read every selected artifact before interpreting it.
5. Draft the manuscript with an appropriate structure, normally Title, Abstract, Introduction, Methods, Results, Discussion, Limitations, Conclusions, Data/Code Availability, and figure legends.
6. Separate observation from interpretation. Quantify claims using actual values when available; label hypotheses and biological interpretations as such.
7. Run the quality gate in [quality-checklist.md](references/quality-checklist.md). Revise unsupported claims, inconsistent sample names, missing methods, broken figure references, and overstatement.
8. Produce the exact requested format. For DOCX/PDF delivery, first write an auditable Markdown source with local figure references, then call the generic `document_media` Tool to build, render, preview, and validate the files.

## Evidence rules

- Never describe an expected output as an observed result.
- Never infer biological significance from file existence alone; read the underlying table, plot, or report.
- Cite each central claim to a concrete project artifact and, when possible, a table column, figure, statistic, or analysis step.
- Preserve negative, ambiguous, and failed results when they affect interpretation.
- State missing metadata, untested assumptions, confounders, and analysis limitations explicitly.
- Do not fabricate citations. If literature retrieval was not performed, leave citation placeholders or state that references remain to be added.

## Deliverable contract

- Keep source text, selected-figure index, key findings/evidence table, and final deliverables inside the confirmed task output directory.
- Make the requested article itself an explicit output; a build script or summary is not a substitute.
- When producing an illustrated document, include captions that state what is shown, the comparison/grouping, and the main supported observation.
- For DOCX, require a readable `.docx`, rendered `.pdf`, page previews, and validation evidence. Review the page previews before claiming completion.

## Tool boundary

Use `document_media` for deterministic document conversion, rendering, preview generation, validation, and figure conversion. Do not treat it as the source of manuscript reasoning, scientific claims, or writing standards; those belong to this Skill and the Specialist's evidence review.
