"""Read-only consistency checks for explicitly opted-in source-first Runs.

Verified means the narrowly recognized quantity, units and answer agree with a
designated primary result, NOT that the analysis is scientifically correct.
No model calls, generated manifests, directory searches, repairs or script execution.
"""
from __future__ import annotations

from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import PurePosixPath
import re

from .analysis_evidence_errors import AnalysisEvidenceError
from .analysis_request_binding import frozen_options
from .analysis_source_lines import instruction_lines
from .analysis_selection import _Evidence, _decimal, _json, _path
from .analysis_target_binding import compile_target_policy, parse_target_table
from .deterministic_delivery import MAX_JSON_BYTES, _verified_bytes, validate_json_object
from .execution_profile import is_source_first_contract, validate_contract_profile
from .source_first_context import source_first_authority

SCHEMA = "source-first-verification-v1"
TABLE_LIMIT = 256 * 1024
_RESULT_NAMES = {"numeric_results.csv", "primary_result.csv", "primary_results.csv", "final_result.csv",
                 "final_results.csv", "results.csv", "result.csv", "answer.csv"}
_ENTITY = {token: plural for singular, plural, chinese in (
    ("gene", "genes", "基因"), ("pathway", "pathways", "通路"), ("cell", "cells", "细胞"),
    ("sample", "samples", "样本"), ("patient", "patients", "患者"), ("variant", "variants", "变异"),
    ("protein", "proteins", "蛋白"), ("row", "rows", "行"), ("event", "events", "事件"))
    for token in (singular, plural, chinese)}
_P = {"pvalue", "p_value", "p值", "raw_p_value", "unadjusted_p_value", "adjusted_p_value", "padj"}
_CORRECTION = {"previous": 500, "adopted": 500, "reason": 1000, "evidence_path": 2048,
               "evidence_quote": 800}
_BARE = re.compile(
    r"(?:how many (?:genes|pathways|cells|samples|patients|variants|proteins|rows|events)(?: are there)?"
    r"|(?:what is the (?:number|count) of |(?:please )?count (?:the )?)(?:genes|pathways|cells|samples|patients|variants|proteins|rows|events)"
    r"|(?:what is (?:the )?|(?:please )?(?:report|compute|calculate|give) (?:the )?)(?:(?:adjusted|unadjusted|raw) )?p[ -]?value"
    r"|(?:(?:共有|一共有|有)?多少(?:个|条|种|名)?(?:基因|通路|细胞|样本|患者|变异|蛋白|行)"
    r"|(?:请)?(?:统计|计算)(?:一下)?(?:基因|通路|细胞|样本|患者|变异|蛋白|行)的?(?:数量|个数|数目))"
    r"|(?:请)?(?:报告|计算|给出)(?:(?:调整后|校正后|原始|未校正)的?)?p\s*值|p\s*值是多少)[?!.？！。]?", re.I)


