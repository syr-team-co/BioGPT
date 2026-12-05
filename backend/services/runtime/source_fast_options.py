"""Explicit per-Run source-first experiments. Flags admit new Runs, not running ones."""
import os

FIELD = "source_fast_options"
OPTIONS = frozenset({"conditional_finish", "first_tool_timing", "warm_first_tool", "compact_first_turn", "shadow_checks"})


def checked(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= len(OPTIONS)
            or any(not isinstance(x, str) or x not in OPTIONS for x in value) or len(set(value)) != len(value)):
        raise ValueError("source_fast_options must be a nonempty list of unique supported experiment options")
    if "warm_first_tool" in value and "first_tool_timing" not in value:
        raise ValueError("warm_first_tool requires first_tool_timing")
    return sorted(value)


def admit(value, profile):
    if value is None:
        return {}
    if profile != "source-first-v1" or os.getenv("BIOGPT_SOURCE_FAST_EXPERIMENT") != "1":
        raise ValueError("Source experiments require explicit source-first execution and isolated experiment admission")
    return {FIELD: checked(value)}


def enabled_for(contract, option):
    return (isinstance(contract, dict) and contract.get("execution_profile_version") == "source-first-v1"
            and option in OPTIONS and option in contract.get(FIELD, ()))
