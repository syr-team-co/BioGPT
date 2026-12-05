"""Bounded delivery-format checks, not a scientific correctness evaluator.

Only a human-confirmed lean contract may select this gate. File Service remains
the authority for the complete current-Run file set, hashes and publication.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import PurePosixPath
import stat

from backend.services.runtime.execution_profile import (
    DELIVERY_FIELD, is_lean_contract, validate_contract_profile, validate_delivery_checks,
)


MAX_JSON_BYTES = 65536
GATE_KIND = "deterministic-delivery-v1"


def _strict_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON property: " + ascii(key[:100]))
        value[key] = item
    return value


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON numbers are not allowed")


def _finite(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite JSON numbers are not allowed")
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, list):
        for item in value:
            _finite(item)


def _equal(left, right):
    # JSON booleans are not numbers, even though bool is a Python int subclass.
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    return left == right


def _matches_type(value, kind):
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    if kind in {"number", "integer"}:
        numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not numeric:
            return False
        return kind == "number" or isinstance(value, int) or value.is_integer()
    return False


def validate_json_object(raw, schema):
    """Validate the small, already-admitted schema without general schema code."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_JSON_BYTES:
        raise ValueError("Delivery JSON must contain 1-65536 bytes")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object,
                           parse_constant=_invalid_constant)
        _finite(value)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Delivery JSON must be bounded valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("Delivery JSON must be an object")
    missing = set(schema.get("required", [])) - set(value)
    if missing:
        raise ValueError("Missing required delivery properties: " + ", ".join(sorted(missing)))
    properties = schema["properties"]
    if schema.get("additionalProperties") is False and set(value) - set(properties):
        raise ValueError("Delivery JSON contains undeclared properties")
    for name, rule in properties.items():
        if name not in value:
            continue
        item = value[name]
        if not _matches_type(item, rule["type"]):
            raise ValueError("Invalid delivery property type: " + name)
        if "enum" in rule and not any(_equal(item, choice) for choice in rule["enum"]):
            raise ValueError("Delivery property is not an allowed value: " + name)
        if "const" in rule and not _equal(item, rule["const"]):
            raise ValueError("Delivery property differs from the required constant: " + name)
    return value


def _verified_bytes(files, path, receipt, *, max_bytes=MAX_JSON_BYTES):
    """Read exact verified bytes through no-follow directory/file descriptors."""
    if not isinstance(receipt.get("bytes"), int) or not 0 < receipt["bytes"] <= max_bytes:
        raise ValueError("Verified delivery JSON exceeds the 65536-byte limit or is empty"
                         if max_bytes == MAX_JSON_BYTES else
                         f"Verified delivery file exceeds the {max_bytes}-byte limit or is empty")
    fs = files._filesystem()
    fs.path(path, internal=True)  # Includes lexical and every-parent symlink checks.
    with fs.parent_fd(path) as parent:
        fd = os.open(PurePosixPath(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("Delivery JSON must be a regular file without hard links")
        raw = stream.read(max_bytes + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_ino", "st_dev", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in fields):
        raise ValueError("Delivery JSON changed during format validation")
    if len(raw) != receipt["bytes"] or hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
        raise ValueError("Delivery JSON differs from its verified current-Run receipt")
    return raw


def eligible_for_delivery(contract, *, resolutions=()):
    """Only the explicit minimal contract can omit semantic model review.

    Selecting a lean transport for an existing detailed Plan does not waive its
    requirements, assumptions or completion criteria. Wrong/missing collection
    shapes also fail closed; they must not be mistaken for empty declarations.
    """
    if not is_lean_contract(contract) or DELIVERY_FIELD not in contract or resolutions:
        return False
    try:
        validate_contract_profile(contract)
        validate_delivery_checks(contract[DELIVERY_FIELD])
    except ValueError:
        return False
    semantics = contract.get("execution_semantics")
    plan = contract.get("plan")
    if not isinstance(semantics, dict) or not isinstance(plan, dict):
        return False
    return (semantics.get("requirements") == []
            and semantics.get("assumptions") == []
            and plan.get("completion_criteria") == [])


def check_delivery(files, contract, completion, *, resolutions=()):
    """Return a format verdict or None when the existing model gate is needed.

    Assumption corrections (including inherited Resume decisions) must still be
    reviewed by the original semantic gate. Missing/unsupported check policies
    never silently authorize publication.
    """
    if not eligible_for_delivery(contract, resolutions=resolutions):
        return None
    checks = validate_delivery_checks(contract[DELIVERY_FIELD])
    result = {
        "gate_kind": GATE_KIND,
        "scope": "delivery_format_only",
        "scientific_validation": False,
    }
    try:
        if not completion.get("verified"):
            raise ValueError("A server-verified current-Run completion receipt is required")
        path = contract["output_dir"].rstrip("/") + "/" + checks["path"]
        receipts = [row for row in completion.get("verified_outputs", []) if row.get("path") == path]
        if len(receipts) != 1:
            raise ValueError("Delivery JSON is not a uniquely verified output of this Run")
        raw = _verified_bytes(files, path, receipts[0])
        validate_json_object(raw, checks["json_schema"])
    except (ValueError, OSError, KeyError) as exc:
        return {**result, "status": "failed", "detail": "Delivery format check failed: " + str(exc)[:1800]}
    return {
        **result, "status": "passed",
        "detail": "Verified current-Run deliverables and the confirmed JSON format. "
                  "This deterministic gate does not independently validate scientific correctness.",
    }
