from __future__ import annotations

import json

from backend.services.biolab.biomanager.biomanager_context_compaction_service import estimate_tokens


def estimate_message_item_tokens(item: dict) -> int:
    if not isinstance(item, dict):
        return 0
    total = estimate_tokens(item.get("content")) + 4
    if item.get("name"):
        total += estimate_tokens(str(item.get("name")))
    tool_calls = item.get("tool_calls")
    if tool_calls:
        try:
            total += estimate_tokens(json.dumps(tool_calls, ensure_ascii=False, sort_keys=True))
        except Exception:
            total += estimate_tokens(str(tool_calls))
    return total


def estimate_message_tokens(messages: list[dict] | None) -> int:
    total = 0
    for item in messages or []:
        total += estimate_message_item_tokens(item)
    return total


def truncate_message_content_by_tokens(message: dict, token_budget: int) -> dict:
    cloned = dict(message or {})
    content = str(cloned.get("content") or "")
    max_chars = max(80, int(token_budget or 0) * 4)
    if len(content) > max_chars:
        cloned["content"] = content[: max_chars - 40] + "\n...[truncated by final context budget]"
    return cloned


def enforce_final_context_budget(messages: list[dict], token_budget: int) -> list[dict]:
    """Best-effort final guardrail before sending messages to a model."""
    safe_budget = max(1000, int(token_budget or 0))
    prepared = [dict(item) for item in (messages or []) if isinstance(item, dict)]
    if estimate_message_tokens(prepared) <= safe_budget:
        return prepared

    # First drop oldest non-system messages while preserving the newest turn.
    while len(prepared) > 2 and estimate_message_tokens(prepared) > safe_budget:
        drop_idx = None
        for idx, item in enumerate(prepared):
            if item.get("role") != "system":
                drop_idx = idx
                break
        if drop_idx is None:
            break
        prepared.pop(drop_idx)

    if estimate_message_tokens(prepared) <= safe_budget:
        return prepared

    # If the system prompt itself is too large, trim it last. Keep room for the
    # newest user/tool context rather than failing with context-length errors.
    non_system_tokens = sum(
        estimate_message_item_tokens(item)
        for item in prepared
        if item.get("role") != "system"
    )
    remaining_for_system = max(300, safe_budget - non_system_tokens - 80)
    for idx, item in enumerate(prepared):
        if item.get("role") == "system":
            prepared[idx] = truncate_message_content_by_tokens(item, remaining_for_system)
            break
    return prepared
