"""Compact instructions for an explicitly selected evidence policy.

No tools, model calls, task-specific answers, or environment discovery. The same
instructions can be supplied to an isolated native comparator before a trial.
"""
import json

from .execution_profile import ANALYSIS_FIELD, ANALYSIS_V2_VERSION, ANALYSIS_V3_VERSION, validate_analysis_policy


def analysis_selection_context(contract):
    if ANALYSIS_FIELD not in contract:
        return ""
    policy = validate_analysis_policy(contract[ANALYSIS_FIELD])
    if policy["version"] == ANALYSIS_V3_VERSION:
        return _v3_context(contract, policy)
    if policy["version"] == ANALYSIS_V2_VERSION:
        return _v2_context(contract, policy)
    binding = ""
    if "answer_field" in policy:
        binding = (f" Final result must bind {contract['delivery_checks']['path']} "
                   f"field {policy['answer_field']!r}; not_applicable does not waive this result binding.")
    return f"""
[Analysis-selection evidence v1; human-selected, current Run only]
Write {policy['path']} alongside the requested analysis script/results and include it in finish_task outputs.{binding}
Produce this evidence in the SAME analysis call when possible; no extra planning/review tool call is required. Only inspect relevant inputs. Do not repeat environment discovery or run expensive searches merely to fill evidence.
Preserve explicit user methods/parameters. Distinguish them from your own defaults: an unspecified parameter is NOT user-fixed or preregistered. Use actual data definitions for inclusion, observation units and denominators. Choose a defensible, question-appropriate selection rule BEFORE comparing candidate outcomes; do not choose based on desired significance, answer options or hidden reference answers. For material unsupported defaults, use a small bounded comparison only when scientifically meaningful and cheap; otherwise expose the default as provisional with its limitation. No universal lowest-AIC rule. Compare genuinely comparable fits; identical df labels across libraries do not establish equivalent models. Record implementation, centering, intercept and effective complexity where applicable. Major instability must be described, not hidden by selecting a convenient result.
Use this strict JSON shape (no additional keys):
{{"schema":"analysis-selection-v1","parameters":[...],"analysis":{{...}},"result":{{...}}}}
parameters: at most 24 important parameter records, each with name and scalar value, plus ONE provenance:
- source="user", quote=<exact supporting text from the frozen original request>. An exact quote establishes text provenance only, not correctness of its interpretation.
- source="model_default", reason=<why appropriate>, limitation=<what remains uncertain>. These remain provisional/unvalidated, even if the files pass.
- source="data_selected", value_column=<column in the selected candidate row>; only available with a checked data_selected analysis.
analysis: status="selected", selected_id=<unique result row ID>, implementation=<library/function/version or calculation>, centering=<actual setting or "not_applicable">, intercept=<true/false/null>, effective_complexity=<actual numeric rank/complexity or null>, plus one provenance above. For analysis source="data_selected", replace provenance quote/reason with candidates_path=<Run-relative CSV>, comparable_group={{<group column>:<string value>}}, rule={{"metric_column":<column>,"direction":"min" or "max","ties":"reject" or "id_ascending"}}. Candidate CSV must contain candidate_id, implementation, centering, intercept (true/false/not_applicable), effective_complexity (number/not_applicable), group and metric columns; retain all compared candidates, at least two in the declared group. Selected metadata/parameters must match the winning row. Do not invent a comparison or metric to satisfy this format.
If there is genuinely no primary method/model choice (e.g. a direct requested count), analysis may instead be {{"status":"not_applicable","reason":<why>}}. This does not permit data_selected parameters or omit a required factual result. Only when analysis is not_applicable and there is no answer binding (e.g. a file-only task), result may be null; otherwise use:
result: path=<Run-relative small result CSV>, id_column=<unique ID column>, row_id=<selected_id, or direct result ID>, value_column=<actual computed result column>, unit_column=<unit column>, value_type="number" or "string", source_unit=<exact CSV unit>, reported_unit=<unit>, reported_value=<number or string>, answer_path=<Run-relative final JSON>, answer_field=<property>. Numeric results also require scale, offset, decimal_places (0..12), rounding="half_even" or "half_up". Identity conversion is scale=1/offset=0; only proportion/fraction/probability to percent (100) and reverse (0.01) are additionally supported. Use the final requested unit in the result CSV for other conversions. String results must match the CSV and final JSON exactly with identical units. Do not turn an unsupported numeric result into an arbitrary answer string.
Optional result.answer_mapping for categorical answers: {{"kind":"numeric_exact" or "numeric_nearest" or "string_exact","choices":[{{"label":<final answer>,"value":<actual value>,"quote":<exact option text containing label/value>}},...],"rule_quote":<exact original instruction authorizing nearest, only for numeric_nearest>}}. Keep reported_value as the computed value after declared conversion/rounding; final JSON is the unique matching label. Numeric_exact matches that reported value. Numeric_nearest uses the converted statistic BEFORE display rounding, and is allowed only if the original request explicitly says closest/nearest; ties reject. Do not change rounding precision to force a match to an answer option. Include 2-32 uniquely labelled, distinct-valued choices. Quotes/labels/values must come from supplied options, never from benchmark answer files. If an answer is derived by a more complex scientific rule, compute and expose that categorical result and the supporting numerical quantities in the original analysis script/results; the string binding checks consistency, not the rule's scientific validity.
Use small UTF-8 CSV evidence tables with headers, globally unique IDs and explicit units (up to 1 MiB each); avoid duplicating large data. Paths are ordinary Run-relative files, never absolute/control paths. JSON must have unique keys and finite values. A rejected finish_task returns specific issues to this SAME Run; correct affected outputs without replaying completed work. A passed consistency check is NOT independent scientific validation.
"""


