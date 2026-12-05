"""Opt-in mechanical compatibility, with immutable current-Run byte evidence.

No files are written and no analysis or model is run here. Normalizations apply
only to an in-memory manifest. Scientific interpretation is deliberately not
certified, even when a cited source or declared selection rule is verified.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, localcontext

from . import analysis_selection as base
from .analysis_evidence_errors import AnalysisEvidenceError, IssueCollector

SCHEMA = "analysis-selection-v3"


def _normalize_paths(manifest, evidence, evidence_path, binding):
    # The v2 implementation already rejects ambiguity between both bases; it
    # never prefers an exact path over another verified relative match.
    return base._v2_paths(manifest, evidence, evidence_path, binding)


def _preflight(manifest, evidence):
    """Check every declared file's ownership, bounds and hash before semantics."""
    references = []
    analysis, result, sensitivity = (manifest.get(key) for key in ("analysis", "result", "sensitivity"))
    if isinstance(analysis, dict) and analysis.get("source") == "data_selected" and "candidates_path" in analysis:
        references.append((analysis["candidates_path"], base.MAX_CSV_BYTES, "csv"))
    if isinstance(result, dict):
        if "path" in result:
            references.append((result["path"], base.MAX_CSV_BYTES, "csv"))
        if "answer_path" in result:
            references.append((result["answer_path"], base.MAX_ANSWER_BYTES, "json"))
    if isinstance(sensitivity, dict):
        if "path" in sensitivity:
            references.append((sensitivity["path"], base.MAX_CSV_BYTES, "csv"))
        resolution = sensitivity.get("resolution")
        if isinstance(resolution, dict) and "evidence_path" in resolution:
            references.append((resolution["evidence_path"], 16384, "text"))
    for path, maximum, kind in references:
        raw = evidence.read(path, maximum)
        if kind == "csv":
            evidence.table(path)
        elif kind == "json":
            base._json(raw, maximum)
        elif kind == "text":
            try:
                text = raw.decode("utf-8")
            except UnicodeError as exc:
                raise ValueError("Reference must be bounded UTF-8 text") from exc
            if "\x00" in text:
                raise ValueError("Reference contains a NUL byte")


def _precision(result):
    fields = {"decimal_places", "significant_figures"} & set(result)
    if len(fields) != 1:
        raise ValueError("Numeric results require exactly one of decimal_places or significant_figures")
    field = next(iter(fields))
    places = result[field]
    if type(places) is not int or not (1 <= places <= 15 if field == "significant_figures" else 0 <= places <= 12):
        raise ValueError("Precision requires 1-15 significant figures or 0-12 decimal places")
    if not isinstance(result.get("rounding"), str) or result["rounding"] not in base._ROUNDING:
        raise ValueError("Rounding must be half_even or half_up")
    return field, places


def _present(source, result):
    if result["value_type"] == "string":
        if result["source_unit"] != result["reported_unit"]:
            raise ValueError("String result units must be identical")
        value = base._text(source, "table string result", limit=8192)
        return value, value
    value = base._decimal(source, "table result", csv_value=True)
    scale, offset = base._conversion(result["source_unit"], result["reported_unit"], result["scale"], result["offset"])
    field, places = _precision(result)
    with localcontext() as context:
        context.prec = 512
        converted = value * scale + offset
        exponent = ((converted.adjusted() - places + 1) if converted else 0) if field == "significant_figures" else -places
        expected = converted.quantize(Decimal(1).scaleb(exponent), rounding=base._ROUNDING[result["rounding"]])
    return converted, expected


def _mapping_key(mapping):
    if not isinstance(mapping, dict):
        raise ValueError("Answer mapping must be an object")
    value = deepcopy(mapping)
    choices = value.get("choices")
    if not isinstance(choices, list) or not all(isinstance(row, dict) and isinstance(row.get("label"), str) for row in choices):
        raise ValueError("Answer mapping requires labeled choices")
    if value.get("kind") in ("numeric_exact", "numeric_nearest"):
        for row in choices:
            row["value"] = base._decimal(row.get("value"), "numeric choice")
    value["choices"] = sorted(choices, key=lambda row: row["label"])
    return value


