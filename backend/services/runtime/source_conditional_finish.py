"""Opt-in execution shortcut, never a publication verdict or a second script runner."""
import json
from decimal import Decimal
from pathlib import PurePosixPath

from .source_fast_options import enabled_for


class NotAutomaticallyVerifiable(ValueError):
    """The successful script must not be replayed. Explicit finish is still available."""


def targets(contract):
    if not enabled_for(contract, "conditional_finish"):
        return None
    checks = contract.get("delivery_checks") or {}
    schema = checks.get("json_schema") or {}
    answer = checks.get("path")
    if ("answer" not in schema.get("required", []) or
            schema.get("properties", {}).get("answer", {}).get("type") not in {"integer", "number"}):
        return None
    paths = (contract.get("plan") or {}).get("expected_outputs") or []
    tables = [p for p in paths if isinstance(p, str) and p.lower().endswith(".csv")]
    # File Service still verifies ALL declared outputs, including directories.
    return (answer, tables[0], list(paths)) if answer in paths and len(tables) == 1 else None


def verified_summary(files, contract, completion):
    from .deterministic_delivery import MAX_JSON_BYTES, _verified_bytes
    from .source_first_verification import TABLE_LIMIT, _primary, _RESULT_NAMES, validate_source_receipt
    target = targets(contract)
    if not target:
        raise NotAutomaticallyVerifiable("No supported frozen numeric delivery and primary table")
    source = validate_source_receipt(completion.get("source_first_receipt"), contract, completion)
    if source["status"] not in {"verified", "unverified"} or source.get("correction"):
        raise NotAutomaticallyVerifiable("A correction or contradiction requires explicit finish_task")
    answer, table, _ = target
    root = contract["output_dir"].rstrip("/") + "/"
    by_path = {r["path"]: r for r in completion["verified_outputs"]}

    def read(rel, limit):
        row = by_path.get(root + rel)
        if not row or row["bytes"] > limit:
            raise NotAutomaticallyVerifiable("Missing or oversized frozen deliverable: " + rel)
        return _verified_bytes(files, row["path"], row, max_bytes=limit)

    result = _primary(read(table, TABLE_LIMIT), conventional=PurePosixPath(table).name.lower() in _RESULT_NAMES)
    value = json.loads(read(answer, MAX_JSON_BYTES), parse_float=Decimal)["answer"]
    if (type(value) not in (int, Decimal) or not result or result[0] != value):
        raise NotAutomaticallyVerifiable(
            "Cannot bind the numeric answer to one unambiguous primary measurement; inspect existing outputs and use finish_task")
    return str(value)