def _v2_context(contract, policy):
    binding = (f"Omit result.answer_path/answer_field: the server binds {contract['delivery_checks']['path']} "
               f"field {policy['answer_field']!r}. An explicit path must resolve uniquely to that frozen file; an explicit field must match exactly."
               if "answer_field" in policy else "Supply result.answer_path and answer_field when there is a result.")
    return f"""
[Analysis evidence v2; explicit current-Run policy]
Write {policy['path']} in the SAME analysis script/call as results, and include it in finish_task outputs. {binding}
No routine extra review, environment probe or sensitivity run. Preserve user-specified methods; distinguish your defaults. Before calculation, resolve material sample/observation units, inclusion, denominators and raw-vs-adjusted significance from the actual request/data definitions. Do not optimize for significance or answer options. Defaults are provisional, not user requirements. If already-computed reasonable alternatives change the answer, record the sensitivity summary below; 'standard practice' alone does not resolve the conflict. Cite a relevant requirement/data definition/reference, or preserve work and finish_task(status=blocked) with the unresolved question. Do not run an expensive search merely to fill this schema. No universal lowest-AIC rule.
Strict JSON: {{"schema":"analysis-selection-v2","parameters":[...],"analysis":{{...}},"result":{{...}}}}; optional sensitivity below. Unique keys, finite values, no extra fields.
parameters (<=24): name, scalar value, plus ONE source:
 user: source="user", quote=<exact frozen-request passage>.
 default: source="model_default", reason, limitation (still unvalidated).
 selected: source="data_selected", value_column=<selected candidate CSV column>.
analysis: status="selected", selected_id, implementation, centering (setting or "not_applicable"), intercept (bool/null), effective_complexity (number/null), plus user/default source above.
For data_selected analysis instead use source="data_selected", candidates_path, comparable_group={{column:string,...}}, rule={{"metric_column":column,"direction":"min"|"max","ties":"reject"|"id_ascending"}}. CSV needs candidate_id, implementation, centering, intercept (true/false/not_applicable), effective_complexity (number/not_applicable), group/metric columns and >=2 comparable candidates. Keep all actually compared candidates. Selected metadata/parameters must match the winning row; never fabricate comparisons.
If there is no primary model/method choice, analysis={{"status":"not_applicable","reason":...}}. This does not waive a bound answer. Only a file-only task with no bound answer and no selected analysis may use result=null.
result: path=<small actual result CSV>, id_column, row_id (=selected_id if selected), value_column, unit_column, value_type="number"|"string", source_unit, reported_unit, reported_value. For numeric results add scale, offset, rounding="half_even"|"half_up", and exactly ONE of decimal_places (0..12) or significant_figures (1..15). Use significant_figures for significant digits, not decimal_places. Identity conversion=scale1/offset0; supported extra conversions are proportion/fraction/probability <-> percent/% (100 or .01). Other conversions belong in the actual CSV. Strings must exactly match the actual CSV/answer with identical units.
Optional result.answer_mapping: kind="numeric_exact"|"numeric_nearest"|"string_exact", choices=[{{label,value,quote:<exact original option text>}},...]. Use 2..32 distinct original choices. Nearest additionally needs rule_quote from an original explicit closest/nearest instruction and uses the converted UNROUNDED statistic; ties reject. Exact uses declared display rounding. Never change rounding just to hit an option. Count/unit-incompatible options are a question conflict, not permission to map an arbitrary number. Complex categorical inference must retain supporting actual quantities/code; string consistency is not scientific validation.
Optional sensitivity (only for already-computed alternatives): path=<CSV>, id_column, value_column, unit_column, answer_column, primary_id (=selected_id). Use distinct columns, 2..16 unique rows, common source units; primary value must equal the actual bound result. answer_column is each value's final answer under the SAME conversion/rounding/option mapping, mechanically checked; never write identical labels to hide a difference. If answers differ, resolution is required: basis="user_requirement", reason, quote from the frozen request; OR basis="data_definition"|"method_reference", reason, quote, evidence_path=<small current-Run UTF-8 text reference>. No model_default resolution. Quotes must occur in the cited bytes; citation presence does not prove scientific entailment. Do not hide known sensitivity or choose based on gold/options.
CSV paths may be Run-relative or relative to this evidence file's folder: only a UNIQUE verified current-Run match is accepted; ambiguity is rejected. Do not guess absolute/parent/hidden paths. CSV<=1MiB, 10000 rows, 64 columns; JSON evidence<=32KiB, answer<=64KiB, resolution reference<=16KiB. Normalization does not rewrite your files. Repair only affected evidence after rejection in this SAME Run; do not replay completed analysis. A pass certifies declared evidence consistency, NOT independent scientific correctness.
"""


