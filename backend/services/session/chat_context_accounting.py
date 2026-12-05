"""Count the actual Chat request envelope, including tool declarations.

The shared 4-character estimator is explicit; these are not provider usage
numbers. Observer enforces its content-pack budget independently of this total.
"""
from __future__ import annotations

import json


def _tokens(value) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return max(1, (len(text) + 3) // 4)


def request_accounting(messages: list[dict], *, tools: list[dict] | None = None, budget: int = 10000) -> dict:
    system, history, image_count = 0, 0, 0
    for item in messages:
        content = item.get("content") or ""
        if isinstance(content, list):
            images = [p for p in content if isinstance(p, dict) and p.get('type') in {'image_url', 'input_image'}]
            image_count += len(images)
            # Base64 length is NOT a vision-token estimator. Keep the estimate
            # explicitly text-only rather than reporting hundreds of thousands
            # of fictitious text tokens for a single image.
            content = [p for p in content if p not in images]
        count = _tokens(content) + 4
        if item.get("tool_calls"):
            count += _tokens(item["tool_calls"])
        if item.get("name"):
            count += _tokens(str(item["name"]))
        if item.get("role") == "system":
            system += count
        else:
            history += count
    tool_tokens = _tokens(tools) if tools else 0
    current = system + history + tool_tokens
    return {"current": current, "system": system, "history": history, "tools": tool_tokens,
            "budget": int(budget), "over_budget": current > int(budget),
            "estimate_method": "characters_divided_by_4_text_only" if image_count else "characters_divided_by_4",
            "image_count": image_count, "image_tokens_included": False,
            "includes_tool_definitions": True,
            "scope": "last_tool_loop_request"}
