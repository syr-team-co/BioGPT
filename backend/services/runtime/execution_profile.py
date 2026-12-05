"""Server-owned, opt-in execution profiles and bounded delivery contracts.

These fields belong to the human confirmation boundary, never the model's Plan
schema. A feature flag admits new lean Runs; an already frozen Run (including
its continuation) remains usable independently of the current flag.
"""
from copy import deepcopy
import json
import hashlib
import math
import os


PROFILE_FIELD = "execution_profile_version"
DELIVERY_FIELD = "delivery_checks"
ANALYSIS_FIELD = "analysis_selection_policy"
ANALYSIS_VERSION = "analysis-selection-v1"
ANALYSIS_V2_VERSION = "analysis-selection-v2"
ANALYSIS_V3_VERSION = "analysis-selection-v3"
REQUEST_BINDING_FIELD = "analysis_request_binding"
LEAN_PROFILE = "lean-v1"
SOURCE_FIRST_PROFILE = "source-first-v1"
PRIOR_REQUESTS_FIELD = "source_first_prior_requests"
MAX_DELIVERY_BYTES = 8192
_SCALAR_TYPES = {"string", "number", "integer", "boolean", "null"}


def _scalar(value):
    return (value is None or isinstance(value, str) and "\x00" not in value or isinstance(value, (bool, int))
            or isinstance(value, float) and math.isfinite(value))


def _valid_name(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 256
            and not any(ord(char) < 32 for char in value))


def _property_schema(value):
    if not isinstance(value, dict) or set(value) - {"type", "enum", "const"}:
        raise ValueError("Delivery properties only support scalar type, enum and const")
    if not isinstance(value.get("type"), str) or value["type"] not in _SCALAR_TYPES:
        raise ValueError("Delivery properties require a scalar JSON type")
    if "enum" in value and (not isinstance(value["enum"], list) or not 1 <= len(value["enum"]) <= 128
                            or not all(_scalar(item) for item in value["enum"])):
        raise ValueError("Delivery enum must contain 1-128 finite scalar values")
    if "const" in value and not _scalar(value["const"]):
        raise ValueError("Delivery const must be a finite scalar value")


def validate_delivery_checks(value):
    """Return a defensive copy of the restricted, run-relative JSON check."""
    if not isinstance(value, dict) or set(value) != {"schema", "path", "json_schema"}:
        raise ValueError("Delivery checks require schema, path and json_schema only")
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("Delivery checks must be finite JSON data") from exc
    if len(encoded) > MAX_DELIVERY_BYTES:
        raise ValueError("Delivery checks exceed the 8192-byte limit")
    if value["schema"] != "json-object-v1":
        raise ValueError("Unsupported delivery check schema")
    path = value["path"]
    if (not isinstance(path, str) or not path or len(path) > 1024
            or path != path.strip() or "\\" in path or ":" in path
            or any(ord(char) < 32 for char in path)
            or any(not part or part.startswith(".") for part in path.split("/"))):
        raise ValueError("Delivery path must be an ordinary relative file path within this Run")
    schema = value["json_schema"]
    if (not isinstance(schema, dict)
            or set(schema) - {"type", "properties", "required", "additionalProperties"}
            or schema.get("type") != "object"):
        raise ValueError("Delivery JSON schema must be a restricted object schema")
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not 1 <= len(properties) <= 64:
        raise ValueError("Delivery JSON schema requires 1-64 scalar properties")
    for name, item in properties.items():
        if not _valid_name(name):
            raise ValueError("Delivery property names must be nonempty ordinary strings")
        _property_schema(item)
    required = schema.get("required", [])
    if (not isinstance(required, list) or not all(isinstance(name, str) for name in required)
            or len(set(required)) != len(required) or not set(required).issubset(properties)):
        raise ValueError("Delivery required fields must be unique declared property names")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        raise ValueError("Delivery additionalProperties must be a boolean")
    return deepcopy(value)


