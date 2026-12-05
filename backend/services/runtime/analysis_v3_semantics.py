"""Opt-in v3 source-target and recorded-method consistency, without execution.

The primary result is supplied by the already successful mechanical gate, not
chosen from a model-authored target declaration. Additional targets may cite
explicit, verified current-Run rows; they are NOT certified as additional fields
of the final answer. Member cardinality and recorded method facts are bounded
consistency checks, not proof of biological membership, executed code, or sound
statistical choices. Missing method facts remain visible unknowns, not new work.
"""
from __future__ import annotations

from copy import deepcopy

from . import analysis_selection as base
from .analysis_evidence_errors import AnalysisEvidenceError, IssueCollector
from .analysis_request_binding import validate_request_binding
from .analysis_target_binding import MAX_TABLE_BYTES, check_target_results, parse_target_table

SCHEMA = "analysis-v3-semantics-receipt-v1"
SCOPE = "source_quantity_and_recorded_method_consistency_only"
REF_FIELDS = {"path", "id_column", "row_id", "value_column", "unit_column"}
ACTUAL_FIELDS = {"path", "id_column", "row_id", "value_column"}
FAMILIES = {
    "deseq2": {"hint": "DESEQ2_SCOPE", "dimensions": {
        "fit_sample_set", "contrast", "lfc_estimator", "design_formula", "test_method", "significance_threshold"}},
    "ora": {"hint": "ENRICHMENT_DEFINITION", "dimensions": {
        "background", "direction_definition", "raw_or_adjusted_significance", "reference_version",
        "significance_threshold", "identifier_mapping"}},
}


def _warn(code, field, details):
    return {"code": code, "field": field, "details": details, "scientific_validation": False}


def _ref(value, fields, label):
    base._fields(value, fields, label=label)
    base._path(value["path"])
    for key in fields - {"path"}:
        base._name(value[key], label + " " + key)
    if len({value[k] for k in fields & {"id_column", "value_column", "unit_column"}}) != len(
            fields & {"id_column", "value_column", "unit_column"}):
        raise ValueError(label + " requires distinct ID/value/unit columns")
    return deepcopy(value)


def _target_inputs(manifest, policy, primary, issues, resolve_ref):
    declared = manifest.get("target_evidence", [])
    if not isinstance(declared, list) or len(declared) > 8:
        issues.add("target_evidence_shape", "target_evidence", "Targets must be a bounded list")
        return []
    values, primary_used = [], False
    for index, item in enumerate(declared):
        field = f"target_evidence[{index}]"
        def resolve():
            base._fields(item, {"target_id", "statistic_kind"},
                optional={"result_id", "result_ref", "members"}, label="target evidence")
            base._name(item["target_id"], "target ID")
            if item["statistic_kind"] not in ("count", "p_value"):
                raise ValueError("A target requires its explicitly bound statistic kind")
            if ("result_id" in item) == ("result_ref" in item):
                raise ValueError("Use exactly one primary result ID or explicit additional result reference")
            is_primary = "result_id" in item
            if is_primary:
                if item["result_id"] != "primary" or not isinstance(primary, dict):
                    raise ValueError("A primary target needs the mechanically verified primary result")
                ref = _ref({key: primary[key] for key in REF_FIELDS}, REF_FIELDS, "primary result")
            else:
                if len(policy["targets"]) <= 1:
                    raise ValueError("A single source target cannot replace the verified primary with another table")
                ref = resolve_ref(item["result_ref"], REF_FIELDS, field + ".result_ref")
            result = {"target_id": item["target_id"], "statistic_kind": item["statistic_kind"], "result_ref": ref}
            if "members" in item:
                result["members"] = resolve_ref(item["members"], {"path", "id_column"}, field + ".members")
            return result, is_primary
        valid, resolved = issues.check("target_reference_invalid", field, resolve)
        if valid:
            value, is_primary = resolved
            values.append(value)
            primary_used = primary_used or is_primary
    if policy["targets"] and not primary_used:
        issues.add("target_primary_unbound", "target_evidence", "At least one frozen source target must bind the actual primary result")
    return values