def _source_scope(source, anchor):
    """Fail closed on unparsed clauses. A target *kind* is not a proof of its population/method."""
    options = frozen_options(source)
    lines = list(instruction_lines(source))
    if any(not row["visible"] and row["text"].strip() for row in lines):
        return "uncovered"  # The user may intend quoted code/text as a binding input or constraint.
    visible = [line["text"].strip() for line in lines if line["visible"] and line["text"].strip()]
    if options:
        # Exact, single contiguous option block recognized independently. Do not
        # remove every repeated matching line: extra instructions require review.
        skip = [item["quote"] for item in options["choices"]]
        if "rule_quote" in options:
            skip.append(options["rule_quote"])
        for line in skip:
            visible.remove(line)
    if visible != [anchor]:
        return "uncovered"
    return "bare" if _BARE.fullmatch(anchor) else "qualified"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _bindings(contract, completion):
    if (completion.get("verified") is not True or not contract.get("action_id")
            or not contract.get("execution_run_id") or contract["action_id"] != completion.get("action_id")
            or contract["execution_run_id"] != completion.get("execution_run_id")):
        raise ValueError("Source verification requires a verified completion for this exact Task Run")
    root = _path(contract["output_dir"], run_root=True)
    rows = completion.get("verified_outputs")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise ValueError("Invalid current-Run verified deliverable list")
    index = {}
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("path"), str) or not r["path"].startswith(root + "/"):
            raise ValueError("Completion references a file outside the current Run")
        rel = r["path"][len(root)+1:]
        _path(rel, run_root=True)
        if (rel in index or type(r.get("bytes")) is not int or r["bytes"] <= 0
                or not isinstance(r.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", r["sha256"])):
            raise ValueError("Invalid or duplicate verified file receipt: " + rel[:160])
        index[rel] = {k: r[k] for k in ("path", "bytes", "sha256")}
    source = contract["source_request"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError("The frozen original request is missing")
    bindings = {"schema": SCHEMA, "action_id": contract["action_id"], "execution_run_id": contract["execution_run_id"],
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(), "contract_sha256": _digest(contract),
        "verified_outputs_sha256": _digest([index[key] for key in sorted(index)])}
    return root, index, bindings


def validate_source_receipt(receipt, contract, completion):
    """Validate a server-owned persisted receipt. Hashes detect drift, not authorship."""
    if not is_source_first_contract(contract):
        raise ValueError("Source receipt is not applicable to this execution profile")
    _, index, bindings = _bindings(contract, completion)
    if not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in bindings.items()):
        raise ValueError("Source receipt does not bind this Run, frozen contract and verified outputs")
    used = receipt.get("verified_files")
    by_path = {r["path"]: r for r in index.values()}
    if (not isinstance(used, list) or len(used) > 4
            or any(not isinstance(r, dict) or not isinstance(r.get("path"), str) or by_path.get(r["path"]) != r for r in used)
            or [r["path"] for r in used] != sorted({r["path"] for r in used})):
        raise ValueError("Source receipt references invalid current-Run files")
    status = receipt.get("status")
    if (status not in ("verified", "unverified", "contradiction") or receipt.get("scientific_validation") is not False
            or receipt.get("review_required") is not (status == "unverified" or
                (status == "verified" and receipt.get("correction") is not None))
            or receipt.get("receipt_sha256") != _digest({k: v for k, v in receipt.items() if k != "receipt_sha256"})):
        raise ValueError("Invalid source verification verdict or changed receipt")
    return receipt


def _token(text):
    return re.sub(r"[-\s]+", "_", text.strip().casefold())


def _typed(token):
    if token in _P:
        return "p_value", "probability"
    if token in ("count", "number", "cardinality"):
        return "count", None
    if token in {"ratio", "risk_ratio", "odds_ratio", "proportion", "percent", "percentage", "mean", "median"}:
        return token, None
    for unit in _ENTITY:
        if token in {"n_" + unit, unit + "_count", "number_of_" + unit, "count_" + unit}:
            return "count", _ENTITY[unit]
    return None, None


def _declared_units(labels, unit):
    traits = [_typed(t) for t in labels]
    kinds = {k for k, _ in traits if k}
    units = {u for _, u in traits if u}
    if unit:
        if unit in _P:
            kinds.add("p_value")
        units.add("probability" if unit in _P else _ENTITY.get(unit, unit))
    return kinds, units


def _primary(raw, *, conventional):
    """One unambiguous primary row and one explicit numeric measurement; never match by number."""
    try:
        header, rows = parse_target_table(raw)
    except ValueError:
        return None
    cols = {_token(h): h for h in header}
    if len(cols) != len(header):
        return None
    flags = [cols[k] for k in ("role", "is_primary", "primary") if k in cols]
    if flags:
        matches = [r for r in rows if all(_token(r[f]) in {"primary", "true", "1", "yes"} for f in flags)]
    else:
        matches = rows if conventional and len(rows) == 1 else []
    if len(matches) != 1:
        return None
    row = matches[0]
    measures = [k for k in cols if k in {"value", "estimate", "result"} or _typed(k)[0]]
    if len(measures) != 1:
        return None
    column = measures[0]
    try:
        number = _decimal(row[cols[column]], csv_value=True)
    except ValueError:
        return None
    labels = [column] + [_token(row[cols[k]]) for k in ("statistic_kind", "statistic", "metric", "id") if k in cols]
    kinds, units = _declared_units(labels, _token(row.get(cols.get("unit"), "")))
    flavor = {"adjusted" if t in {"padj", "adjusted_p_value"} else "raw"
              for t in labels if t in {"padj", "adjusted_p_value", "raw_p_value", "unadjusted_p_value"}}
    return number, kinds, units, flavor


def _correct(submission, evidence):
    if submission is None or submission == {}:
        return None
    from .source_input_evidence import citations
    citations(submission)
    if "correction" not in submission:
        return None
    correction = submission["correction"]
    if not isinstance(correction, dict) or set(correction) != set(_CORRECTION):
        raise ValueError("A correction needs previous, adopted, reason, evidence_path and evidence_quote")
    for k, limit in _CORRECTION.items():
        v = correction[k]
        if not isinstance(v, str) or not v.strip() or len(v) > limit or "\x00" in v:
            raise ValueError("Invalid or oversized correction." + k)
    if correction["previous"].strip() == correction["adopted"].strip():
        raise ValueError("A correction must identify what changed")
    path = _path(correction["evidence_path"])
    if PurePosixPath(path).suffix.lower() not in {".csv", ".tsv", ".md", ".txt", ".log", ".json", ".py", ".r"}:
        raise ValueError("Correction must cite a bounded current-Run text artifact")
    content = evidence.read(path, MAX_JSON_BYTES).decode("utf-8-sig")
    if correction["evidence_quote"] not in content:
        raise ValueError("Correction quote not found in verified current-Run file: " + path)
    return dict(correction)  # Presence, NOT truth: the reviewer checks the change against the request.


def _same_answer(answer, number, source):
    """None = not an exact mechanical binding (e.g. rounding/ambiguous options)."""
    if isinstance(answer, str) and re.fullmatch("[A-Z]", answer):
        options = frozen_options(source)
        if not options:
            return None
        pairs = [(c["label"], Decimal(c["quote"].split(":", 1)[1].strip())) for c in options["choices"]]
        if options["kind"] == "numeric_nearest":
            with localcontext() as ctx:
                ctx.prec = 1024
                distances = [(label, abs(value-number)) for label, value in pairs]
            best = min(v for _, v in distances)
            winners = [k for k, v in distances if v == best]
        else:
            winners = [k for k, v in pairs if v == number]
        return winners[0] == answer if len(winners) == 1 else None
    try:
        n = _decimal(answer, csv_value=isinstance(answer, str))
    except ValueError:
        return None
    if n == number:
        return True
    # A mismatch is not proof of changing the answer when formatting, units or
    # answer choices can transform it. Do not invent a scale/rounding rule.
    if re.search(r"round|decimal|significant (?:figure|digit)|percent|nearest|closest|四舍五入|小数|有效数字|百分|最接近", source, re.I) or frozen_options(source):
        return None
    return False


def verify_source_first(files, contract, completion, *, submission=None):
    """Verify current bytes once; unknown cases go to ordinary review, not a metadata repair loop."""
    if not is_source_first_contract(contract):
        return None
    validate_contract_profile(contract)
    root, index, bindings = _bindings(contract, completion)
    source = contract["source_request"]
    def read_verified(row, maximum):
        try:
            return _verified_bytes(files, row["path"], row, max_bytes=maximum)
        except (ValueError, OSError) as exc:
            raise ValueError(f"Cannot verify {row['path']}: {exc}") from exc
    evidence = _Evidence(root, list(index.values()), read_verified)
    correction = _correct(submission, evidence)
    from .source_input_evidence import citations, build_input_evidence
    requested_inputs = citations(submission)
    answer, answer_dir, parsed = None, None, {}
    checks = contract.get("delivery_checks")
    if checks:
        path = checks["path"]
        answer_dir = PurePosixPath(path).parent
        raw = evidence.read(path, MAX_JSON_BYTES)
        try:
            validate_json_object(raw, checks["json_schema"])
        except (ValueError, RecursionError) as exc:
            raise AnalysisEvidenceError([{"code": "delivery_shape", "field": path, "repair_class": "metadata_only",
                "details": f"Fix only the delivery serialization in {path}; reuse completed analysis. {exc}"}]) from exc
        # Don't turn a rounded binary float into trusted numeric evidence.
        parsed = json.loads(raw, parse_float=Decimal)
        keys = [k for k in checks["json_schema"].get("required", []) if "const" not in checks["json_schema"]["properties"][k]]
        field = "answer" if "answer" in checks["json_schema"]["properties"] else (
            keys[0] if len(keys) == 1 and (keys[0] in {"result", "value"} or _typed(_token(keys[0]))[0]) else None)
        answer = parsed.get(field)
    else:
        names = [p for p in index if PurePosixPath(p).name == "final_answer.json"]
        if len(names) == 1 and index[names[0]]["bytes"] <= MAX_JSON_BYTES:
            raw = evidence.read(names[0], MAX_JSON_BYTES)
            answer_dir = PurePosixPath(names[0]).parent
            try:
                parsed = _json(raw, MAX_JSON_BYTES)
                answer = parsed.get("answer")
            except ValueError:
                pass  # No contracted schema: not a format violation.
    target, primary = None, None
    def verdict(status, code, reason):
        receipt = {**bindings, "status": status, "review_required": status == "unverified" or (
                status == "verified" and correction is not None),
            "scientific_validation": False, "scope": "recorded_primary_quantity_unit_and_final_answer_consistency",
            "reason": reason, "issues": [] if status == "verified" else [{"code": code, "detail": reason}],
            "target": target, "primary_result": primary, "correction": correction,
            "delivery_format": "checked" if checks else "not_declared",
            "verified_files": [evidence.used[k] for k in sorted(evidence.used)]}
        if requested_inputs:
            # Optional metadata on the existing finish call, not another tool
            # round. The host, never the executor, resolves the input and quote.
            checked = build_input_evidence(files, contract, {"receipt_sha256": "finish"},
                requested=requested_inputs, explicit_only=True)
            receipt["input_citations"] = checked["verified_citations"]
        receipt["receipt_sha256"] = _digest(receipt)
        return receipt
    try:
        policy = compile_target_policy(source)
    except ValueError:
        policy = {}
    if policy.get("issues"):
        return verdict("unverified", "source_ambiguous", "The requested quantity conflicts with the supplied choices. Do not change the question.")
    if len(policy.get("targets", [])) != 1:
        return verdict("unverified", "unbound_target", "No single mechanically recognizable source quantity; review existing deliverables against the original request.")
    t = policy["targets"][0]
    target = {k: t[k] for k in ("statistic_kind", "unit", "source_anchor")}
    kind, unit = t["statistic_kind"], t["unit"]
    scope = _source_scope(source, t["source_anchor"]["text"])
    if scope == "uncovered":
        return verdict("unverified", "uncovered_source", "The request has additional instructions outside the recognized target; review the whole request without recomputing.")
    known_units = set(_ENTITY.values()) | {"probability", "percent", "percentage", "%", "proportion", "ratio"}
    declared = [k for k in ("statistic_kind", "statistic", "metric") if isinstance(parsed.get(k), str)]
    answer_kinds, answer_units = _declared_units([_token(parsed[k]) for k in declared],
        _token(parsed["unit"]) if isinstance(parsed.get("unit"), str) else None)
    if (answer_kinds - {kind}) or ((answer_units & known_units) - {unit}):
        return verdict("contradiction", "answer_target_changed", "The final answer itself declares a different primary statistic or unit.")
    if (any(not _typed(_token(parsed[k]))[0] for k in declared) or (answer_units - {unit})):
        return verdict("unverified", "unknown_answer_units", "The final answer contains an unrecognized statistic or unit.")
    try:
        numeric = _decimal(answer, csv_value=isinstance(answer, str))
    except ValueError:
        numeric = None
    def domain(n):
        return (n >= 0 and n == n.to_integral_value()) if kind == "count" else 0 <= n <= 1
    if numeric is not None and not domain(numeric) and not frozen_options(source):
        return verdict("contradiction", "source_domain", "Final answer is outside the numeric domain of the requested " + kind)
    candidates = [p for p in index if PurePosixPath(p).name.lower() in _RESULT_NAMES
                  and PurePosixPath(p).parent in {PurePosixPath("."), answer_dir}]
    conventional = bool(candidates)
    if not conventional:
        candidates = [p for p in index if p.lower().endswith(".csv")]
    if len(candidates) != 1 or index[candidates[0]]["bytes"] > TABLE_LIMIT:
        return verdict("unverified", "no_unique_table", "No unique bounded primary result table. Review existing deliverables; a new manifest is not required.")
    path = candidates[0]
    result = _primary(evidence.read(path, TABLE_LIMIT), conventional=conventional)
    if result is None:
        return verdict("unverified", "no_unique_measurement", "Cannot identify a unique primary row and value from the existing table.")
    number, kinds, units, flavor = result
    primary = {"path": path, "value": str(number), "statistic_kinds": sorted(kinds), "units": sorted(units)}
    if (kinds - {kind}) or ((units & known_units) - {unit}):
        return verdict("contradiction", "source_target_changed", "The recorded primary statistic or unit differs from the user's original target.")
    if kinds != {kind} or units != {unit}:
        return verdict("unverified", "unknown_units", "The table does not unambiguously establish both the requested statistic and its unit.")
    spec = t["source_anchor"]["text"]
    qualifiers = set()
    if re.search(r"\b(?:unadjusted|raw)\b|未校正|原始", spec, re.I):
        qualifiers.add("raw")
    if re.search(r"\badjusted\b|调整后|校正后", spec, re.I):
        qualifiers.add("adjusted")
    if kind == "p_value" and qualifiers and qualifiers != flavor:
        if len(qualifiers) == len(flavor) == 1:
            return verdict("contradiction", "p_value_adjustment", "The recorded primary p-value uses a different adjustment status from the original request.")
        return verdict("unverified", "unknown_adjustment", "The source p-value adjustment could not be verified.")
    if not domain(number):
        return verdict("contradiction", "primary_domain", "The primary result is outside the requested quantity's domain.")
    same = _same_answer(answer, number, source)
    if same is not True:
        return (verdict("contradiction", "answer_mismatch", "The final answer disagrees with the primary measurement in " + path)
                if same is False else verdict("unverified", "answer_unbound", "Cannot establish the requested answer representation from existing evidence."))
    if any(source_first_authority(contract).values()):
        return verdict("unverified", "additional_human_constraints", "The primary quantity agrees, but additional human requirements or prior quotes need review.")
    if scope != "bare":
        return verdict("unverified", "qualified_target", "Quantity and answer agree; the requested population, filters or other qualifiers still need review.")
    return verdict("verified", "", "The recognized source quantity, recorded primary measurement and final answer agree. This does not establish methodology or scientific correctness.")
