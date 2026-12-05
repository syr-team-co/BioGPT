"""Production publication checks: verified files and declared formats, no LLM.

The policy is frozen at confirmation. Historical Runs keep their original
receipts and policy, including on Resume; this never republishes old failures.
"""
from .execution_profile import (
    DELIVERY_FIELD, is_source_first_contract, validate_delivery_checks,
)

POLICY_FIELD = "publication_check_policy"
FILES_ONLY = "files-only-v1"
GATE = "verified-file-delivery-v1"
SCOPE = "file_integrity_and_declared_format_only"


def policy_extension(*, source_contract=None, is_resume=False):
    if is_resume:
        value = (source_contract or {}).get(POLICY_FIELD)
        return {POLICY_FIELD: value} if value is not None else {}
    return {POLICY_FIELD: FILES_ONLY}


def files_only(contract):
    value = contract.get(POLICY_FIELD)
    if value is not None and value != FILES_ONLY:
        raise ValueError("Unsupported publication check policy")
    return value == FILES_ONLY


def check_file_delivery(files, contract, completion, original):
    """File Service has verified all outputs; check any explicit JSON format.

    Source-first keeps its deterministic finish_task receipt and drift checks.
    An unresolved scientific interpretation no longer triggers a reviewer call.
    """
    from .deterministic_delivery import _verified_bytes, validate_json_object

    base = {"gate_kind": GATE, "scope": SCOPE, "scientific_validation": False}
    try:
        if not files_only(contract) or not completion.get("verified"):
            raise ValueError("A confirmed file-only policy and verified outputs are required")
        if is_source_first_contract(contract):
            from .source_first_verification import verify_source_first, validate_source_receipt

            if not isinstance(original, dict) or not original.get("source_first_receipt"):
                raise ValueError("Missing server-issued source-first finish_task receipt")
            receipt = verify_source_first(files, contract, completion, submission=original.get("source_submission"))
            validate_source_receipt(receipt, contract, completion)
            if receipt != original["source_first_receipt"] or receipt["status"] == "contradiction":
                raise ValueError("Source evidence changed after finish_task or contradicts the frozen request")
            completion["source_first_receipt"] = receipt
        if DELIVERY_FIELD in contract:
            checks = validate_delivery_checks(contract[DELIVERY_FIELD])
            path = contract["output_dir"].rstrip("/") + "/" + checks["path"]
            rows = [r for r in completion["verified_outputs"] if r["path"] == path]
            if len(rows) != 1:
                raise ValueError("Delivery JSON is not a uniquely verified output of this Run")
            validate_json_object(_verified_bytes(files, path, rows[0]), checks["json_schema"])
    except (ValueError, OSError, KeyError) as exc:
        return {**base, "status": "failed", "detail": "File delivery check failed: " + str(exc)[:1800]}
    return {**base, "status": "passed", "detail":
            "Verified current-Run files and any declared delivery format. "
            "No additional model review or independent scientific validation was performed."}


def require_saved_file_check(contract, check):
    from backend.services.mapcore.store import MapCoreConflict

    if (not files_only(contract) or check.get("status") != "passed"
            or check.get("gate_kind") != GATE or check.get("scope") != SCOPE
            or check.get("scientific_validation") is not False):
        raise MapCoreConflict("Missing verified file-delivery check")
    if is_source_first_contract(contract):
        from .source_first_verification import validate_source_receipt

        receipt = check.get("source_first_receipt")
        validate_source_receipt(receipt, contract, {
            "verified": True, "action_id": contract["action_id"],
            "execution_run_id": contract["execution_run_id"],
            "verified_outputs": check.get("verified_outputs", []),
            "output_paths": [r["path"] for r in check.get("verified_outputs", [])],
        })
        if receipt["status"] == "contradiction":
            raise MapCoreConflict("Contradictory source receipt cannot authorize publication")
