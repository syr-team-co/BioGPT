"""Bind bounded analysis evidence to real, unchanged files from the active Run.

This is a consistency gate, not a scientific reviewer or script executor.
Historical contracts have no policy and do not enter the new validation path.
"""
from copy import deepcopy

from .execution_profile import ANALYSIS_FIELD, validate_analysis_policy, validate_contract_profile
from .deterministic_delivery import MAX_JSON_BYTES, _verified_bytes, validate_json_object


def verify_analysis_selection(files, contract, completion, *, semantic_check=None, observation_sink=None):
    """Return a server-bound evidence receipt, or None for historical policies."""
    if ANALYSIS_FIELD not in contract:
        return None
    from .analysis_selection import validate_analysis_selection

    validate_contract_profile(contract)
    policy = validate_analysis_policy(contract[ANALYSIS_FIELD])
    v3 = policy["version"] == "analysis-selection-v3"
    if (completion.get("verified") is not True
            or not contract.get("action_id") or not contract.get("execution_run_id")
            or completion.get("action_id") != contract["action_id"]
            or completion.get("execution_run_id") != contract["execution_run_id"]):
        raise ValueError("Analysis selection requires verified files from this exact Task Run")
    root = contract["output_dir"].rstrip("/")
    path = root + "/" + policy["path"]
    outputs = completion.get("verified_outputs", [])
    matches = [row for row in outputs if row.get("path") == path]
    if len(matches) != 1:
        raise ValueError("Analysis selection evidence is not a uniquely verified output of this Run")
    evidence = matches[0]
    cache = {}

    def read_verified(receipt, max_bytes):
        # The pure validator selects receipts from the verified current-Run
        # manifest. Keep this second boundary explicit as defense in depth.
        if (not isinstance(receipt, dict) or receipt not in outputs
                or not str(receipt.get("path", "")).startswith(root + "/")
                or not isinstance(max_bytes, int) or not 0 < max_bytes <= 1048576):
            raise ValueError("Analysis selection references invalid current-Run evidence")
        if type(receipt.get("bytes")) is not int or not 0 < receipt["bytes"] <= max_bytes:
            raise ValueError("Analysis selection evidence exceeds its permitted size")
        key = (receipt["path"], receipt["sha256"], receipt["bytes"])
        if key not in cache:
            cache[key] = _verified_bytes(files, receipt["path"], receipt, max_bytes=max_bytes)
        return cache[key]

    raw = read_verified(evidence, 32768)
    delivery_issues = []
    checks = contract.get("delivery_checks")
    if checks is not None:
        # New-policy Runs get format feedback while the execution loop is
        # still alive, rather than discovering a wrong ID/enum at publication.
        # The same safe read is reused by the numeric/result consistency check.
        delivery_path = root + "/" + checks["path"]
        delivery_rows = [row for row in outputs if row.get("path") == delivery_path]
        if len(delivery_rows) != 1:
            raise ValueError("Frozen delivery JSON is not a uniquely verified output of this Run")
        delivery_raw = read_verified(delivery_rows[0], MAX_JSON_BYTES)
        if v3:
            # Parse unsafe JSON fail-closed before collecting independent shape
            # issues; shape failures need not hide an independent result error.
            from .analysis_selection import _json
            from .analysis_evidence_errors import AnalysisEvidenceError
            _json(delivery_raw, MAX_JSON_BYTES)
            try:
                validate_json_object(delivery_raw, checks["json_schema"])
            except ValueError as exc:
                delivery_issues.append({"code": "delivery_shape", "field": "delivery_checks",
                    "repair_class": "verification_required", "details": str(exc), "blocked_by": []})
        else:
            validate_json_object(delivery_raw, checks["json_schema"])
    binding = ({"path": contract["delivery_checks"]["path"], "field": policy["answer_field"]}
               if "answer_field" in policy else None)
    kwargs = ({"frozen_options": contract["analysis_request_binding"]["options"],
               "observation_sink": observation_sink} if v3 else {})
    try:
        result = validate_analysis_selection(raw, source_request=contract["source_request"],
            run_dir=root, verified_outputs=outputs, read_verified=read_verified,
            answer_binding=binding, expected_schema=policy["version"], evidence_path=policy["path"], **kwargs)
    except ValueError as exc:
        if v3 and delivery_issues and isinstance(exc, AnalysisEvidenceError):
            raise AnalysisEvidenceError(delivery_issues + exc.issues) from exc
        raise
    if delivery_issues:
        raise AnalysisEvidenceError(delivery_issues)
    receipt = {
        **result,
        "policy": deepcopy(policy),
        "evidence": deepcopy(evidence),
        "action_id": contract["action_id"],
        "execution_run_id": contract["execution_run_id"],
    }
    if v3 and policy["mode"] == "full":
        # Full is frozen authority: omission of a caller hook must never turn
        # it into the format-only path. Injection is for trusted internal tests.
        if semantic_check is None:
            from .analysis_v3_semantics import verify_semantics
            semantic_check = verify_semantics
        if not callable(semantic_check):
            raise ValueError("A frozen full policy requires its semantic checker")
        semantic = semantic_check(raw, contract=contract, completion=completion,
            receipt=deepcopy(receipt), read_verified=read_verified)
        if (not isinstance(semantic, dict)
                or semantic.get("schema") != "analysis-v3-semantics-receipt-v1"
                or semantic.get("status") != "passed"
                or semantic.get("scope") != "source_quantity_and_recorded_method_consistency_only"
                or semantic.get("scientific_validation") is not False):
            raise ValueError("Semantic checker did not return its verification receipt")
        verified = semantic.get("verified_files")
        if not isinstance(verified, list):
            raise ValueError("Semantic verification must include actual current-Run file receipts")
        merged = {row["path"]: row for row in receipt["verified_files"]}
        for row in verified:
            if not isinstance(row, dict) or set(row) != {"path", "sha256", "bytes"}:
                raise ValueError("Semantic verification returned an invalid file receipt")
            matches = [item for item in outputs if item.get("path") == row["path"]]
            if (len(matches) != 1
                    or any(matches[0].get(key) != row[key] for key in ("path", "sha256", "bytes"))
                    or row["path"] in merged and merged[row["path"]] != row):
                raise ValueError("Semantic verification file receipt differs from this exact Run")
            merged[row["path"]] = deepcopy(row)
        receipt["verified_files"] = sorted(merged.values(), key=lambda row: row["path"])
        receipt["semantic_check"] = semantic
    if v3:
        from .analysis_evidence_errors import check_receipt_budget
        check_receipt_budget(receipt)
    return receipt
