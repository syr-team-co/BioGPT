from __future__ import annotations

from typing import Any


def estimate_tokens(text: str | None) -> int:
    content = str(text or "")
    # Lightweight estimation: ~4 chars per token for mixed CN/EN text.
    return max(1, (len(content) + 3) // 4)


def _normalize_message_role(raw_role: str | None) -> str:
    role = str(raw_role or "").strip().lower()
    if role == "pi":
        return "assistant"
    return "user"


def _normalize_message_content(message_obj: dict[str, Any]) -> str:
    role = str(message_obj.get("role") or "").strip().lower()
    content = str(message_obj.get("content") or "")

    if role == "worker":
        worker_type = str(message_obj.get("workerType") or "UnknownWorker")
        return f"[Worker:{worker_type}] {content}"
    return content


def _message_token_cost(message_obj: dict[str, Any]) -> int:
    role = str(message_obj.get("role") or "").strip()
    content = _normalize_message_content(message_obj)
    return estimate_tokens(f"{role}: {content}") + 2


def _message_to_model_message(message_obj: dict[str, Any]) -> dict[str, str]:
    return {
        "role": _normalize_message_role(message_obj.get("role")),
        "content": _normalize_message_content(message_obj),
    }


def _format_messages_for_summary(messages: list[dict[str, Any]], max_tokens: int) -> str:
    if not messages:
        return "(none)"

    max_chars = max(1200, int(max_tokens) * 4)
    chunks: list[str] = []
    current_chars = 0
    for idx, msg in enumerate(messages, start=1):
        msg_id = str(msg.get("id") or f"msg_{idx}")
        role = str(msg.get("role") or "unknown")
        content = _normalize_message_content(msg).strip()
        line = f"[{msg_id}] ({role}) {content}\n"
        if current_chars + len(line) > max_chars:
            remain = max_chars - current_chars
            if remain > 80:
                line = line[:remain]
                chunks.append(line)
            break
        chunks.append(line)
        current_chars += len(line)
    return "".join(chunks).strip() or "(none)"


def _fallback_summary(previous_summary: str, older_messages: list[dict[str, Any]]) -> str:
    lines = []
    if previous_summary.strip():
        lines.append("Existing summary:")
        lines.append(previous_summary.strip()[:2000])
        lines.append("")
    lines.append("Recent archived turns:")
    for msg in older_messages[-8:]:
        role = str(msg.get("role") or "unknown")
        content = _normalize_message_content(msg).strip().replace("\n", " ")
        lines.append(f"- ({role}) {content[:240]}")
    return "\n".join(lines).strip()


def summarize_for_compaction(
    *,
    client,
    model: str,
    previous_summary: str,
    older_messages: list[dict[str, Any]],
    max_input_tokens: int,
) -> str:
    if not older_messages:
        return previous_summary.strip()

    summary_source = _format_messages_for_summary(older_messages, max_tokens=max_input_tokens)
    sys_prompt = (
        "You are compacting chat history for a BioLab worker-centered workspace. "
        "Write a concise memory summary for future turns. "
        "Keep facts, decisions, tool outcomes, errors, and pending tasks. "
        "Do not invent file names or results."
    )
    user_prompt = f"""
[Previous Summary]
{previous_summary or "(none)"}

[New Older Turns To Compact]
{summary_source}

Return plain text with sections:
1) Goal/Context
2) Confirmed facts/results
3) Open tasks / pending decisions
4) Constraints / caveats
Keep under 1200 words.
""".strip()

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
        )
        text = (resp.choices[0].message.content or "").strip()
        if text:
            return text
    except Exception:
        pass
    return _fallback_summary(previous_summary, older_messages)


def _take_recent_messages_by_tokens(
    messages: list[dict[str, Any]],
    *,
    token_budget: int,
) -> list[dict[str, Any]]:
    if not messages:
        return []

    budget = max(200, int(token_budget or 0))
    selected: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(messages):
        cost = _message_token_cost(msg)
        if selected and used + cost > budget:
            break
        selected.append(msg)
        used += cost
    selected.reverse()
    return selected


def _find_message_index(messages: list[dict[str, Any]], target_message_id: str | None) -> int:
    needle = str(target_message_id or "").strip()
    if not needle:
        return 0
    for idx, msg in enumerate(messages):
        if str(msg.get("id") or "").strip() == needle:
            return idx
    return 0


def build_context_with_compaction(
    *,
    all_messages: list[dict[str, Any]],
    latest_compaction: dict[str, Any] | None,
    client,
    compact_model: str,
    context_max_tokens: int,
    recent_tokens: int,
    compact_trigger_tokens: int,
    compact_input_max_tokens: int,
) -> dict[str, Any]:
    messages = [m for m in (all_messages or []) if isinstance(m, dict) and m.get("content") is not None]
    if not messages:
        return {
            "summary": "",
            "recent_messages": [],
            "model_messages": [],
            "compacted": False,
            "first_kept_message_id": None,
            "source_message_ids": [],
            "tokens_before": 0,
            "tokens_after": 0,
        }

    previous_summary = str((latest_compaction or {}).get("summary") or "").strip()
    previous_first_kept = str((latest_compaction or {}).get("first_kept_message_id") or "").strip() or None
    unsummarized_start = _find_message_index(messages, previous_first_kept)
    unsummarized_messages = messages[unsummarized_start:]

    recent_msgs = _take_recent_messages_by_tokens(
        unsummarized_messages,
        token_budget=recent_tokens,
    )
    recent_ids = {str(m.get("id") or "") for m in recent_msgs}
    older_msgs = [m for m in unsummarized_messages if str(m.get("id") or "") not in recent_ids]

    older_tokens = sum(_message_token_cost(x) for x in older_msgs)
    compacted = False
    summary = previous_summary
    source_message_ids: list[str] = []
    first_kept_message_id = previous_first_kept

    if older_msgs and older_tokens >= max(200, int(compact_trigger_tokens or 0)):
        summary = summarize_for_compaction(
            client=client,
            model=compact_model,
            previous_summary=previous_summary,
            older_messages=older_msgs,
            max_input_tokens=max(1000, int(compact_input_max_tokens or 0)),
        )
        compacted = True
        source_message_ids = [str(m.get("id") or "") for m in older_msgs if str(m.get("id") or "").strip()]
        if recent_msgs:
            first_kept_message_id = str(recent_msgs[0].get("id") or "").strip() or first_kept_message_id

    # Enforce context max tokens after summary is set.
    summary_tokens = estimate_tokens(summary) if summary else 0
    max_tokens = max(1000, int(context_max_tokens or 0))
    remain_for_recent = max(300, max_tokens - summary_tokens)
    recent_msgs = _take_recent_messages_by_tokens(recent_msgs, token_budget=remain_for_recent)

    model_messages = [_message_to_model_message(msg) for msg in recent_msgs]
    tokens_after = summary_tokens + sum(_message_token_cost(x) for x in recent_msgs)

    return {
        "summary": summary,
        "recent_messages": recent_msgs,
        "model_messages": model_messages,
        "compacted": compacted,
        "first_kept_message_id": first_kept_message_id,
        "source_message_ids": source_message_ids,
        "tokens_before": older_tokens,
        "tokens_after": tokens_after,
    }