def _actual_cell(ref, table):
    ref = _ref(ref, ACTUAL_FIELDS, "actual method record")
    header, rows = table(ref["path"])
    if not {ref["id_column"], ref["value_column"]}.issubset(header):
        raise ValueError("The recorded method table lacks its actual ID/value columns")
    index = base._unique_rows(header, rows, ref["id_column"])
    if ref["row_id"] not in index:
        raise ValueError("The recorded method row does not exist")
    return index[ref["row_id"]][ref["value_column"]]


def _methods(manifest, policy, source, table, issues, resolve_ref):
    hints = {row["code"]: row for row in policy["hints"]}
    relevant = {family for family, spec in FAMILIES.items() if spec["hint"] in hints}
    declared = manifest.get("method_evidence", [])
    checked, warnings, seen, dimensions_seen = [], [], set(), {}
    if not isinstance(declared, list) or len(declared) > 4:
        issues.add("method_evidence_shape", "method_evidence", "Method evidence must be a bounded list")
        declared = []
    parameters = {item["name"]: item for item in manifest["parameters"]}
    for number, item in enumerate(declared):
        field = f"method_evidence[{number}]"
        if not isinstance(item, dict) or not isinstance(item.get("family"), str):
            issues.add("method_evidence_shape", field, "A method record needs an explicit family")
            continue
        family = item["family"]
        if family not in relevant:
            warnings.append(_warn("method_family_unverified", field,
                "This family is not a relevant source hint; no scientific inference or extra analysis is required."))
            continue
        if family in seen:
            issues.add("method_family_duplicate", field, "A relevant method family may be declared once")
            continue
        seen.add(family)
        valid, _ = issues.check("method_evidence_shape", field,
            lambda: base._fields(item, {"family", "dimensions"}, label="method evidence"))
        if not valid:
            continue
        dimensions = item["dimensions"]
        if not isinstance(dimensions, list) or len(dimensions) > 8:
            issues.add("method_evidence_shape", field, "Recorded method dimensions must be a bounded list")
            continue
        dimensions_seen[family] = set()
        for position, dimension in enumerate(dimensions):
            dimension_field = field + f".dimensions[{position}]"
            def verify_dimension():
                base._fields(dimension, {"name", "value", "actual_ref"},
                    optional={"source", "quote", "parameter_name"}, label="recorded method dimension")
                name = base._name(dimension["name"], "method dimension")
                if name not in FAMILIES[family]["dimensions"] or name in dimensions_seen[family]:
                    raise ValueError("Relevant method dimensions must be supported and unique")
                dimensions_seen[family].add(name)
                base._scalar(dimension["value"])
                provenance = dimension.get("source", "model_default")
                if provenance not in ("model_default", "user_quote"):
                    raise ValueError("Method source must remain model_default or literal user_quote, not claimed authority")
                if provenance == "user_quote":
                    quote = base._text(dimension.get("quote"), "method source quote", limit=2000)
                    if quote not in source:
                        raise ValueError("Recorded method quote is not in the frozen original request")
                elif "quote" in dimension:
                    raise ValueError("A model default cannot declare a user-source quote")
                actual_ref = resolve_ref(dimension["actual_ref"], ACTUAL_FIELDS, dimension_field + ".actual_ref")
                cell = _actual_cell(actual_ref, table)
                base._check_csv_value(dimension["value"], cell, "Recorded method value")
                parameter = dimension.get("parameter_name")
                if parameter is not None:
                    base._name(parameter, "existing parameter name")
                    if parameter not in parameters:
                        raise ValueError("The referenced already-checked parameter is absent")
                    base._check_csv_value(parameters[parameter]["value"], cell, "Existing parameter value")
                return {"family": family, "name": name, "actual_ref": actual_ref,
                    "recorded_value": cell, "source": provenance,
                    "parameter_name": parameter, "source_validation": "exact_quote_presence_only" if provenance == "user_quote" else "provisional_model_default",
                    "executed_method_verified": False, "scientific_validation": False}
            valid, result = issues.check("method_record_mismatch", dimension_field, verify_dimension)
            if valid:
                checked.append(result)
    for family in sorted(relevant):
        expected = hints[FAMILIES[family]["hint"]]["dimensions"]
        for missing in sorted(set(expected) - dimensions_seen.get(family, set())):
            warnings.append(_warn("method_dimension_unrecorded", "method_evidence." + family + "." + missing,
                "No checked actual record was supplied; this remains unverified, without choosing a default or requiring a new analysis."))
    return {"status": "checked_with_unverified_dimensions" if checked and warnings else "checked" if checked else "unverified" if relevant else "not_applicable",
        "checked_dimensions": checked, "warnings": warnings, "relevant_families": sorted(relevant),
        "scientific_validation": False, "executed_method_verified": False,
        "source_validation": "quoted_presence_is_not_user_intent_entailment", "defaults_frozen": False}