def _v3_context(contract, policy):
    binding = contract["analysis_request_binding"]
    answer = (f"The server binds result to {contract['delivery_checks']['path']} field {policy['answer_field']!r}; omit answer_path/answer_field."
              if "answer_field" in policy else "Supply result.answer_path and answer_field for an actual answer.")
    options = ("Original numeric options are already server-bound; omit answer_mapping."
               if binding["options"] else "If original options need mapping, retain their exact labels/values/quotes in answer_mapping; never invent options or cross units.")
    semantic = ""
    if policy["mode"] == "full":
        targets = binding["targets"]
        projected = [{k: item[k] for k in ("target_id", "statistic_kind", "unit") if k in item}
                     for item in targets["targets"]]
        semantic = "\n[Original quantity and known comparisons]\nOnly narrow count/p-value source syntax is automatically hard-bound; other interpretations remain unknown.\n"
        if projected:
            semantic += "Recognized source targets: " + json.dumps(projected, ensure_ascii=False) + ".\n"
            semantic += (
                'Add target_evidence=[{target_id, result_id:"primary", statistic_kind, members?:{path,id_column}}]. '
                'The primary result is the actual result CSV row, not another table chosen for validation. '
                'Counts require a separate CSV of unique actual member IDs; a zero count uses a header-only CSV. '
                'For multiple targets, bind at least one to primary and additional results with explicit result_ref '
                '{path,id_column,row_id,value_column,unit_column}. Preserve the original unit/statistic: a count is not a p-value, '
                'a proportion is not an odds ratio. Incompatible options require source clarification, not a change of question.\n')
        else:
            semantic += "No target was safely auto-bound; preserve the verbatim question. This is unknown, not permission to invent its meaning.\n"
        for hint in targets["hints"]:
            semantic += hint["message"] + "\n"
        if targets["hints"]:
            semantic += (
                'When already recorded, method_evidence=[{family:"deseq2"|"ora",dimensions:[{name,value,'
                'actual_ref:{path,id_column,row_id,value_column},source?:"model_default"|"user_quote",quote?,parameter_name?}]}] '
                'links actual implementation settings to a small existing table. Missing dimensions remain unverified warnings; '
                'do not rerun analyses just to fill them. A user_quote is text provenance only, not semantic authority.\n')
        semantic += (
            "Already submitted verified comparisons are retained in this Run and Resume history. Do not erase known alternatives "
            "by omitting sensitivity. Reuse recorded outputs; no new sensitivity analysis is routinely required. "
            "If already computed alternatives change the answer, justify the primary from the original requirement or actual data/reference, "
            "not preferred significance or options. If materially unresolved, preserve work and finish blocked.\n")
    return f"""
[Analysis evidence v3 / {policy['mode']}; explicit current Run only]
Write {policy['path']} in the SAME analysis call as the deliverables, include it in finish_task outputs. {answer} {options}
No extra environment probe, planning/reviewer turn or routine sensitivity run. Use the original request and actual data definitions for population, inclusion, denominator, statistic and units. Unsupported choices remain provisional defaults, not user requirements; never select to match desired significance/options/gold.
JSON: {{"schema":"analysis-selection-v3","parameters":[],"analysis":{{...}},"result":{{...}}}}; optional sensitivity, target_evidence, method_evidence. Unique keys/finite numbers only.
parameters (<=24): name,value plus source="user",quote=<exact original passage>; OR source="model_default",reason,limitation; OR source="data_selected",value_column from the checked winning candidate. Quotes prove text presence only.
analysis: for a direct count/calculation with no model choice use {{"status":"not_applicable","reason":...}}. Otherwise status="selected",selected_id,implementation,centering,intercept(bool/null),effective_complexity(number/null), plus user/default provenance above. For data_selected use candidates_path, comparable_group={{column:string}}, rule={{metric_column,direction:"min"|"max",ties:"reject"|"id_ascending"}}. Candidate CSV needs candidate_id,implementation,centering,intercept,effective_complexity,group/metric columns and >=2 genuinely comparable rows; keep all actually compared candidates. No fictional selection exercise.
result: path=<small actual CSV>,id_column,row_id,value_column,unit_column,value_type="number"|"string",source_unit,reported_unit. Numeric: scale,offset,rounding="half_even"|"half_up", and ONE decimal_places(0..12) or significant_figures(1..15). Identity scale1/offset0; only proportion/fraction/probability <-> percent conversions additionally supported. Omit reported_value: the server derives display rounding from actual bytes, but never changes a wrong final answer. Strings match exact table/final values and units. A result row ID need not equal the analysis ID: for data_selected add analysis_id and analysis_id_column proving their relation in the CSV. File-only tasks with no answer/method selection may use result=null.
Optional sensitivity for ALREADY computed alternatives: path,id_column,value_column,unit_column,answer_column,primary_id=<actual result.row_id>. 2..16 unique rows; primary equals actual result and every answer uses the same conversion/mapping. If answers differ, resolution={{basis:"user_requirement",reason,quote}} OR {{basis:"data_definition"|"method_reference",reason,quote,evidence_path}} (exact source text). Quote presence is not scientific entailment.
Paths resolve uniquely from this Run or manifest folder; no absolute/parent/hidden paths. CSV<=1MiB/10000 rows/64 columns; evidence JSON<=32KiB. Ambiguous paths reject; no filename guessing. Normalizations are in memory only. finish_task returns independent issues together; repair only affected evidence, never replay completed analysis merely for metadata. A pass certifies bounded consistency, not independent scientific correctness.
{semantic}"""
