"""One model-facing query boundary for Chat and Task Agent.

Call explanations stay in the existing call receipt. They are not SQL query
arguments. Invalid fields are rejected, not silently discarded or executed.
"""
from copy import deepcopy

from jsonschema import Draft202012Validator

from .query import HiResQuery, TOOL_PARAMETERS, query_page


def task_parameters():
    from backend.services.observer.project_context import TOOL_PARAMETERS as legacy
    schema = deepcopy(legacy)
    schema["properties"]["explanation"] = deepcopy(TOOL_PARAMETERS["properties"]["explanation"])
    schema["properties"]["limit"] = deepcopy(TOOL_PARAMETERS["properties"]["limit"])
    return schema


def arguments(name, args, schema):
    if not isinstance(args, dict):
        raise ValueError(f"{name} arguments must be a JSON object")
    # Give useful bounds before generic schema errors. Never clamp or broaden.
    query_page(args.get("offset", 0), args.get("limit", 20))
    errors = list(Draft202012Validator(schema).iter_errors(args))
    if errors:
        error = errors[0]
        field = ".".join(str(p) for p in error.absolute_path) or "arguments"
        if error.validator == "additionalProperties":
            unknown = sorted(set(args) - set(schema.get("properties", {})))
            raise ValueError(f"{name}: unsupported argument(s): {', '.join(unknown)}. "
                             f"Allowed arguments: {', '.join(schema.get('properties', {}))}")
        if error.validator == "enum":
            hint = (" For task details, call query_project_map(view=detail) with the exact entity_id/entity_type/revision."
                    if name == "query_project_tasks" and field == "view" else "")
            raise ValueError(f"{name}: {field} must be one of {', '.join(map(str, error.validator_value))}.{hint}")
        raise ValueError(f"{name}: invalid {field}; {error.message}")
    return {k: v for k, v in args.items() if k != "explanation"}


def query_map(bound, args, *, specialist_id=""):
    clean = arguments("query_project_map", args, TOOL_PARAMETERS)
    return HiResQuery(bound.store).query(bound.project_id, specialist_id=specialist_id, **clean)


def query_tasks(bound, args, *, specialist_id=""):
    clean = arguments("query_project_tasks", args, task_parameters())
    view = clean.pop("view", "tasks")
    if view == "project_map":
        if any(clean.get(k) for k in ("execution_run_id", "compare_execution_run_id", "output_offset")):
            raise ValueError("project_map does not select Runs or output pages; use versions or tasks")
        return HiResQuery(bound.store).query(bound.project_id, specialist_id=specialist_id,
                                            view="outline", offset=clean.get("offset", 0))
    from .task_query import TaskQuery
    return TaskQuery(bound.store, bound.project_id).query(view=view, **clean)
