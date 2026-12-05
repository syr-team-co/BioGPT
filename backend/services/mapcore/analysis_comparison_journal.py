"""Append-only v3 comparison facts, bound to an exact private Run claim.

This records only comparisons actually read by the bounded finish validator.
It is not a detector for hidden model experiments, or scientific adjudication.
No file reads, subprocesses or model calls are allowed in these transactions.
"""
from copy import deepcopy
import json
import re

from .events import Actor
from .store import MapCoreConflict, canonical, fingerprint, now

FIELD = "analysis_comparison_observations"
MAX_RECORDS = 32


def enabled(contract):
    policy = contract.get("analysis_selection_policy", {})
    return policy.get("version") == "analysis-selection-v3" and policy.get("mode") == "full"


def _bounded(value, maximum=16384):
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
        size = len(text.encode("utf-8"))
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ValueError("Comparison observation must be bounded finite UTF-8 JSON") from exc
    if size > maximum:
        raise ValueError("Comparison observation exceeds its safe audit budget")
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and "\x00" in item:
            raise ValueError("Comparison observation contains NUL")
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)


def validate_observation(value, completion, contract):
    _bounded(value)
    if (not isinstance(value, dict) or value.get("schema") != "analysis-comparison-observation-v1"
            or value.get("scientific_validation") is not False
            or type(value.get("answer_changed")) is not bool):
        raise ValueError("Invalid verified comparison observation")
    ids = value.get("alternative_ids")
    if (not isinstance(ids, list) or not 2 <= len(ids) <= 16
            or any(not isinstance(v, str) or not v or len(v) > 128 for v in ids)
            or len(set(ids)) != len(ids) or value.get("alternative_count") != len(ids)):
        raise ValueError("Comparison needs its verified alternative identities")
    root = contract["output_dir"].rstrip("/") + "/"
    if (completion.get("verified") is not True or completion.get("action_id") != contract["action_id"]
            or completion.get("execution_run_id") != contract["execution_run_id"]):
        raise ValueError("Comparison requires exact current-Run verified outputs")
    files = value.get("verified_files")
    if not isinstance(files, list) or not 1 <= len(files) <= 8:
        raise ValueError("Comparison lacks bounded verified file receipts")
    known = [{k: row.get(k) for k in ("path", "sha256", "bytes")} for row in completion.get("verified_outputs", [])]
    for item in files:
        if (item not in known or not str(item.get("path", "")).startswith(root)
                or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", "")))):
            raise ValueError("Comparison references a file outside current-Run verification")
    for field in ("comparison", "result"):
        item = value.get(field)
        if not isinstance(item, dict):
            raise ValueError("Comparison needs actual table references")
        path = item.get("path")
        if (not isinstance(path, str) or any(p.startswith(".") or not p for p in path.split("/"))
                or ":" in path or "\\" in path or root + path not in {f["path"] for f in files}):
            raise ValueError("Comparison table is not a verified Run-relative file")
    return deepcopy(value)


def records(commands, action_id, run_id):
    from .run_presentation import frozen_plan
    from backend.services.runtime.execution_profile import validate_contract_profile
    result, seen, binding = [], set(), None
    with commands.store.read_snapshot() as conn:
        while run_id:
            if run_id in seen or len(seen) >= 50:
                raise ValueError("Comparison Resume lineage exceeds its audit budget")
            seen.add(run_id)
            row = commands.store._entity(conn, commands.project_id, "execution_run", action_id + ":" + run_id)
            if not row or row["deleted"]:
                raise ValueError("Comparison source Run is unavailable")
            run = row["payload"]
            contract = frozen_plan(commands.store, conn, commands.project_id, run)
            if not enabled(contract):
                break
            validate_contract_profile(contract)
            current = contract["analysis_request_binding"]
            if binding is not None and current != binding:
                raise ValueError("Comparison Resume lineage changed the frozen request")
            binding = current
            result.extend(deepcopy(run.get(FIELD, [])))
            if len(result) > MAX_RECORDS:
                raise ValueError("Comparison history is full; preserve work and report a blocker")
            if contract.get("execution_intent") != "resume":
                break
            run_id = contract.get("base_execution_run_id")
    _bounded(result, 131072)
    return sorted(result, key=lambda row: row["observation_id"])


def record(commands, action_id, run_id, *, owner, token, observation, completion):
    # Called only by the server verifier. No public tool/route exposes receipts
    # or this private claim. Validate file provenance before entering SQL.
    with commands.store.read_snapshot() as conn:
        _, active, _ = commands._runtime(conn, action_id, run_id, owner, token)
        if (active["payload"]["status"] != "running" or active["payload"].get("pause_requested")
                or active["payload"].get("cancel_requested")):
            raise MapCoreConflict("Paused, cancelling or terminal Runs cannot record comparison observations")
        contract = commands._validated_contract(conn, action_id, run_id)
    if not enabled(contract):
        raise ValueError("Comparison journal is enabled only for full v3 Runs")
    clean = validate_observation(observation, completion, contract)
    oid = "cmp_" + fingerprint([action_id, run_id, clean])[:32]

    def apply(tx, operation):
        task, row, _ = commands._runtime(tx.conn, action_id, run_id, owner, token)
        run = row["payload"]
        if run["status"] != "running" or run.get("pause_requested") or run.get("cancel_requested"):
            raise MapCoreConflict("Paused, cancelling or terminal Runs cannot record comparison observations")
        prior = deepcopy(run.get(FIELD, []))
        if any(item["observation_id"] == oid for item in prior):
            return {"ok": True, "observation_id": oid, "action_id": action_id, "execution_run_id": run_id}
        if len(prior) >= MAX_RECORDS:
            raise ValueError("Comparison observation budget exhausted; no prior facts were removed")
        value = {"observation_id": oid, "action_id": action_id, "execution_run_id": run_id,
                 "contract_ref": deepcopy(run["contract_ref"]), "recorded_at": now(), "fact": clean}
        _bounded([*prior, value], 131072)
        tx.put("execution_run", row["entity_id"], {**run, FIELD: [*prior, value]},
            expected_revision=row["revision"], actor=Actor("system", owner, execution_run_id=run_id),
            event_type="execution.recorded", operation_id=operation,
            idempotency_key=operation + ":comparison", owner_id=task["owner_id"],
            intent="Observed comparison retained; no contract, scientific verdict or file grant changed",
            related_task_ids=[action_id])
        return {"ok": True, "observation_id": oid, "action_id": action_id, "execution_run_id": run_id}

    return commands._command("comparison_observed", Actor("system", owner), oid,
        {"action_id": action_id, "run_id": run_id, "claim_digest": fingerprint(token), "observation": clean}, apply)


def check_retained(history, observations):
    """Known comparisons cannot disappear by removing an optional JSON field.

    Recomputed values may change, but the original facts stay in history and
    every previously disclosed alternative must still be accounted for.
    """
    from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
    keys = ("path", "id_column", "value_column", "unit_column", "answer_column")
    def key(fact):
        return tuple(fact["comparison"][name] for name in keys)
    current = {key(item): item for item in observations}
    issues = []
    for item in history:
        fact = item["fact"]
        present = current.get(key(fact))
        if present is None or not set(fact["alternative_ids"]).issubset(present["alternative_ids"]):
            issues.append({"code": "known_comparison_omitted", "field": "sensitivity",
                "repair_class": "verification_required", "details":
                "Retain the already observed comparison and alternatives at " + fact["comparison"]["path"]
                + ". Reuse verified existing evidence; do not rerun completed analyses merely to repair metadata.",
                "blocked_by": []})
    if issues:
        raise AnalysisEvidenceError(issues)
    return {"schema": "analysis-comparison-journal-v1", "observed_records": len(history),
        "history_sha256": fingerprint(history), "scientific_validation": False,
        "scope": "previously_submitted_verified_comparisons_only_not_undisclosed_experiments"}
