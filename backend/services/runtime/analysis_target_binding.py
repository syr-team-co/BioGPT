"""Bounded original-request quantity binding, never a scientific truth oracle.

Only a trusted human-confirmation caller may supply ``explicit_targets``. A
model's plan/evidence is not that boundary. Automatic bindings come from a small
grammar applied independently to the frozen request; all other interpretations
remain unknown. Hashes detect drift, not user identity or scientific validity.

No filesystem, model, subprocess, gold lookup or statistical analysis occurs
here. ``read_table(path)`` MUST be supplied by the current Run's verified-output
reader/cache; it returns (header, records), with records containing CSV strings.
Counts additionally require a verified member-ID table. This proves cardinality
of those recorded IDs, NOT that the IDs meet the biological inclusion criteria.
"""
from __future__ import annotations

from copy import deepcopy
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import re

from .analysis_source_lines import instruction_lines

VERSION = "analysis-target-v1"
MAX_TARGETS = 8
MAX_SOURCE_CHARS = 100000
MAX_POLICY_BYTES = 32768
MAX_TABLE_BYTES = 1048576
MAX_ROWS = 10000
MAX_COLUMNS = 64
MAX_REFERENCES = 16

_ENTITIES = {"gene": "genes", "genes": "genes", "pathway": "pathways", "pathways": "pathways",
    "cell": "cells", "cells": "cells", "sample": "samples", "samples": "samples",
    "patient": "patients", "patients": "patients", "variant": "variants", "variants": "variants",
    "protein": "proteins", "proteins": "proteins", "row": "rows", "rows": "rows",
    "event": "events", "events": "events", "基因": "genes", "通路": "pathways", "细胞": "cells",
    "样本": "samples", "患者": "patients", "变异": "variants", "蛋白": "proteins", "行": "rows"}
_PROBABILITY = {"probability", "p", "pvalue", "p-value", "p_value", "p值", "p 值"}
_ENTITY_EN = "genes|pathways|cells|samples|patients|variants|proteins|rows|events"
_MOD = r"(?:(?:distinct|unique|significant|significantly differentially expressed|differentially expressed|enriched|selected|eligible|total)\s+)*"
_COUNT_EN = re.compile(r"(?i)^(?:how many\s+|what is the (?:number|count) of\s+|(?:please\s+)?count (?:the\s+)?)"
                       + _MOD + r"(?P<entity>" + _ENTITY_EN + r")\b")
_COUNT_ZH = re.compile(r"^(?:(?:共有|一共有|有)?多少(?:个|条|种|名)?(?P<entity>基因|通路|细胞|样本|患者|变异|蛋白|行)|"
                       r"(?:请)?(?:统计|计算)(?:一下)?(?:这些|所有|符合条件的)?(?P<entity2>基因|通路|细胞|样本|患者|变异|蛋白|行)的?(?:数量|个数|数目))")
_P_EN = re.compile(r"(?i)^(?:(?:what is (?:the\s+)?|(?:please\s+)?(?:report|compute|calculate|give) (?:the\s+)?)"
                   r"(?:(?:adjusted|unadjusted|raw)\s+)?p[ -]?value)\b")
_P_ZH = re.compile(r"^(?:(?:请)?(?:报告|计算|给出)(?:该|这个)?(?:(?:调整后|校正后|原始|未校正)的?)?[pP]\s*值|"
                   r"(?:(?:调整后|校正后|原始|未校正)的?)?[pP]\s*值是多少)")
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _text(value, label, maximum=2000, empty=False):
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value or (not empty and not value.strip()):
        raise ValueError("Invalid " + label)
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Invalid UTF-8 " + label) from exc
    return value


def _name(value, label="name"):
    value = _text(value, label, 128)
    if value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid " + label)
    return value


def _path(value):
    value = _text(value, "current-Run relative path", 2048)
    if (value != value.strip() or "\\" in value or ":" in value or any(ord(c) < 32 for c in value)
            or any(not part or part.startswith(".") for part in value.split("/"))):
        raise ValueError("Target evidence needs an ordinary current-Run relative path")
    return value


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("Policy must contain bounded finite JSON") from exc