def validate_contract_profile(contract):
    """Validate persisted profile fields without consulting the feature flag."""
    from . import source_fast_options as fast
    if fast.FIELD in contract and (not is_source_first_contract(contract)
            or fast.checked(contract[fast.FIELD]) != contract[fast.FIELD]):
        raise ValueError("Invalid frozen source-first experiments")
    if PRIOR_REQUESTS_FIELD in contract:
        archive = contract[PRIOR_REQUESTS_FIELD]
        current = (contract.get("source_request_ref") or {}).get("sha256")
        required = {row.get("source_request_sha256") for row in contract.get("requirement_evidence", [])
                    if row.get("origin") == "user_quote" and row.get("source_request_sha256") != current}
        if (not is_source_first_contract(contract) or not isinstance(archive, dict) or set(archive) != required
                or any(text is not None and (not isinstance(text, str) or len(text) > 4000
                       or hashlib.sha256(text.encode("utf-8")).hexdigest() != digest) for digest, text in archive.items())
                or sum(len(text or "") for text in archive.values()) > 8000):
            raise ValueError("Invalid archived source-first request context")
    if PROFILE_FIELD not in contract:
        if DELIVERY_FIELD in contract or ANALYSIS_FIELD in contract or REQUEST_BINDING_FIELD in contract:
            raise ValueError("Delivery and analysis checks require a frozen lean execution profile")
        return contract
    if contract[PROFILE_FIELD] not in (LEAN_PROFILE, SOURCE_FIRST_PROFILE):
        raise ValueError("Unsupported frozen execution profile")
    if contract.get("contract_schema_version") != 2:
        raise ValueError("Lean execution requires a v2 frozen execution contract")
    if (not isinstance(contract.get("source_request"), str) or not contract["source_request"].strip()
            or contract.get("acceptance_required") is not True):
        raise ValueError("Lean execution requires the original request and mandatory acceptance")
    if DELIVERY_FIELD in contract:
        validate_delivery_checks(contract[DELIVERY_FIELD])
    if is_source_first_contract(contract) and (
            ANALYSIS_FIELD in contract or REQUEST_BINDING_FIELD in contract or "assumption_resolution_policy_version" in contract):
        raise ValueError("Source-first execution cannot inherit planner analysis or assumption policies")
    if ANALYSIS_FIELD in contract:
        analysis = validate_analysis_policy(contract[ANALYSIS_FIELD])
        if "answer_field" in analysis:
            delivery = contract.get(DELIVERY_FIELD)
            if (not isinstance(delivery, dict)
                    or analysis["answer_field"] not in delivery.get("json_schema", {}).get("required", [])):
                raise ValueError("Analysis answer_field must bind a required frozen delivery field")
    if is_analysis_v3_contract(contract):
        from .analysis_request_binding import validate_request_binding
        validate_request_binding(contract)
    elif REQUEST_BINDING_FIELD in contract:
        raise ValueError("Request bindings belong only to an explicitly frozen v3 policy")
    return contract


def validate_analysis_policy(value):
    """Bounded, human-confirmed evidence location, not model-supplied authority."""
    allowed = {"version", "path", "answer_field"}
    if isinstance(value, dict) and value.get("version") == ANALYSIS_V3_VERSION:
        allowed.add("mode")
    if (not isinstance(value, dict) or not {"version", "path"}.issubset(value)
            or set(value) - allowed):
        raise ValueError("Analysis selection policy requires version, path and optional answer_field only")
    if value["version"] not in (ANALYSIS_VERSION, ANALYSIS_V2_VERSION, ANALYSIS_V3_VERSION):
        raise ValueError("Unsupported analysis selection policy version")
    if value["version"] == ANALYSIS_V3_VERSION and value.get("mode") not in ("format", "full"):
        raise ValueError("V3 analysis policy requires an explicit format or full mode")
    if "answer_field" in value and not _valid_name(value["answer_field"]):
        raise ValueError("Analysis answer_field must be an ordinary JSON property name")
    path = value["path"]
    if (not isinstance(path, str) or not path or len(path) > 1024
            or path != path.strip() or "\\" in path or ":" in path
            or any(ord(char) < 32 for char in path)
            or any(not part or part.startswith(".") for part in path.split("/"))
            or not path.endswith(".json")):
        raise ValueError("Analysis selection path must be an ordinary relative JSON file within this Run")
    try:
        path.encode("utf-8")
        if "answer_field" in value:
            value["answer_field"].encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Analysis selection policy must contain valid Unicode") from exc
    return deepcopy(value)


def is_lean_contract(contract):
    return isinstance(contract, dict) and contract.get(PROFILE_FIELD) == LEAN_PROFILE


def is_source_first_contract(contract):
    return isinstance(contract, dict) and contract.get(PROFILE_FIELD) == SOURCE_FIRST_PROFILE


def is_analysis_v2_contract(contract):
    """The immutable human selection, not a process flag, selects v2 behavior.

    Old v1 and standard Runs keep their original rendering and verification,
    including when resumed after the application's configuration changes.
    """
    return (is_lean_contract(contract)
            and isinstance(contract.get(ANALYSIS_FIELD), dict)
            and contract[ANALYSIS_FIELD].get("version") == ANALYSIS_V2_VERSION)


def is_analysis_v3_contract(contract):
    return (is_lean_contract(contract)
            and isinstance(contract.get(ANALYSIS_FIELD), dict)
            and contract[ANALYSIS_FIELD].get("version") == ANALYSIS_V3_VERSION)


def uses_compact_analysis_context(contract):
    return is_analysis_v2_contract(contract) or is_analysis_v3_contract(contract)


DEFAULT_PROFILE_ENV = "BIOGPT_DEFAULT_EXECUTION_PROFILE"
DEFAULT_FAST_OPTIONS_ENV = "BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS"