def _bind_options(result, frozen_options, normalizations):
    if frozen_options is None:
        return
    if "answer_mapping" in result and _mapping_key(result["answer_mapping"]) != _mapping_key(frozen_options):
        raise ValueError("Explicit answer mapping cannot override the frozen options")
    if "answer_mapping" not in result:
        result["answer_mapping"] = deepcopy(frozen_options)
        normalizations.append({"field": "result.answer_mapping", "original": None,
            "resolved": "server_frozen_options", "reason": "frozen_answer_options"})


def _result(result, *, evidence, analysis, analysis_valid, binding, source_request,
            frozen_options, normalizations, issues):
    if result is None:
        if binding is not None or (isinstance(analysis, dict) and analysis.get("status") == "selected"):
            issues.add("result_required", "result", "The actual primary result cannot be omitted")
            return None
        return {"checked": False, "mapping_kind": None, "mapping_quotes": 0}
    if not isinstance(result, dict):
        issues.add("result_shape", "result", "Result must be an object or null", repair_class="metadata_only")
        return None
    required = {"path", "id_column", "row_id", "value_column", "unit_column", "value_type",
                "source_unit", "reported_unit", "answer_path", "answer_field"}
    numeric = result.get("value_type") == "number"
    if numeric:
        required |= {"scale", "offset", "rounding"}
    optional = {"reported_value", "answer_mapping", "analysis_id", "analysis_id_column"}
    if numeric:
        optional |= {"decimal_places", "significant_figures"}
    shaped, _ = issues.check("result_shape", "result", lambda: base._fields(result, required, optional=optional, label="v3 result binding"), repair_class="metadata_only")
    if not shaped:
        return None
    if result["value_type"] not in ("number", "string"):
        issues.add("result_type", "result.value_type", "Result value_type must be number or string", repair_class="metadata_only")
        return None
    precision_ok = True
    if numeric:
        precision_ok, _ = issues.check("result_precision", "result.rounding", lambda: _precision(result), repair_class="metadata_only")
    def check_binding():
        base._name(result["answer_field"], "answer field")
        if binding is not None and (result["answer_path"] != binding["path"] or result["answer_field"] != binding["field"]):
            raise ValueError("Result must bind the frozen answer path and field")
    binding_ok, _ = issues.check("answer_binding", "result.answer_path", check_binding, repair_class="metadata_only")
    options_ok, _ = issues.check("answer_options", "result.answer_mapping", lambda: _bind_options(result, frozen_options, normalizations))

    def result_row():
        header, rows = evidence.table(result["path"])
        index = base._unique_rows(header, rows, result["id_column"])
        for key in ("row_id", "value_column", "unit_column", "source_unit", "reported_unit"):
            base._name(result[key], key)
        if result["row_id"] not in index or not {result["value_column"], result["unit_column"]}.issubset(header):
            raise ValueError("Result row/value/unit is absent from the verified CSV")
        row = index[result["row_id"]]
        if row[result["unit_column"]] != result["source_unit"]:
            raise ValueError("Result source unit differs from its actual table unit")
        return row
    row_ok, row = issues.check("result_row", "result.row_id", result_row)

    def analysis_binding():
        if not isinstance(analysis, dict) or analysis.get("status") != "selected":
            if "analysis_id" in result or "analysis_id_column" in result:
                raise ValueError("Analysis bindings require a selected analysis")
            return
        selected = base._name(analysis["selected_id"], "selected analysis ID")
        if "analysis_id" not in result:
            if analysis.get("source") == "data_selected":
                raise ValueError("Data-selected results require explicit analysis_id and analysis_id_column")
            result["analysis_id"] = selected
            normalizations.append({"field": "result.analysis_id", "original": None,
                "resolved": selected, "reason": "single_declared_analysis"})
        if base._name(result["analysis_id"], "result analysis ID") != selected:
            raise ValueError("Result analysis_id must match the selected candidate")
        if analysis.get("source") == "data_selected" and "analysis_id_column" not in result:
            raise ValueError("Data-selected results require an explicit candidate-to-result column")
        if "analysis_id_column" in result:
            column = base._name(result["analysis_id_column"], "result analysis ID column")
            if column not in row or row[column] != selected:
                raise ValueError("Actual result row does not bind the selected candidate ID")
    if row_ok and analysis_valid:
        issues.check("result_analysis_binding", "result.analysis_id", analysis_binding)
    elif row_ok and isinstance(analysis, dict) and analysis.get("status") == "selected":
        issues.add("result_analysis_blocked", "result.analysis_id", "Candidate-to-result binding awaits a valid analysis", repair_class="blocked", blocked_by=("analysis_invalid",))

    def actual_answer():
        answer = base._json(evidence.read(result["answer_path"], base.MAX_ANSWER_BYTES), base.MAX_ANSWER_BYTES)
        if result["answer_field"] not in answer:
            raise ValueError("Final answer JSON lacks the frozen field")
        return answer[result["answer_field"]]
    answer_ok, answer = issues.check("final_answer_shape", "result.answer_field", actual_answer)
    if not row_ok or not precision_ok:
        return None
    present_ok, presented = issues.check("result_conversion", "result.source_unit", lambda: _present(row[result["value_column"]], result))
    if not present_ok:
        return None
    converted, expected = presented
    def declared_value():
        if "reported_value" in result:
            declared = base._decimal(result["reported_value"], "reported result") if numeric else base._text(result["reported_value"], "reported result", limit=8192)
            if declared not in (expected, converted):
                raise ValueError("Declared reported value disagrees with the actual converted and rounded result")
            if declared == expected:
                return
            reason = "actual_unrounded_value_to_declared_precision"
            original = str(declared) if numeric else declared
        else:
            reason, original = "derived_from_verified_result_and_precision", None
        result["reported_value"] = expected
        normalizations.append({"field": "result.reported_value", "original": original,
            "resolved": str(expected) if numeric else expected, "reason": reason})
    issues.check("reported_value", "result.reported_value", declared_value, repair_class="metadata_only")
    mapping_kind, mapping_quotes, expected_answer = None, 0, expected
    mapping_ok = options_ok
    if options_ok and "answer_mapping" in result:
        mapping = result["answer_mapping"]
        mapping_value = converted if numeric and isinstance(mapping, dict) and mapping.get("kind") == "numeric_nearest" else expected
        mapping_ok, mapped = issues.check("answer_mapping", "result.answer_mapping",
            lambda: base._mapped_answer(mapping_value, mapping, source_request, numeric=numeric))
        if mapping_ok:
            expected_answer, mapping_kind, mapping_quotes = mapped
    if answer_ok and mapping_ok and binding_ok:
        def agrees():
            actual = (base._text(answer, "final answer", limit=8192) if isinstance(expected_answer, str)
                      else base._decimal(answer, "final answer"))
            if actual != expected_answer:
                raise ValueError("Actual final answer disagrees with the verified result; no file was changed")
        issues.check("final_answer_mismatch", "result.answer_field", agrees)
    return {"checked": True, "mapping_kind": mapping_kind, "mapping_quotes": mapping_quotes,
            "row": row, "converted": converted, "expected": expected}


