"""Compact JSON-transport catalog. Presentation only: never an execution allowlist."""
import json

CORE = frozenset({"inspect_files", "check_outputs", "figure_sources", "write_and_run", "run_shell", "read_file", "list_dir", "write_file",
                  "edit_file", "finish_task", "read_execution_evidence", "query_project_map", "view_image"})
LOOKUP = "describe_run_tool"
LOOKUP_SPEC = {"description": "Read the exact current Run schema of one advertised tool.",
               "parameters": {"type": "object", "additionalProperties": False,
                              "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 120}},
                              "required": ["name"]}}


def json_registry(contract, registry, transport):
    from .source_fast_options import enabled_for
    if registry is not None and transport == "json" and enabled_for(contract, "compact_first_turn"):
        return {**registry, LOOKUP: LOOKUP_SPEC}
    return registry


def public_spec(spec):
    return {k: spec[k] for k in ("description", "parameters")}


def render(specs):
    lines = ["Available tools (required arguments marked *; other constraints shown inline):"]
    for name, spec in specs.items():
        if name not in CORE:
            continue
        params = dict(spec["parameters"])
        required = set(params.pop("required", []))
        props = params.pop("properties", {})
        params.pop("type", None)  # Registry tools always take an object.
        parts = []
        for field, rule in props.items():
            rule = dict(rule)
            kind = rule.pop("type", "any")
            suffix = json.dumps(rule, ensure_ascii=False, separators=(",", ":")) if rule else ""
            parts.append(f"{field}{'*' if field in required else ''}:{kind}{suffix}")
        if params:
            parts.append("object constraints: " + json.dumps(params, ensure_ascii=False, separators=(",", ":")))
        lines.append(name + " — " + spec["description"] + "\n  " + "; ".join(parts))
    rare = sorted(set(specs) - CORE - {LOOKUP})
    lines.append("Other available tools: " + ", ".join(rare) + ".")
    lines.append(LOOKUP + '(name*:string) returns the exact current Run schema and description of one advertised tool. '
                 'Common tools above need no lookup. Never guess rare arguments.')
    return "\n".join(lines)
