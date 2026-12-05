"""Bounded consistency checks for *already computed* alternative analyses.

This does not run a sensitivity analysis, choose a model, inspect gold answers,
or certify the scientific meaning of a cited passage. Normal tasks need not
invent a comparison. A declared answer-changing comparison cannot silently
fall back to an unsupported default as if it had been resolved.
"""
from __future__ import annotations
from decimal import Decimal, localcontext

MAX_ALTERNATIVES = 16
MAX_RESOLUTION_BYTES = 16384


def validate_analysis_conflicts(value, *, evidence, source_request, selected, result):
    # Imported at call time: the core validator invokes this v2-only extension.
    from .analysis_selection import (
        _conversion, _decimal, _fields, _mapped_answer, _name, _path, _ROUNDING, _text, _unique_rows,
    )

    receipt = {"status": "not_declared", "scientific_validation": False}
    if value is None:
        return receipt
    _fields(value, {"path", "id_column", "value_column", "unit_column", "answer_column", "primary_id"},
            optional={"resolution"}, label="declared sensitivity comparison")
    if selected is None or not isinstance(result, dict):
        raise ValueError("A declared sensitivity comparison requires a selected primary result")
    primary = _name(value["primary_id"], "sensitivity primary ID")
    if primary != selected or result.get("row_id") != primary:
        raise ValueError("Sensitivity primary ID must match the selected actual result")
    header, rows = evidence.table(_path(value["path"]))
    if not 2 <= len(rows) <= MAX_ALTERNATIVES:
        raise ValueError("A sensitivity summary must contain 2-16 already computed alternatives")
    columns = {name: _name(value[name]) for name in ("id_column", "value_column", "unit_column", "answer_column")}
    if len(set(columns.values())) != len(columns) or not set(columns.values()).issubset(header):
        raise ValueError("Sensitivity summary requires distinct ID, value, unit and answer columns")
    index = _unique_rows(header, rows, columns["id_column"])
    if primary not in index:
        raise ValueError("Sensitivity summary lacks the selected primary row")
    numeric = result.get("value_type") == "number"
    units, conclusions = set(), set()
    for row in rows:
        _name(row[columns["id_column"]], "alternative ID")
        units.add(_name(row[columns["unit_column"]], "alternative unit"))
        declared = _text(row[columns["answer_column"]], "alternative answer", limit=1000)
        if numeric:
            actual = _decimal(row[columns["value_column"]], "alternative value", csv_value=True)
            scale, offset = _conversion(result["source_unit"], result["reported_unit"],
                                        result["scale"], result["offset"])
            with localcontext() as context:
                context.prec = 512
                converted = actual * scale + offset
                exponent = ((converted.adjusted() - result["significant_figures"] + 1) if converted else 0
                            ) if "significant_figures" in result else -result["decimal_places"]
                expected = converted.quantize(Decimal(1).scaleb(exponent), rounding=_ROUNDING[result["rounding"]])
        else:
            expected = _text(row[columns["value_column"]], "alternative value", limit=8192)
        if "answer_mapping" in result:
            mapping = result["answer_mapping"]
            mapped_value = converted if numeric and mapping.get("kind") == "numeric_nearest" else expected
            expected, _, _ = _mapped_answer(mapped_value, mapping, source_request, numeric=numeric)
        agrees = (declared == expected if isinstance(expected, str)
                  else _decimal(declared, "alternative answer", csv_value=True) == expected)
        if not agrees:
            raise ValueError("Sensitivity answer differs from its actual value and the declared result mapping")
        conclusions.add(expected)
    if units != {result.get("source_unit")}:
        raise ValueError("Compared results must use the primary result's actual source unit")
    # Bind the summary to the same verified actual numeric/string source row,
    # not just the model's reported_value or an unrelated answer-like table.
    source_header, source_rows = evidence.table(_path(result["path"]))
    source_index = _unique_rows(source_header, source_rows, result["id_column"])
    source_row = source_index.get(primary)
    if not source_row or result["value_column"] not in source_header or result["unit_column"] not in source_header:
        raise ValueError("Sensitivity primary result is absent from the actual result table")
    primary_cell = index[primary][columns["value_column"]]
    actual_cell = source_row[result["value_column"]]
    same = (_decimal(primary_cell, csv_value=True) == _decimal(actual_cell, csv_value=True)
            if numeric else primary_cell == actual_cell)
    if not same or source_row[result["unit_column"]] != result["source_unit"]:
        raise ValueError("Sensitivity primary row differs from the verified bound result")
    receipt.update(alternative_count=len(rows), primary_id=primary,
                   answer_changed=len(conclusions) > 1,
                   scope="declared_alternatives_and_citation_presence_not_scientific_entailment")
    resolution = value.get("resolution")
    if len(conclusions) == 1 and resolution is None:
        return {**receipt, "status": "stable_declared_answer"}
    if not isinstance(resolution, dict) or resolution.get("basis") not in {
            "user_requirement", "data_definition", "method_reference"}:
        raise ValueError(
            "Computed alternatives change the answer without an evidence-backed primary decision. "
            "A default reason is not a resolution. Cite the actual user requirement, data definition "
            "or method reference; if unresolved, preserve results and finish_task(status=blocked).")
    user = resolution["basis"] == "user_requirement"
    _fields(resolution, {"basis", "reason", "quote"} | (set() if user else {"evidence_path"}),
            label="primary-analysis conflict resolution")
    _text(resolution["reason"], "resolution reason", limit=2000)
    quote = _text(resolution["quote"], "resolution quote", limit=2000)
    if user:
        if quote not in source_request:
            raise ValueError("Primary decision must cite an exact frozen-request passage")
    else:
        path = _path(resolution["evidence_path"])
        raw = evidence.read(path, MAX_RESOLUTION_BYTES)
        try:
            text = raw.decode("utf-8")
        except UnicodeError as exc:
            raise ValueError("Primary decision reference must be bounded UTF-8 text") from exc
        if "\x00" in text or quote not in text:
            raise ValueError("Primary decision quote is absent from its verified current-Run reference")
    return {**receipt, "status": "resolution_cited", "basis": resolution["basis"],
            "quote_validation": "exact_presence_only_not_semantic_entailment"}