def _sensitivity(value, *, evidence, result, source_request, observation_sink):
    if value is None:
        return {"status": "not_declared", "scientific_validation": False}
    base._fields(value, {"path", "id_column", "value_column", "unit_column", "answer_column", "primary_id"},
                 optional={"resolution"}, label="sensitivity comparison")
    if not isinstance(result, dict):
        raise ValueError("Sensitivity requires an actual bound primary result")
    primary = base._name(value["primary_id"], "sensitivity primary ID")
    if primary != result["row_id"]:
        raise ValueError("Sensitivity primary_id must match the actual result row_id")
    header, rows = evidence.table(value["path"])
    if not 2 <= len(rows) <= 16:
        raise ValueError("Sensitivity requires 2-16 already computed alternatives")
    columns = {key: base._name(value[key]) for key in ("id_column", "value_column", "unit_column", "answer_column")}
    if len(set(columns.values())) != 4 or not set(columns.values()).issubset(header):
        raise ValueError("Sensitivity requires distinct existing ID/value/unit/answer columns")
    index = base._unique_rows(header, rows, columns["id_column"])
    if primary not in index:
        raise ValueError("Sensitivity lacks its actual primary row")
    conclusions = set()
    numeric = result["value_type"] == "number"
    for row in rows:
        if row[columns["unit_column"]] != result["source_unit"]:
            raise ValueError("Sensitivity source units must match the bound result")
        converted, expected = _present(row[columns["value_column"]], result)
        if "answer_mapping" in result:
            mapping = result["answer_mapping"]
            value_to_map = converted if numeric and mapping.get("kind") == "numeric_nearest" else expected
            expected, _, _ = base._mapped_answer(value_to_map, mapping, source_request, numeric=numeric)
        declared = row[columns["answer_column"]]
        if not isinstance(expected, str):
            declared = base._decimal(declared, "sensitivity answer", csv_value=True)
        if declared != expected:
            raise ValueError("Sensitivity answer differs from its actual value and result mapping")
        conclusions.add(expected)
    source_header, source_rows = evidence.table(result["path"])
    source = base._unique_rows(source_header, source_rows, result["id_column"])[primary]
    actual, comparison = source[result["value_column"]], index[primary][columns["value_column"]]
    if numeric:
        actual, comparison = base._decimal(actual, csv_value=True), base._decimal(comparison, csv_value=True)
    if actual != comparison or source[result["unit_column"]] != result["source_unit"]:
        raise ValueError("Sensitivity primary differs from the verified actual result row")
    if observation_sink is not None:
        if not callable(observation_sink):
            raise ValueError("Observation sink must be server-owned and callable")
        observation_sink({"schema": "analysis-comparison-observation-v1",
            "scope": "verified_comparison_arithmetic_not_scientific_resolution", "scientific_validation": False,
            "comparison": {key: value[key] for key in ("path", "id_column", "value_column", "unit_column", "answer_column", "primary_id")},
            "result": {key: result[key] for key in ("path", "id_column", "row_id", "value_column", "unit_column")},
            "answer_changed": len(conclusions) > 1, "alternative_count": len(rows), "alternative_ids": sorted(index),
            "declared_resolution": deepcopy(value.get("resolution")),
            "verified_files": sorted(evidence.used.values(), key=lambda row: row["path"])})
    # The existing exact-citation validator now sees the actual result-row ID,
    # not a model-name ID. No relaxation of numerical or resolution checks.
    from .analysis_selection_conflicts import validate_analysis_conflicts
    return validate_analysis_conflicts(value, evidence=evidence, source_request=source_request,
                                      selected=primary, result=result)


