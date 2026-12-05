"""Versioned, server-derived projections of the original request for opted-in v3.

No model calls, file reads, or scientific defaults. Ambiguous option text is left
unparsed. The original request remains authoritative, not this projection.
"""
from copy import deepcopy
import hashlib
import json
import math
import re
from decimal import Decimal

from .analysis_source_lines import instruction_lines

FIELD = "analysis_request_binding"
SCHEMA = "analysis-request-binding-v3"
_CHOICE = re.compile(r"^([A-Z])\s*:\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_NEAREST = re.compile(r"^(?:please\s+)?(?:choose|select|report)\s+(?:the\s+)?(?:closest|nearest)\s+(?:numeric\s+)?(?:option|answer)[.!]?$|^请选择最接近的选项[。！]?$", re.I)


def _instruction_lines(source):
    for line in instruction_lines(source):
        yield line["text"].strip() if line["visible"] else ""


def frozen_options(source):
    """Recognize one contiguous A: number / B: number block, never invent one."""
    if not isinstance(source, str):
        raise ValueError("Original request must be text")
    blocks, current = [], []
    lines = list(_instruction_lines(source))
    for line in lines + [""]:
        match = _CHOICE.fullmatch(line.strip())
        if match:
            text = match.group(2)
            if len(text) > 128:
                return None
            try:
                number = float(text) if any(x in text.lower() for x in (".", "e")) else int(text)
                if not math.isfinite(number):
                    return None
                if number == 0 and Decimal(text) != 0:
                    return None
            except (ValueError, OverflowError):
                return None
            current.append({"label": match.group(1), "value": number, "quote": line.strip()})
        elif current:
            blocks.append(current)
            current = []
    if len(blocks) != 1 or not 2 <= len(blocks[0]) <= 26:
        return None
    choices = blocks[0]
    if ([r["label"] for r in choices] != [chr(65 + n) for n in range(len(choices))]
            or len({r["value"] for r in choices}) != len(choices)):
        return None
    nearest = [line for line in lines if _NEAREST.fullmatch(line)]
    if len(nearest) > 1:
        return None
    return {"kind": "numeric_nearest" if nearest else "numeric_exact", "choices": choices,
            **({"rule_quote": nearest[0]} if nearest else {})}


def compile_request_binding(source, *, mode):
    if (not isinstance(source, str) or not source.strip() or "\x00" in source
            or mode not in ("format", "full")):
        raise ValueError("V3 binding requires the complete original request and explicit mode")
    value = {"schema": SCHEMA, "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
             "mode": mode, "options": frozen_options(source)}
    if mode == "full":
        from .analysis_target_binding import compile_target_policy
        value["targets"] = compile_target_policy(source)
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 32768:
        raise ValueError("V3 request projection exceeds the bounded contract size")
    return value


def bind_request(snapshot, *, inherited_contract=None):
    """Called before the human preview hash, never by a model-authored Plan."""
    from .execution_profile import is_analysis_v3_contract
    if not is_analysis_v3_contract(snapshot):
        return snapshot
    expected = compile_request_binding(snapshot["source_request"], mode=snapshot["analysis_selection_policy"]["mode"])
    if inherited_contract is not None:
        inherited = inherited_contract.get(FIELD)
        if json.dumps(inherited, sort_keys=True, ensure_ascii=False, allow_nan=False) != json.dumps(
                expected, sort_keys=True, ensure_ascii=False, allow_nan=False):
            raise ValueError("Resume must inherit the exact source Run request binding")
        expected = deepcopy(inherited)
    snapshot[FIELD] = expected
    return snapshot


def validate_request_binding(contract):
    expected = compile_request_binding(contract.get("source_request"), mode=contract["analysis_selection_policy"]["mode"])
    if json.dumps(contract.get(FIELD), sort_keys=True, ensure_ascii=False, allow_nan=False) != json.dumps(
            expected, sort_keys=True, ensure_ascii=False, allow_nan=False):
        raise ValueError("V3 request binding differs from the frozen original request")
    return deepcopy(expected)