def verify_semantics(raw, *, contract, completion, receipt, read_verified):
    """Full-mode adapter, exclusively using frozen authority and safe Run bytes.

    ``read_verified(receipt, max_bytes)`` must be the same cached, current-Run
    reader used by the mechanical gate. No filesystem path is opened here.
    Failures aggregate bounded structured issues and never write/change results.
    """
    issues = IssueCollector()
    try:
        if (contract.get("analysis_selection_policy", {}).get("version") != "analysis-selection-v3"
                or contract["analysis_selection_policy"].get("mode") != "full"):
            raise ValueError("Source semantics require an explicitly frozen v3 full policy")
        binding = validate_request_binding(contract)
        if (completion.get("verified") is not True or receipt.get("status") != "passed"
                or receipt.get("evidence_schema") != "analysis-selection-v3"
                or receipt.get("scientific_validation") is not False):
            raise ValueError("A successful, non-scientific mechanical receipt is required")
        for key in ("action_id", "execution_run_id"):
            if not contract.get(key) or completion.get(key) != contract[key] or receipt.get(key) != contract[key]:
                raise ValueError("Semantic evidence must belong to the same frozen Task Run")
        manifest = base._fields(base._json(raw, base.MAX_MANIFEST_BYTES),
            {"schema", "parameters", "analysis", "result"},
            optional={"sensitivity", "target_evidence", "method_evidence"}, label="v3 manifest")
        if manifest["schema"] != "analysis-selection-v3" or not isinstance(manifest["parameters"], list):
            raise ValueError("Semantics require the already-checked v3 evidence document")
        evidence = base._Evidence(contract["output_dir"].rstrip("/"), completion.get("verified_outputs"), read_verified)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        raise AnalysisEvidenceError([{"code": "semantic_binding_invalid", "field": "analysis_request_binding",
            "details": str(exc), "repair_class": "verification_required"}]) from exc
    tables, normalizations = {}, []
    def resolve_ref(value, fields, label):
        ref = _ref(value, fields, label)
        # Reuse the exact existing unique root/manifest-directory resolver.
        # Never run this on core.primary_result, which is already canonical:
        # re-expanding that trusted path could introduce a spurious ambiguity.
        holder = {"analysis": None, "result": {"path": ref["path"]}}
        changes = base._v2_paths(holder, evidence, contract["analysis_selection_policy"]["path"], None)
        ref["path"] = holder["result"]["path"]
        normalizations.extend({**change, "field": label + ".path"} for change in changes)
        return ref
    def read_table(path):
        if path not in tables:
            tables[path] = parse_target_table(evidence.read(path, MAX_TABLE_BYTES), allow_empty=True)
        return tables[path]
    targets = _target_inputs(manifest, binding["targets"], receipt.get("primary_result"), issues, resolve_ref)
    valid, target_check = issues.check("target_policy_invalid", "target_evidence", lambda: check_target_results(
        binding["targets"], contract["source_request"], targets, read_table=read_table))
    if valid:
        for error in target_check["issues"]:
            if error["severity"] == "error":
                issues.add(error["code"], "target_evidence" + ("." + error["target_id"] if error["target_id"] else ""),
                    error["message"] + (" " + str(error["details"]) if error["details"] else ""),
                    repair_class="source_conflict_requires_clarification" if error["code"] == "TARGET_SOURCE_OPTION_CONFLICT" else "verification_required")
    method_check = _methods(manifest, binding["targets"], contract["source_request"], read_table, issues, resolve_ref)
    issues.raise_if_any()
    return {"schema": SCHEMA, "status": "passed", "scope": SCOPE,
        "scientific_validation": False, "target_check": target_check, "method_check": method_check,
        "primary_final_answer_bound": receipt.get("primary_result") is not None,
        "additional_final_answer_mapping_verified": False,
        "normalizations": normalizations,
        "verified_files": sorted(evidence.used.values(), key=lambda item: item["path"])}
