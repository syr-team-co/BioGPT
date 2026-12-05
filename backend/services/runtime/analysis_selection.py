"""Bounded checks of declared choices and result evidence, not scientific review.

The caller supplies current-Run receipts and a safe, bounded file reader. This
module performs no filesystem access, script execution, model call or gold
answer lookup. A user quote proves only that the quoted text occurs in the
frozen request: it does not prove that the model interpreted that text correctly.
"""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext
import hashlib
import io
import json
import re


SCHEMA = "analysis-selection-v1"
SCHEMA_V2 = "analysis-selection-v2"
MAX_MANIFEST_BYTES = 32768
MAX_CSV_BYTES = 1048576
MAX_ANSWER_BYTES = 65536
MAX_ROWS = 10000
MAX_COLUMNS = 64
MAX_REFERENCES = 8
MAX_PARAMETERS = 24
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_QUOTE_NUMBER = re.compile(r"(?<![\w.])[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?![\w.])")
_ROUNDING = {"half_even": ROUND_HALF_EVEN, "half_up": ROUND_HALF_UP}
_META_COLUMNS = ("implementation", "centering", "intercept", "effective_complexity")


def _fields(value, required, *, optional=(), label="record"):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise ValueError(f"Invalid {label} fields")
    return value


def _text(value, label, *, limit=2000, empty=False):
    if (not isinstance(value, str) or len(value) > limit or "\x00" in value
            or (not empty and not value.strip())):
        raise ValueError(f"Invalid {label}")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError(f"Invalid UTF-8 {label}") from exc
    return value


def _name(value, label="column"):
    value = _text(value, label, limit=128)
    if value != value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError(f"Invalid {label}")
    return value


def _path(value, *, run_root=False):
    value = _text(value, "Run-relative path", limit=2048)
    if (value != value.strip() or "\\" in value or ":" in value
            or any(ord(char) < 32 for char in value)
            or any(part in {"", ".", ".."} or (not run_root and part.startswith("."))
                   for part in value.split("/"))):
        raise ValueError("Evidence paths must be ordinary Run-relative paths")
    return value


def _decimal(value, label="number", *, csv_value=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} must be a finite number, not boolean/null")
    if csv_value:
        if not isinstance(value, str):
            raise ValueError(f"Invalid {label}")
        value = value.strip()
        if len(value) > 128 or not _NUMBER.fullmatch(value):
            raise ValueError(f"Invalid finite {label}")
    elif not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{label} must be a JSON number")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {label}") from exc
    if (not number.is_finite() or len(number.as_tuple().digits) > 64
            or abs(number.as_tuple().exponent) > 400 or (number and abs(number.adjusted()) > 308)):
        raise ValueError(f"{label} is non-finite or outside bounded numeric limits")
    return number


def _scalar(value):
    if value is None or type(value) is bool:
        return
    if isinstance(value, str):
        _text(value, "parameter value", limit=2000, empty=True)
        return
    _decimal(value, "parameter value")


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        _text(key, "JSON property", empty=True)
        if key in result:
            raise ValueError("Duplicate JSON property: " + key[:100])
        result[key] = value
    return result


def _bad_constant(_value):
    raise ValueError("Non-finite JSON numbers are not permitted")


def _finite_tree(value):
    if isinstance(value, dict):
        for key, item in value.items():
            _text(key, "JSON property", empty=True)
            _finite_tree(item)
    elif isinstance(value, list):
        for item in value:
            _finite_tree(item)
    elif isinstance(value, (int, Decimal)) and not isinstance(value, bool):
        _decimal(value)
    elif isinstance(value, str):
        _text(value, "JSON string", limit=MAX_MANIFEST_BYTES, empty=True)


def _json(raw, maximum):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= maximum:
        raise ValueError("JSON evidence is empty, not bytes, or exceeds its byte limit")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object_pairs,
                           parse_float=Decimal, parse_constant=_bad_constant)
        _finite_tree(value)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid bounded UTF-8 JSON evidence") from exc
    if not isinstance(value, dict):
        raise ValueError("JSON evidence must be one object")
    return value