def start_defaults():
    """The selection this deployment's UI proposes for a newly confirmed (non-Resume) Run.

    This is presentation data, not admission. The server still never opts in on
    an omitted profile: the UI must send the selection explicitly to
    start-preview and confirm, where the usual flag, provenance and
    approval-hash checks apply. A default that this deployment could not admit
    is not offered, so removing a flag returns the UI to standard Runs.
    """
    if (os.environ.get(DEFAULT_PROFILE_ENV, "").strip() != SOURCE_FIRST_PROFILE
            or os.environ.get("BIOGPT_SOURCE_FIRST", "0").strip() != "1"):
        return {"execution_profile": None}
    defaults = {"execution_profile": SOURCE_FIRST_PROFILE}
    names = [name.strip() for name in os.environ.get(DEFAULT_FAST_OPTIONS_ENV, "").split(",") if name.strip()]
    if names and os.environ.get("BIOGPT_SOURCE_FAST_EXPERIMENT") == "1":
        from . import source_fast_options as fast
        try:
            defaults["source_fast_options"] = fast.checked(names)
        except ValueError:
            pass  # A misspelt option must not block every Start; run without the extras.
    return defaults


def profile_extension(*, execution_profile=None, delivery_checks=None, analysis_selection_policy=None,
                      source_fast_options=None, source_contract=None, is_resume=False):
    """Select at confirmation or inherit an immutable source Run's selection.

    Omitted/None parameters never opt in. Explicit standard produces no new
    fields, preserving the approval hashes and representation of old contracts.
    """
    if execution_profile is not None and execution_profile not in ("standard", LEAN_PROFILE, SOURCE_FIRST_PROFILE):
        raise ValueError("execution_profile must be standard, lean-v1 or source-first-v1")
    from . import source_fast_options as fast
    checks = validate_delivery_checks(delivery_checks) if delivery_checks is not None else None
    analysis = validate_analysis_policy(analysis_selection_policy) if analysis_selection_policy is not None else None
    if is_resume:
        if not isinstance(source_contract, dict) or not source_contract:
            raise ValueError("Resume requires the source Run's frozen execution contract")
        validate_contract_profile(source_contract)
        inherited = {key: deepcopy(source_contract[key]) for key in (PROFILE_FIELD, DELIVERY_FIELD, ANALYSIS_FIELD, fast.FIELD)
                     if key in source_contract}
        if source_fast_options is not None and fast.checked(source_fast_options) != inherited.get(fast.FIELD):
            raise ValueError("Resume must inherit the source Run's experiment options")
        if execution_profile is not None and execution_profile != inherited.get(PROFILE_FIELD, "standard"):
            raise ValueError("Resume must inherit the source Run's execution profile")
        # Python considers False == 0 (and True == 1). Resume must compare the
        # frozen JSON representation, not coerce distinct enum/const values.
        if (checks is not None and json.dumps(checks, sort_keys=True)
                != json.dumps(inherited.get(DELIVERY_FIELD), sort_keys=True)):
            raise ValueError("Resume must inherit the source Run's delivery checks")
        if analysis is not None and analysis != inherited.get(ANALYSIS_FIELD):
            raise ValueError("Resume must inherit the source Run's analysis selection policy")
        return inherited
    extensions = fast.admit(source_fast_options, execution_profile)
    if execution_profile == SOURCE_FIRST_PROFILE:
        if os.environ.get("BIOGPT_SOURCE_FIRST", "0").strip() != "1":
            raise ValueError("Source-first execution is disabled; enable it only for an isolated comparison")
        if analysis is not None:
            raise ValueError("Source-first execution does not accept an analysis selection policy")
        return {PROFILE_FIELD: SOURCE_FIRST_PROFILE, **extensions, **({DELIVERY_FIELD: checks} if checks is not None else {})}
    if execution_profile != LEAN_PROFILE:
        if checks is not None or analysis is not None:
            raise ValueError("Delivery and analysis checks require explicit lean-v1 execution selection")
        return {}
    if os.environ.get("BIOGPT_LEAN_EXECUTION", "0").strip() != "1":
        raise ValueError("Lean execution is disabled; enable it only for an isolated comparison")
    if analysis is not None and os.environ.get("BIOGPT_LEAN_ANALYSIS_SELECTION", "0").strip() != "1":
        raise ValueError("Lean analysis selection is disabled; enable it only for an isolated comparison")
    if (analysis is not None and analysis["version"] == ANALYSIS_V3_VERSION
            and os.environ.get("BIOGPT_LEAN_ANALYSIS_V3", "0").strip() != "1"):
        raise ValueError("Lean analysis v3 is disabled; enable it only for an isolated comparison")
    return {PROFILE_FIELD: LEAN_PROFILE, **({DELIVERY_FIELD: checks} if checks is not None else {}),
            **({ANALYSIS_FIELD: analysis} if analysis is not None else {})}