def validate_analysis_selection_v3(raw, *, source_request, run_dir, verified_outputs, read_verified,
                                   answer_binding=None, evidence_path=None, frozen_options=None,
                                   semantic_context=None, observation_sink=None):
    """Validate v3 bytes, aggregating safe independent errors within one finish.

    ``semantic_context`` and target/method evidence are reserved for a separate
    server-owned semantic gate; this module does not certify those declarations.
    ``observation_sink`` receives only safely read and arithmetically bound facts.
    """
    try:
        manifest = base._fields(base._json(raw, base.MAX_MANIFEST_BYTES),
            {"schema", "parameters", "analysis", "result"},
            optional={"sensitivity", "target_evidence", "method_evidence"}, label="v3 manifest")
        if manifest["schema"] != SCHEMA:
            raise ValueError("Unsupported analysis-selection evidence schema")
        base._text(source_request, "frozen original source request", limit=1048576)
        if answer_binding is not None:
            base._fields(answer_binding, {"path", "field"}, label="frozen answer binding")
            base._path(answer_binding["path"])
            base._name(answer_binding["field"], "frozen answer field")
        if not isinstance(manifest["parameters"], list) or len(manifest["parameters"]) > base.MAX_PARAMETERS:
            raise ValueError("Parameters must be a bounded list")
        evidence = base._Evidence(run_dir, verified_outputs, read_verified)
        normalizations = _normalize_paths(manifest, evidence, evidence_path, answer_binding)
        _preflight(manifest, evidence)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        raise AnalysisEvidenceError([{"code": "evidence_security_or_shape", "field": "manifest",
            "repair_class": "verification_required", "details": str(exc), "blocked_by": []}]) from exc

    issues, defaults, names = IssueCollector(), [], set()
    analysis_ok, analysis_result = issues.check("analysis_invalid", "analysis",
        lambda: base._analysis(manifest["analysis"], evidence, source_request, defaults))
    selected, selected_row, quotes, comparable = analysis_result if analysis_ok else (None, None, 0, 0)
    for number, parameter in enumerate(manifest["parameters"]):
        field = f"parameters[{number}]"
        def validate_parameter():
            if not isinstance(parameter, dict):
                raise ValueError("Parameter must be an object")
            name = base._name(parameter.get("name"), "parameter name")
            if name in names:
                raise ValueError("Parameter names must be unique")
            names.add(name)
            if "value" not in parameter:
                raise ValueError("Parameter value is required")
            base._scalar(parameter["value"])
            if parameter.get("source") == "data_selected":
                base._fields(parameter, {"name", "value", "source", "value_column"}, label="data-selected parameter")
                column = base._name(parameter["value_column"])
                if selected_row is None or column not in selected_row:
                    raise ValueError("Parameter requires a verified selected candidate row and column")
                base._check_csv_value(parameter["value"], selected_row[column], "Parameter " + name)
                return 0
            return base._source(parameter, source_request, fields={"name", "value"}, defaults=defaults, name=name)
        if not analysis_ok and isinstance(parameter, dict) and parameter.get("source") == "data_selected":
            issues.add("parameter_blocked", field, "Data-selected parameter awaits a valid analysis", repair_class="blocked", blocked_by=("analysis_invalid",))
        else:
            valid, count = issues.check("parameter_invalid", field, validate_parameter)
            if valid:
                quotes += count
    before_result = issues.error_count
    result = _result(manifest["result"], evidence=evidence, analysis=manifest["analysis"],
        analysis_valid=analysis_ok, binding=answer_binding, source_request=source_request,
        frozen_options=frozen_options, normalizations=normalizations, issues=issues)
    result_valid = result is not None and issues.error_count == before_result
    sensitivity = {"status": "not_declared", "scientific_validation": False}
    if result_valid:
        _, sensitivity = issues.check("sensitivity_invalid", "sensitivity", lambda: _sensitivity(
            manifest.get("sensitivity"), evidence=evidence, result=manifest["result"],
            source_request=source_request, observation_sink=observation_sink))
    elif manifest.get("sensitivity") is not None:
        issues.add("sensitivity_blocked", "sensitivity", "Sensitivity awaits a verified actual primary result",
                   repair_class="blocked", blocked_by=("result_validation",))
    issues.raise_if_any()
    receipt = {
        "schema": "analysis-selection-receipt-v1", "evidence_schema": SCHEMA, "status": "passed",
        "scope": "declared_provenance_selection_and_result_consistency_only", "scientific_validation": False,
        "user_quote_validation": "exact_presence_only_not_semantic_entailment",
        "parameter_count": len(manifest["parameters"]), "user_quote_count": quotes,
        "provisional_defaults": defaults, "analysis_status": manifest["analysis"]["status"],
        "selected_id": selected, "candidate_rule_checked": selected_row is not None,
        "comparable_candidate_count": comparable, "result_checked": result["checked"],
        "answer_mapping_kind": result["mapping_kind"], "answer_mapping_quote_count": result["mapping_quotes"],
        "answer_mapping_validation": "literal_choice_and_arithmetic_consistency_only_not_semantic_entailment",
        "normalizations": normalizations, "sensitivity_check": sensitivity,
        "primary_result": ({key: manifest["result"][key] for key in (
            "path", "id_column", "row_id", "value_column", "unit_column", "value_type", "source_unit",
            "reported_unit", "answer_path", "answer_field", "analysis_id", "analysis_id_column")
            if key in manifest["result"]} if result["checked"] else None),
        "verified_files": sorted(evidence.used.values(), key=lambda row: row["path"]),
    }
    return receipt