def _hash(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _unit(value):
    value = _name(value, "unit")
    lower = value.lower()
    if lower in _PROBABILITY:
        return "probability"
    return _ENTITIES.get(lower, value)


def _issue(code, target_id, message, *, severity="error", details=None):
    return {"code": code, "target_id": target_id, "severity": severity, "message": message,
            "details": details or {}}


def critical_analysis_hints(source_request):
    """Advisory dimensions, not required values or an instruction to rerun."""
    source = _text(source_request, "source request", MAX_SOURCE_CHARS, empty=True)
    hints = []
    if re.search(r"\bDESeq2\b", source, re.I):
        hints.append({"code": "DESEQ2_SCOPE", "dimensions": ["fit_sample_set", "contrast", "lfc_estimator"],
            "binding": False, "message": "Record the actual fitted sample set and contrast. Unspecified all-sample/subset or shrinkage choices remain defaults, not user requirements. No extra fit is required."})
    if re.search(r"\b(?:ORA|KEGG|enrichr)\b|over[ -]representation|富集", source, re.I):
        hints.append({"code": "ENRICHMENT_DEFINITION", "dimensions": ["background", "direction_definition", "raw_or_adjusted_significance", "reference_version"],
            "binding": False, "message": "Record the actual background, direction and raw/adjusted significance definition. Do not freeze an unstated .05 threshold as user intent. No routine sensitivity rerun is required."})
    return hints


def _instruction_lines(source):
    """Visible instruction lines with original Unicode offsets, not examples.

    An explicitly marked example/quotation block lasts until a blank line,
    matching the request-option compiler's conservative scope. This is not a
    general document parser; unsupported prose is left unbound.
    """
    for line in instruction_lines(source):
        if line["visible"]:
            yield line["offset"], line["text"]


def _clauses(source):
    # Source offsets are Python Unicode character offsets, not byte offsets.
    for line_start, line in _instruction_lines(source):
        # Periods within numbers/acronyms are deliberately not sentence splitters.
        for clause in re.finditer(r"[^?？！!;；。]+[?？！!;；。]?", line):
            raw = clause.group()
            head = re.match(r"\s*(?:(?:[-*]|\d+[.)])\s+)?", raw).end()
            text = raw[head:].strip()
            start = line_start + clause.start() + head
            if not text or len(text) > 1500:
                continue
            # Support one common unambiguous method preface, not arbitrary text
            # before a keyword (e.g. 'What is the p-value of a gene count?').
            using = re.match(r"(?i)^using [^?;。\n]{1,180},\s*(?=how many\b)", text)
            if using:
                start += using.end()
                text = text[using.end():]
            yield start, start + len(text), text


def _automatic_targets(source):
    targets = []
    for start, end, text in _clauses(source):
        count = _COUNT_EN.match(text) or _COUNT_ZH.match(text)
        pvalue = _P_EN.match(text) or _P_ZH.match(text)
        if count:
            tail = text[count.end():]
            # Rates/averages of counts are not cardinality. A compound request
            # in one clause is deliberately unknown, not partially hard-bound.
            if (re.match(r"(?i)^\s*(?:per\b|on average\b|as (?:a )?(?:rate|percentage|proportion)\b|['’]|p[ -]?values?\b|每|平均|比例|百分比)", tail)
                    or re.match(r"(?i)^\s*(?:and\s+(?:" + _ENTITY_EN + r")\b|和(?:基因|通路|细胞|样本|患者|变异|蛋白))", tail)
                    or re.search(r"(?i)\b(?:rather than|instead of|do not|don't|and (?:report|compute|calculate|give))\b|而不是|不要|并(?:报告|计算|给出)", text)):
                continue
            kind, unit = "count", _unit(count.groupdict().get("entity") or count.groupdict()["entity2"])
        elif pvalue:
            tail = text[pvalue.end():]
            if (re.match(r"(?i)^\s*(?:ratio|threshold|cutoff|cut-off|definition|meaning|distribution|histogram|formula|plot|function)\b|^(?:的)?(?:比值|阈值|定义|含义|分布|直方图|公式)", tail)
                    or re.search(r"(?i)(?:-\s*log|log10|negative log|as (?:a )?(?:percentage|percent)|and (?:report|compute|calculate|give))\b|负对数|百分比|并(?:报告|计算|给出)", text)):
                continue
            kind, unit = "p_value", "probability"
        else:
            continue
        targets.append({"target_id": "target_" + str(len(targets) + 1), "statistic_kind": kind,
            "unit": unit, "authority": "narrow_source_syntax",
            "source_anchor": {"start": start, "end": end, "text": source[start:end]},
            "description": text})
        if len(targets) > MAX_TARGETS:
            raise ValueError("Too many independently recognized targets; use a bounded confirmed target list")
    return targets


def _explicit_targets(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_TARGETS:
        raise ValueError("Explicit targets must be 1-8 human-confirmed declarations")
    output, seen = [], set()
    for value in values:
        if not isinstance(value, dict) or set(value) - {"target_id", "statistic_kind", "unit", "description"} or not {"target_id", "statistic_kind", "unit"}.issubset(value):
            raise ValueError("Invalid explicit target fields")
        identifier = _name(value["target_id"], "target ID")
        if identifier in seen:
            raise ValueError("Duplicate target ID")
        seen.add(identifier)
        kind = value["statistic_kind"]
        if not isinstance(kind, str) or kind not in {"count", "p_value"}:
            raise ValueError("Explicit target kind is not supported by this mechanical checker")
        unit = _unit(value["unit"])
        if kind == "p_value" and unit != "probability" or kind == "count" and unit == "probability":
            raise ValueError("Explicit target kind and unit contradict each other")
        output.append({"target_id": identifier, "statistic_kind": kind, "unit": unit,
            "description": _text(value.get("description", identifier), "target description", 1500),
            "authority": "human_structured", "source_anchor": None})
    return output


def _option_conflicts(source, targets):
    # Options can flag inconsistency; never infer a replacement target/method.
    if len(targets) != 1 or targets[0]["statistic_kind"] != "count":
        return []
    options = []
    for _, line in _instruction_lines(source):
        match = re.fullmatch(r"\s*[A-Z][.:：)]\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*", line)
        if match:
            options.append(Decimal(match.group(1)))
    if len(options) >= 2 and all(0 < value < 1 and value != value.to_integral_value() for value in options):
        return [_issue("TARGET_SOURCE_OPTION_CONFLICT", targets[0]["target_id"],
            "The request asks for a count but every numeric option is a fractional value below one. Do not reinterpret the target or use cross-unit nearest matching.",
            details={"option_count": len(options), "resolution": "requires_source_clarification_not_gold"})]
    return []


def compile_target_policy(source_request, explicit_targets=None):
    """Compile only server-verifiable syntax or genuinely human-confirmed input.

    Do not forward model-generated candidate targets as ``explicit_targets``.
    Caller identity/confirmation authority is enforced by the API/contract layer.
    """
    source = _text(source_request, "source request", MAX_SOURCE_CHARS, empty=True)
    targets = _automatic_targets(source) if explicit_targets is None else _explicit_targets(explicit_targets)
    if targets:
        mode = "bound"
    elif re.fullmatch(r"(?is)\s*(?:please\s+)?(?:(?:resize|recolor|rename|move|copy|format)\b|排版|调整图片|调整图|修改配色|重命名|移动|复制).{0,2000}", source) and not re.search(r"(?i)count|p[ -]?value|多少|数量|[pP]\s*值", source):
        mode = "not_statistical"
    else:
        mode = "unknown"
    value = {"version": VERSION, "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "mode": mode, "targets": targets, "explicit_targets": deepcopy(explicit_targets),
        "hints": critical_analysis_hints(source), "issues": _option_conflicts(source, targets),
        "coverage": "human_declared_target_list" if explicit_targets is not None else "recognized_clauses_only",
        "authority_note": "human_confirmation_or_independently_recompiled_narrow_syntax_only"}
    value["policy_sha256"] = _hash(value)
    if len(_canonical(value)) > MAX_POLICY_BYTES:
        raise ValueError("Target policy exceeds bounded size")
    return value


def validate_target_policy(policy, source_request):
    """Recompile syntax/anchors/hash; this does not authenticate human identity.

    The policy must already be server-owned/frozen. In particular, the model may
    not replace its explicit_targets field and recompute an unkeyed hash.
    """
    if not isinstance(policy, dict) or len(_canonical(policy)) > MAX_POLICY_BYTES:
        raise ValueError("Invalid bounded target policy")
    expected = compile_target_policy(source_request, policy.get("explicit_targets"))
    if _canonical(policy) != _canonical(expected):
        raise ValueError("Target policy differs from independently recompiled frozen source/declarations")
    return deepcopy(expected)


def parse_target_table(raw, *, allow_empty=False):
    """Parse already verified bounded CSV bytes; zero-count witnesses may be empty."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_TABLE_BYTES:
        raise ValueError("Target table exceeds byte limit or is not verified bytes")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader)
        if not 1 <= len(header) <= MAX_COLUMNS or len(set(header)) != len(header):
            raise ValueError("Invalid target table header")
        for column in header:
            _name(column, "CSV column")
        rows = []
        for cells in reader:
            if len(rows) >= MAX_ROWS or len(cells) != len(header):
                raise ValueError("Target table exceeds row limit or has inconsistent width")
            for cell in cells:
                _text(cell, "CSV cell", 8192, empty=True)
            rows.append(dict(zip(header, cells)))
        if not rows and not allow_empty:
            raise ValueError("Target result table has no rows")
    except (UnicodeError, csv.Error, StopIteration) as exc:
        raise ValueError("Invalid UTF-8 target CSV") from exc
    return header, rows


def _number(value):
    if not isinstance(value, str) or len(value) > 128 or not _NUMBER.fullmatch(value.strip()):
        raise ValueError("Target result must be a finite numeric table cell")
    try:
        result = Decimal(value.strip())
    except InvalidOperation as exc:
        raise ValueError("Invalid target result number") from exc
    if not result.is_finite() or len(result.as_tuple().digits) > 64 or abs(result.as_tuple().exponent) > 400:
        raise ValueError("Target result outside finite numeric bounds")
    return result


def check_target_results(policy, source_request, results, *, read_table):
    """Check result refs and actual member cardinality using a trusted Run cache.

    results = [{target_id, statistic_kind, result_ref: {path, id_column, row_id,
      value_column, unit_column}, members?: {path, id_column}}]
    Model-supplied values/units are not accepted here. ``result_ref`` must be
    resolved by the caller from its verified primary/result-ID binding, not an
    unrelated output chosen to make this check pass.
    """
    frozen = validate_target_policy(policy, source_request)
    issues = deepcopy(frozen["issues"])
    checked, refs, cache = [], [], {}
    def table(relative):
        relative = _path(relative)
        if relative not in cache:
            if len(cache) >= MAX_REFERENCES:
                raise ValueError("Too many target evidence references")
            header, rows = read_table(relative)
            if (not isinstance(header, (list, tuple)) or not 1 <= len(header) <= MAX_COLUMNS
                    or len(set(header)) != len(header) or not isinstance(rows, (list, tuple)) or len(rows) > MAX_ROWS):
                raise ValueError("Trusted table has an invalid bounded shape")
            for name in header:
                _name(name, "CSV column")
            for row in rows:
                if not isinstance(row, dict) or set(row) != set(header):
                    raise ValueError("Trusted table row has inconsistent columns")
                for cell in row.values():
                    _text(cell, "CSV cell", 8192, empty=True)
            cache[relative] = (header, rows)
            refs.append(relative)
        return cache[relative]
    if (not isinstance(results, list) or len(results) > MAX_TARGETS or not callable(read_table)
            or len(_canonical(results)) > MAX_POLICY_BYTES):
        raise ValueError("Bounded target results and a trusted current-Run reader are required")
    index = {}
    for item in results:
        if not isinstance(item, dict) or set(item) - {"target_id", "statistic_kind", "result_ref", "members"} or not {"target_id", "statistic_kind", "result_ref"}.issubset(item):
            issues.append(_issue("TARGET_RESULT_SHAPE", None, "Invalid target result reference; model values/units cannot substitute for verified table cells."))
            continue
        identifier = item.get("target_id")
        if not isinstance(identifier, str) or identifier in index:
            issues.append(_issue("TARGET_RESULT_DUPLICATE", identifier if isinstance(identifier,str) else None, "Target IDs must be unique."))
            continue
        index[identifier] = item
    wanted = {target["target_id"] for target in frozen["targets"]}
    for extra in set(index) - wanted:
        issues.append(_issue("TARGET_UNCONFIRMED", extra, "A model interpretation cannot promote an unknown target to user authority."))
    for target in frozen["targets"]:
        identifier = target["target_id"]
        item = index.get(identifier)
        if item is None:
            issues.append(_issue("TARGET_RESULT_MISSING", identifier, "No verified result binding was supplied for this explicit source target."))
            continue
        if item["statistic_kind"] != target["statistic_kind"]:
            issues.append(_issue("TARGET_QUANTITY_MISMATCH", identifier, "Result quantity differs from the independently bound original target."))
            continue
        try:
            ref = item["result_ref"]
            if not isinstance(ref, dict) or set(ref) != {"path", "id_column", "row_id", "value_column", "unit_column"}:
                raise ValueError("Result ref must identify the actual verified result row and value/unit columns")
            for key in ("id_column", "row_id", "value_column", "unit_column"):
                _name(ref[key], key)
            header, rows = table(ref["path"])
            columns = [ref[k] for k in ("id_column", "value_column", "unit_column")]
            if len(set(columns)) != 3 or not set(columns).issubset(header):
                raise ValueError("Result reference requires distinct actual ID/value/unit columns")
            identifiers = [_name(row[ref["id_column"]], "result row ID") for row in rows]
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("Actual result row IDs are not unique")
            selected = [row for row in rows if row[ref["id_column"]] == ref["row_id"]]
            if len(selected) != 1:
                raise ValueError("Actual bound result row is missing or ambiguous")
            row = selected[0]
            value, unit = _number(row[ref["value_column"]]), _unit(row[ref["unit_column"]])
            if unit != target["unit"]:
                issues.append(_issue("TARGET_UNIT_MISMATCH", identifier, "Actual table unit differs from the original target.", details={"expected":target["unit"],"actual":unit}))
                continue
            result = {"target_id":identifier,"statistic_kind":target["statistic_kind"],
                      "result_ref":deepcopy(ref),"actual_value":str(value),"unit":unit}
            if target["statistic_kind"] == "count":
                members = item.get("members")
                if not isinstance(members, dict) or set(members) != {"path", "id_column"}:
                    issues.append(_issue("TARGET_COUNT_MEMBERS_REQUIRED", identifier, "A count requires verified actual member IDs; an integer/tag alone is insufficient."))
                    continue
                if _path(members["path"]) == _path(ref["path"]):
                    issues.append(_issue("TARGET_COUNT_MEMBERS_REQUIRED", identifier,
                        "The numeric summary table itself is not an independent member-ID detail table."))
                    continue
                if value < 0 or value != value.to_integral_value():
                    issues.append(_issue("TARGET_COUNT_NONINTEGER", identifier, "An actual cardinality cannot be a negative/fractional table value."))
                    continue
                member_header, member_rows = table(members["path"])
                column = _name(members["id_column"], "member ID column")
                if column not in member_header:
                    raise ValueError("Actual member ID column is missing")
                ids = [_name(row[column], "member ID") for row in member_rows]
                count = len(set(ids))
                if value != count:
                    issues.append(_issue("TARGET_COUNT_MISMATCH", identifier, "Reported count differs from actual unique member-ID cardinality.", details={"actual_unique_members":count,"actual_table_value":str(value)}))
                    continue
                result.update(members=deepcopy(members), unique_member_count=count, member_row_count=len(ids),
                              membership_semantics_verified=False)
            elif not 0 <= value <= 1:
                issues.append(_issue("TARGET_PROBABILITY_RANGE", identifier, "A p-value must lie in [0,1]."))
                continue
            checked.append(result)
        except (ValueError, KeyError, TypeError) as exc:
            issues.append(_issue("TARGET_EVIDENCE_INVALID", identifier, str(exc)))
    blocked = any(issue["severity"] == "error" for issue in issues)
    status = "blocked" if blocked else "checked" if checked else frozen["mode"]
    return {"schema":"analysis-target-receipt-v1","policy_sha256":frozen["policy_sha256"],
        "status":status,"passed":not blocked,"checked_targets":checked,"issues":issues,
        "referenced_paths":refs,"scientific_validation":False,"methodology_verified":False,
        "scope":"independent_source_quantity_and_verified_table_arithmetic_not_scientific_entailment"}