class _Evidence:
    def __init__(self, run_dir, verified_outputs, read_verified):
        self.run_dir = _path(run_dir, run_root=True)
        if (not isinstance(verified_outputs, (list, tuple)) or len(verified_outputs) > 20000
                or not callable(read_verified)):
            raise ValueError("Current-Run receipts and a safe reader are required")
        self.receipts, self.read_verified = verified_outputs, read_verified
        self.cache, self.tables, self.used = {}, {}, {}

    def read(self, relative, maximum):
        relative = _path(relative)
        full = self.run_dir + "/" + relative
        matches = [row for row in self.receipts if isinstance(row, dict) and row.get("path") == full]
        if len(matches) != 1:
            raise ValueError("Evidence must have one verified current-Run receipt: " + relative)
        receipt = matches[0]
        size, sha = receipt.get("bytes"), receipt.get("sha256")
        if (type(size) is not int or not 0 < size <= maximum or not isinstance(sha, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", sha)):
            raise ValueError("Invalid or oversized evidence receipt: " + relative)
        if full not in self.cache:
            if len(self.cache) >= MAX_REFERENCES:
                raise ValueError("Too many referenced evidence files")
            raw = self.read_verified(receipt, maximum)
            if not isinstance(raw, bytes) or len(raw) != size or hashlib.sha256(raw).hexdigest() != sha.lower():
                raise ValueError("Evidence bytes differ from the verified receipt: " + relative)
            self.cache[full] = raw
            self.used[full] = {"path": full, "sha256": sha.lower(), "bytes": size}
        return self.cache[full]

    def table(self, relative):
        raw = self.read(relative, MAX_CSV_BYTES)
        if relative in self.tables:
            return self.tables[relative]
        try:
            rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
            header = next(rows)
            if not 1 <= len(header) <= MAX_COLUMNS:
                raise ValueError("CSV column limit exceeded")
            for column in header:
                _name(column)
            if len(set(header)) != len(header):
                raise ValueError("Duplicate CSV headers are not permitted")
            records = []
            for cells in rows:
                if len(records) >= MAX_ROWS or len(cells) != len(header):
                    raise ValueError("CSV row limit or row width is invalid")
                if any("\x00" in cell or len(cell) > 8192 for cell in cells):
                    raise ValueError("Invalid or oversized CSV cell")
                records.append(dict(zip(header, cells)))
            if not records:
                raise ValueError("CSV evidence has no data rows")
        except (UnicodeError, csv.Error, StopIteration) as exc:
            raise ValueError("Invalid UTF-8 CSV evidence") from exc
        result = (header, records)
        self.tables[relative] = result
        return result


def _unique_rows(header, rows, column):
    _name(column)
    if column not in header:
        raise ValueError("Missing ID column: " + column)
    index = {}
    for row in rows:
        identifier = _name(row[column], "row ID")
        if identifier in index:
            raise ValueError("CSV row IDs must be globally unique")
        index[identifier] = row
    return index


def _source(record, source_request, *, fields, defaults, name):
    kind = record.get("source")
    if kind == "user":
        _fields(record, {*fields, "source", "quote"}, label="user-sourced choice")
        quote = _text(record["quote"], "source quote", limit=2000)
        if not isinstance(source_request, str) or quote not in source_request:
            raise ValueError("User-sourced choices require an exact frozen-request quote")
        return 1
    if kind == "model_default":
        _fields(record, {*fields, "source", "reason", "limitation"}, label="provisional model default")
        reason = _text(record["reason"], "default reason", limit=2000)
        limitation = _text(record["limitation"], "default limitation", limit=2000)
        defaults.append({"name": name, "status": "provisional_unvalidated",
                         "reason": reason[:160], "limitation": limitation[:160]})
        return 0
    raise ValueError("Choice source must be user, model_default, or a checked data_selected rule")


def _metadata(analysis):
    _text(analysis["implementation"], "implementation", limit=500)
    _text(analysis["centering"], "centering", limit=500)
    if analysis["intercept"] is not None and type(analysis["intercept"]) is not bool:
        raise ValueError("Intercept must be boolean or null, not a rank/degree label")
    complexity = analysis["effective_complexity"]
    if complexity is not None and _decimal(complexity, "effective complexity") < 0:
        raise ValueError("Effective complexity cannot be negative")


def _csv_boolean(cell):
    # Python/pandas commonly write True/False; R writes TRUE/FALSE. Do not
    # coerce numeric, missing, padded or truthy strings to boolean values.
    if isinstance(cell, str):
        if cell.lower() == "true":
            return True
        if cell.lower() == "false":
            return False
    raise ValueError("CSV boolean must be true or false (case-insensitive)")


def _candidate_metadata(row):
    _text(row["implementation"], "candidate implementation", limit=500)
    _text(row["centering"], "candidate centering", limit=500)
    if row["intercept"] != "not_applicable":
        _csv_boolean(row["intercept"])
    if (row["effective_complexity"] != "not_applicable"
            and _decimal(row["effective_complexity"], "candidate effective complexity", csv_value=True) < 0):
        raise ValueError("Candidate effective complexity cannot be negative")


def _check_csv_value(value, cell, label):
    if type(value) is bool:
        same = _csv_boolean(cell) is value
    elif value is None:
        same = cell == "not_applicable"
    elif isinstance(value, str):
        same = value == cell
    else:
        same = _decimal(value, label) == _decimal(cell, label, csv_value=True)
    if not same:
        raise ValueError(label + " differs from the selected table row")


def _analysis(analysis, evidence, source_request, defaults):
    if not isinstance(analysis, dict):
        raise ValueError("A visible primary analysis decision is required")
    if analysis.get("status") == "not_applicable":
        _fields(analysis, {"status", "reason"}, label="not_applicable analysis")
        _text(analysis["reason"], "not_applicable reason", limit=2000)
        return None, None, 0, 0
    common = {"status", "selected_id", *_META_COLUMNS}
    if analysis.get("status") != "selected":
        raise ValueError("Unknown primary analysis status")
    for key in common:
        if key not in analysis:
            raise ValueError("Primary analysis metadata is incomplete")
    selected = _name(analysis["selected_id"], "selected ID")
    _metadata(analysis)
    if analysis.get("source") != "data_selected":
        quotes = _source(analysis, source_request, fields=common, defaults=defaults, name="primary_analysis")
        return selected, None, quotes, 0
    _fields(analysis, {*common, "source", "candidates_path", "comparable_group", "rule"}, label="data-selected analysis")
    group, rule = analysis["comparable_group"], analysis["rule"]
    if not isinstance(group, dict) or not 1 <= len(group) <= 8:
        raise ValueError("A declared comparable group of 1-8 CSV columns is required")
    for column, value in group.items():
        _name(column)
        _text(value, "comparison-group value", limit=500)
    _fields(rule, {"metric_column", "direction", "ties"}, label="selection rule")
    metric = _name(rule["metric_column"])
    if (not isinstance(rule["direction"], str) or rule["direction"] not in {"min", "max"}
            or not isinstance(rule["ties"], str) or rule["ties"] not in {"reject", "id_ascending"}):
        raise ValueError("Selection rule requires min/max and an explicit supported tie rule")
    header, rows = evidence.table(analysis["candidates_path"])
    needed = {"candidate_id", *_META_COLUMNS, metric, *group}
    if not needed.issubset(header):
        raise ValueError("Candidate table lacks declared group, metric or implementation metadata columns")
    index = _unique_rows(header, rows, "candidate_id")
    comparable = [row for row in rows if all(row[column] == value for column, value in group.items())]
    if len(comparable) < 2 or selected not in index or index[selected] not in comparable:
        raise ValueError("Data selection needs at least two comparable candidates including the selected ID")
    scored = []
    for row in comparable:
        _candidate_metadata(row)
        scored.append((_decimal(row[metric], "selection metric", csv_value=True), row["candidate_id"]))
    best = (min if rule["direction"] == "min" else max)(value for value, _ in scored)
    winners = sorted(identifier for value, identifier in scored if value == best)
    if len(winners) > 1 and rule["ties"] == "reject":
        raise ValueError("Selection metric is tied; the declared rule does not resolve it")
    if selected != winners[0]:
        raise ValueError("Selected ID does not follow the declared candidate-table rule")
    chosen = index[selected]
    for column in _META_COLUMNS:
        _check_csv_value(analysis[column], chosen[column], "Selected " + column)
    return selected, chosen, 0, len(comparable)


def _conversion(source, target, scale, offset):
    # Arbitrary claimed conversions cannot justify changing an answer. Identity
    # works for every exact unit; the only non-identity v1 conversion is the
    # unambiguous dimensionless proportion/percent scale. Other conversions need
    # a future explicit policy, not an inferred scientific reinterpretation.
    source, target = _name(source, "source unit"), _name(target, "reported unit")
    numeric_scale, numeric_offset = _decimal(scale, "conversion scale"), _decimal(offset, "conversion offset")
    aliases = {"fraction": "proportion", "probability": "proportion", "%": "percent"}
    left, right = aliases.get(source, source), aliases.get(target, target)
    expected = Decimal(1) if left == right else {
        ("proportion", "percent"): Decimal(100), ("percent", "proportion"): Decimal("0.01"),
    }.get((left, right))
    if expected is None or numeric_scale != expected or numeric_offset != 0:
        raise ValueError("Unsupported or inconsistent declared unit conversion")
    return numeric_scale, numeric_offset


def _mapped_answer(value, mapping, source_request, *, numeric):
    if not isinstance(mapping, dict):
        raise ValueError("Answer mapping must be a bounded explicit object")
    kind = mapping.get("kind")
    if not isinstance(kind, str) or kind not in {"numeric_exact", "numeric_nearest", "string_exact"}:
        raise ValueError("Unsupported answer mapping kind")
    nearest = kind == "numeric_nearest"
    _fields(mapping, {"kind", "choices"} | ({"rule_quote"} if nearest else set()), label="answer mapping")
    if numeric != (kind != "string_exact"):
        raise ValueError("Mapping kind must match the actual table result type")
    quotes = 0
    if nearest:
        quote = _text(mapping["rule_quote"], "nearest-rule quote", limit=1000)
        if (quote not in source_request
                or not re.search(r"\b(?:closest|nearest)\b|最接近|最邻近", quote, flags=re.IGNORECASE)):
            raise ValueError("Nearest-choice mapping requires an explicit closest/nearest rule in the frozen request")
        quotes += 1
    choices = mapping["choices"]
    if not isinstance(choices, list) or not 2 <= len(choices) <= 32:
        raise ValueError("Answer mapping requires 2-32 original quoted choices")
    labels, values, candidates = set(), set(), []
    for choice in choices:
        _fields(choice, {"label", "value", "quote"}, label="quoted answer choice")
        label = _text(choice["label"], "choice label", limit=1000)
        quote = _text(choice["quote"], "choice quote", limit=2000)
        if label in labels or label not in quote or quote not in source_request:
            raise ValueError("Choice labels must be unique and present in exact frozen-request quotes")
        labels.add(label)
        if numeric:
            mapped = _decimal(choice["value"], "numeric choice")
            tokens = []
            for match in _QUOTE_NUMBER.finditer(quote):
                try:
                    tokens.append(_decimal(match.group(), "quoted number", csv_value=True))
                except ValueError:
                    continue
            if mapped not in tokens:
                raise ValueError("Numeric choice value must occur literally in its frozen-request quote")
        else:
            mapped = _text(choice["value"], "string choice value", limit=1000)
            if mapped not in quote:
                raise ValueError("String choice value must occur literally in its frozen-request quote")
        if mapped in values:
            raise ValueError("Answer choice values must be unique")
        values.add(mapped)
        candidates.append((mapped, label))
        quotes += 1
    if nearest:
        with localcontext() as context:
            # A bounded value and choice can be 616 decimal orders apart.
            # Preserve their exact distance rather than manufacturing a tie.
            context.prec = 1024
            distances = [(abs(value - mapped), label) for mapped, label in candidates]
        best = min(distance for distance, _ in distances)
        winners = [label for distance, label in distances if distance == best]
    else:
        winners = [label for mapped, label in candidates if value == mapped]
    if len(winners) != 1:
        raise ValueError("The actual result must map to exactly one choice; missing matches and ties are rejected")
    return winners[0], kind, quotes


def _v2_paths(manifest, evidence, evidence_path, answer_binding):
    """Normalize only uniquely identified current-Run references in memory.

    An exact Run-relative match never wins over a second evidence-directory
    match. An explicit answer path may use the same unique resolution, but its
    resolved target must equal the server-owned frozen binding. A model cannot
    redirect the answer to a different file, even one with identical contents.
    """
    parent = _path(evidence_path).rpartition("/")[0]
    normalizations = []

    def resolve(record, field, label):
        if field not in record:
            return  # The ordinary shape validator reports missing fields.
        original = _path(record[field])
        candidates = {original}
        if parent:
            candidates.add(_path(parent + "/" + original))
        found = []
        for candidate in sorted(candidates):
            matches = [row for row in evidence.receipts if isinstance(row, dict)
                       and row.get("path") == evidence.run_dir + "/" + candidate]
            if len(matches) > 1:
                raise ValueError("Duplicate verified receipts for evidence path: " + candidate)
            if matches:
                found.append(candidate)
        if len(found) != 1:
            raise ValueError("Evidence path must resolve uniquely within this Run: " + original)
        record[field] = found[0]
        if found[0] != original:
            normalizations.append({"field": label, "original": original,
                "resolved": found[0], "reason": "unique_evidence_directory_relative_path"})

    analysis, result = manifest["analysis"], manifest["result"]
    if isinstance(analysis, dict) and analysis.get("source") == "data_selected":
        resolve(analysis, "candidates_path", "analysis.candidates_path")
    if isinstance(manifest.get("sensitivity"), dict):
        resolve(manifest["sensitivity"], "path", "sensitivity.path")
        resolution = manifest["sensitivity"].get("resolution")
        if isinstance(resolution, dict):
            resolve(resolution, "evidence_path", "sensitivity.resolution.evidence_path")
    if isinstance(result, dict):
        resolve(result, "path", "result.path")
        if answer_binding is not None:
            resolve(result, "answer_path", "result.answer_path")
            for field, frozen in (("answer_path", answer_binding["path"]),
                                  ("answer_field", answer_binding["field"])):
                if field in result:
                    if result[field] != frozen:
                        raise ValueError("Explicit result must match the frozen answer path and field exactly")
                else:
                    result[field] = frozen
                    normalizations.append({"field": "result." + field, "original": None,
                        "resolved": frozen, "reason": "frozen_answer_binding"})
        else:
            resolve(result, "answer_path", "result.answer_path")
    return normalizations


def _result(result, evidence, selected, answer_binding, source_request, *, schema=SCHEMA):
    if result is None:
        if selected is not None or answer_binding is not None:
            raise ValueError("The primary result and frozen answer binding cannot be omitted")
        return False, None, 0
    common = {"path", "id_column", "row_id", "value_column", "unit_column", "value_type",
              "source_unit", "reported_unit", "reported_value", "answer_path", "answer_field"}
    numeric = isinstance(result, dict) and result.get("value_type") == "number"
    precision_field = "decimal_places"
    if numeric and schema == SCHEMA_V2:
        precision = {"decimal_places", "significant_figures"} & set(result)
        if len(precision) != 1:
            raise ValueError("Numeric v2 results require exactly one of decimal_places or significant_figures")
        precision_field = next(iter(precision))
    _fields(result, common | ({"scale", "offset", precision_field, "rounding"} if numeric else set()),
            optional={"answer_mapping"}, label="result binding")
    if not isinstance(result["value_type"], str) or result["value_type"] not in {"number", "string"}:
        raise ValueError("Result value_type must be number or string")
    path, answer_path = _path(result["path"]), _path(result["answer_path"])
    answer_field = _name(result["answer_field"], "answer field")
    if answer_binding is not None and (answer_path != answer_binding["path"] or answer_field != answer_binding["field"]):
        raise ValueError("Result must bind the frozen answer path and field, not another JSON value")
    row_id = _name(result["row_id"], "result row ID")
    if selected is not None and row_id != selected:
        raise ValueError("Result row ID must be the declared selected analysis ID")
    header, rows = evidence.table(path)
    index = _unique_rows(header, rows, result["id_column"])
    value_column, unit_column = _name(result["value_column"]), _name(result["unit_column"])
    if row_id not in index or value_column not in header or unit_column not in header:
        raise ValueError("Result row/value/unit is absent from the verified CSV")
    source_unit, reported_unit = _name(result["source_unit"], "source unit"), _name(result["reported_unit"], "reported unit")
    row = index[row_id]
    if row[unit_column] != source_unit:
        raise ValueError("Result source unit differs from its actual table unit")
    answer = _json(evidence.read(answer_path, MAX_ANSWER_BYTES), MAX_ANSWER_BYTES)
    if answer_field not in answer:
        raise ValueError("Final answer JSON lacks the bound field")
    if numeric:
        source_value = _decimal(row[value_column], "table result", csv_value=True)
        reported = _decimal(result["reported_value"], "reported result")
        scale, offset = _conversion(source_unit, reported_unit, result["scale"], result["offset"])
        places = result[precision_field]
        significant = precision_field == "significant_figures"
        if (type(places) is not int or not (1 <= places <= 15 if significant else 0 <= places <= 12)
                or not isinstance(result["rounding"], str) or result["rounding"] not in _ROUNDING):
            raise ValueError("Result rounding must specify 1-15 significant figures and half_even/half_up"
                             if significant else
                             "Result rounding must specify 0-12 decimal places and half_even/half_up")
        with localcontext() as context:
            context.prec = 512
            converted = source_value * scale + offset
            exponent = ((converted.adjusted() - places + 1) if converted else 0) if significant else -places
            expected = converted.quantize(Decimal(1).scaleb(exponent), rounding=_ROUNDING[result["rounding"]])
        if reported != expected:
            raise ValueError("Table result, declared conversion/rounding and final answer disagree")
    else:
        reported = _text(result["reported_value"], "reported string", limit=8192)
        expected = reported
        if source_unit != reported_unit or reported != row[value_column]:
            raise ValueError("String table result, units and final answer disagree")
    mapping_kind, quote_count = None, 0
    if "answer_mapping" in result:
        mapping = result["answer_mapping"]
        # Nearest means nearest to the computed statistic in the declared
        # reporting unit, not nearest to a coarsened display representation.
        mapping_value = converted if numeric and isinstance(mapping, dict) and mapping.get("kind") == "numeric_nearest" else expected
        mapped, mapping_kind, quote_count = _mapped_answer(mapping_value, mapping, source_request, numeric=numeric)
        if _text(answer[answer_field], "mapped final answer", limit=1000) != mapped:
            raise ValueError("Final answer label disagrees with the checked result-to-choice mapping")
    else:
        actual = _decimal(answer[answer_field], "final answer") if numeric else _text(answer[answer_field], "final string answer", limit=8192)
        if actual != expected:
            raise ValueError("Table result, declared conversion/rounding and final answer disagree")
    return True, mapping_kind, quote_count


def validate_analysis_selection(raw, *, source_request, run_dir, verified_outputs, read_verified, answer_binding=None,
                                expected_schema=SCHEMA, evidence_path=None, frozen_options=None,
                                semantic_context=None, observation_sink=None):
    """Validate a small choice manifest against verified bytes from this Run.

    ``read_verified(receipt, maximum_bytes)`` must safely open the receipt's
    current-Run file, reject symlinks/hardlinks and changes, and return bytes.
    Each referenced file is read at most once, with its receipt rechecked here.
    ``answer_binding`` is server-owned ``{path, field}``, never model-selected.
    ``expected_schema`` and ``evidence_path`` come from the frozen policy. The
    default remains v1; a manifest cannot opt itself into v2 normalization.
    """
    if expected_schema == "analysis-selection-v3":
        from .analysis_selection_v3 import validate_analysis_selection_v3
        return validate_analysis_selection_v3(raw, source_request=source_request, run_dir=run_dir,
            verified_outputs=verified_outputs, read_verified=read_verified, answer_binding=answer_binding,
            evidence_path=evidence_path, frozen_options=frozen_options, semantic_context=semantic_context,
            observation_sink=observation_sink)
    manifest = _fields(_json(raw, MAX_MANIFEST_BYTES), {"schema", "parameters", "analysis", "result"},
        optional={"sensitivity"} if expected_schema == SCHEMA_V2 else (), label="analysis-selection manifest")
    if expected_schema not in (SCHEMA, SCHEMA_V2) or manifest["schema"] != expected_schema:
        raise ValueError("Unsupported analysis-selection evidence schema")
    if not isinstance(source_request, str) or not source_request.strip():
        raise ValueError("The frozen original source request is required")
    if answer_binding is not None:
        _fields(answer_binding, {"path", "field"}, label="frozen answer binding")
        _path(answer_binding["path"])
        _name(answer_binding["field"], "frozen answer field")
    parameters = manifest["parameters"]
    if not isinstance(parameters, list) or len(parameters) > MAX_PARAMETERS:
        raise ValueError("Parameters must be a bounded list")
    evidence, defaults = _Evidence(run_dir, verified_outputs, read_verified), []
    normalizations = (_v2_paths(manifest, evidence, evidence_path, answer_binding)
                      if expected_schema == SCHEMA_V2 else None)
    selected, selected_row, quotes, comparable_count = _analysis(manifest["analysis"], evidence, source_request, defaults)
    names = set()
    for parameter in parameters:
        if not isinstance(parameter, dict):
            raise ValueError("Parameter records must be objects")
        name = _name(parameter.get("name"), "parameter name")
        if name in names:
            raise ValueError("Parameter names must be unique")
        names.add(name)
        if "value" not in parameter:
            raise ValueError("Parameter value is required")
        _scalar(parameter["value"])
        if parameter.get("source") == "data_selected":
            _fields(parameter, {"name", "value", "source", "value_column"}, label="data-selected parameter")
            column = _name(parameter["value_column"])
            if selected_row is None or column not in selected_row:
                raise ValueError("Data-selected parameters require the checked primary candidate row and column")
            _check_csv_value(parameter["value"], selected_row[column], "Parameter " + name)
        else:
            quotes += _source(parameter, source_request, fields={"name", "value"}, defaults=defaults, name=name)
    checked_result, mapping_kind, mapping_quotes = _result(manifest["result"], evidence, selected, answer_binding, source_request,
                                                         schema=expected_schema)
    receipt = {
        "schema": "analysis-selection-receipt-v1", "status": "passed",
        "scope": "declared_provenance_selection_and_result_consistency_only",
        "scientific_validation": False, "user_quote_validation": "exact_presence_only_not_semantic_entailment",
        "parameter_count": len(parameters), "user_quote_count": quotes,
        "provisional_defaults": defaults, "analysis_status": manifest["analysis"]["status"],
        "selected_id": selected, "candidate_rule_checked": selected_row is not None,
        "comparable_candidate_count": comparable_count, "result_checked": checked_result,
        "answer_mapping_kind": mapping_kind, "answer_mapping_quote_count": mapping_quotes,
        "answer_mapping_validation": "literal_choice_and_arithmetic_consistency_only_not_semantic_entailment",
        "verified_files": sorted(evidence.used.values(), key=lambda row: row["path"]),
    }
    if expected_schema == SCHEMA_V2:
        from .analysis_selection_conflicts import validate_analysis_conflicts
        sensitivity = validate_analysis_conflicts(manifest.get("sensitivity"), evidence=evidence,
            source_request=source_request, selected=selected, result=manifest["result"])
        receipt.update(evidence_schema=SCHEMA_V2, normalizations=normalizations, sensitivity_check=sensitivity,
                       verified_files=sorted(evidence.used.values(), key=lambda row: row["path"]))
    return receipt
