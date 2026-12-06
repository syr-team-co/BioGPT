from __future__ import annotations

from typing import Any


def estimate_tokens(text: str | None) -> int:
    content = str(text or "")
    # Lightweight estimation: ~4 chars per token for mixed CN/EN text.
    return max(1, (len(content) + 3) // 4)


def _normalize_message_content(message_obj: dict[str, Any]) -> str:
    role = str(message_obj.get("role") or "").strip().lower()
    content = str(message_obj.get("content") or "")

    if role == "worker":
        worker_type = str(message_obj.get("workerType") or "UnknownWorker")
        return f"[Worker:{worker_type}] {content}"
    return content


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

