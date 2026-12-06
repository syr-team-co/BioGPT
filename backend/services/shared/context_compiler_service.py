from __future__ import annotations

import json
import re
from typing import Any

_KV_PATTERN = re.compile(r"^([A-Za-z0-9_.-]+):\s*(.*)$")
_WORD_PATTERN = re.compile(r"[A-Za-z0-9_]{3,}")


def estimate_tokens(text: str | None) -> int:
    return max(1, (len(str(text or "")) + 3) // 4)


def truncate_text_by_tokens(text: str | None, max_tokens: int) -> str:
    value = str(text or "")
    budget = max(1, int(max_tokens or 0))
    max_chars = budget * 4
    if len(value) <= max_chars:
        return value
    if max_chars <= 32:
        return value[:max_chars]
    return value[: max_chars - 28] + "\n...[truncated by token budget]"


def _safe_text(raw: Any, max_len: int = 240) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def parse_file_notes_payload(payload_char: str | None) -> dict[str, Any]:
    payload = str(payload_char or "")
    lines = payload.splitlines()
    fields: dict[str, str] = {}
    ai_fields: dict[str, str] = {}
    section_lines: dict[str, list[str]] = {"structured_metadata": [], "ai_summary": []}
    active_section = ""

    for raw_line in lines[:1200]:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.endswith(":") and stripped[:-1] in section_lines:
            active_section = stripped[:-1]
            continue

        matched = _KV_PATTERN.match(stripped)
        if matched:
            key = matched.group(1).strip()
            value = matched.group(2).strip()
            if key in section_lines:
                active_section = key
                if value:
                    section_lines[key].append(_safe_text(value, 280))
                continue
            if active_section == "ai_summary":
                ai_fields[key] = _safe_text(value, 280)
            else:
                fields[key] = _safe_text(value, 280)
            continue

        if active_section in section_lines:
            clean = stripped[1:].strip() if stripped.startswith("-") else stripped
            if clean:
                section_lines[active_section].append(_safe_text(clean, 280))

    return {
        "fields": fields,
        "ai_fields": ai_fields,
        "structured_lines": section_lines["structured_metadata"],
        "ai_lines": section_lines["ai_summary"],
    }


def _build_single_file_notes_card(
    *,
    file_name: str,
    payload_char: str,
    storage_path: str,
    max_card_chars: int,
    share_pack_source_summary: str = "",
) -> str:
    parsed = parse_file_notes_payload(payload_char)
    fields = parsed["fields"]
    ai_fields = parsed["ai_fields"]
    structured_lines = parsed["structured_lines"]
    ai_lines = parsed["ai_lines"]

    parser = ai_fields.get("parser") or fields.get("parser") or "unknown"
    file_type = ai_fields.get("file_type") or fields.get("type") or "unknown"
    size_bytes = ai_fields.get("size_bytes") or fields.get("size_bytes") or "unknown"
    n_rows = ai_fields.get("n_rows") or fields.get("n_rows") or ""
    n_cols = ai_fields.get("n_cols") or fields.get("n_cols") or ""
    columns = ai_fields.get("columns") or fields.get("columns") or ""
    quality_notes = (
        ai_fields.get("quality_notes")
        or fields.get("quality_notes")
        or fields.get("ai_error")
        or ""
    )
    summary = ai_fields.get("summary") or fields.get("summary") or ""

    line0 = f"[Card] file={_safe_text(file_name, 80)} parser={_safe_text(parser, 40)} type={_safe_text(file_type, 40)}"
    line1 = f"path={_safe_text(storage_path, 180)} size_bytes={_safe_text(size_bytes, 40)}"

    shape_bits: list[str] = []
    if n_rows:
        shape_bits.append(f"rows={_safe_text(n_rows, 24)}")
    if n_cols:
        shape_bits.append(f"cols={_safe_text(n_cols, 24)}")
    shape_line = f"shape={' '.join(shape_bits)}" if shape_bits else ""

    detail_lines: list[str] = []
    if columns:
        detail_lines.append(f"key_columns={_safe_text(columns, 220)}")
    for item in structured_lines[:4]:
        detail_lines.append(f"meta={_safe_text(item, 220)}")
    if summary:
        detail_lines.append(f"summary={_safe_text(summary, 260)}")
    if quality_notes:
        detail_lines.append(f"quality={_safe_text(quality_notes, 260)}")
    for item in ai_lines[:2]:
        detail_lines.append(f"sample={_safe_text(item, 240)}")
    if share_pack_source_summary:
        detail_lines.append(f"source={_safe_text(share_pack_source_summary, 260)}")

    out_lines = [line0, line1]
    if shape_line:
        out_lines.append(shape_line)
    out_lines.extend(detail_lines)
    card = "\n".join([line for line in out_lines if line]).strip()

    if len(card) > max(200, int(max_card_chars)):
        card = card[: max(200, int(max_card_chars)) - 3] + "..."
    return card


def compile_file_notes_cards(
    file_entries: list[dict[str, Any]] | None,
    *,
    token_budget: int,
    max_cards: int,
    max_card_chars: int,
    include_header: bool = True,
) -> dict[str, Any]:
    entries = [item for item in (file_entries or []) if isinstance(item, dict)]
    if not entries:
        return {"text": "", "cards": [], "used_tokens": 0}

    cards: list[str] = []
    budget = max(200, int(token_budget or 0))
    card_limit = max(1, int(max_cards or 1))
    card_chars = max(200, int(max_card_chars or 200))

    for entry in entries:
        payload = str(entry.get("payload_char") or "")
        if not payload.strip():
            continue
        card = _build_single_file_notes_card(
            file_name=str(entry.get("file_name") or entry.get("name") or "unknown"),
            payload_char=payload,
            storage_path=str(entry.get("storage_path") or ""),
            max_card_chars=card_chars,
            share_pack_source_summary=str(entry.get("share_pack_source_summary") or ""),
        )
        if not card:
            continue
        candidate_cards = cards + [card]
        candidate_text = "\n\n".join(candidate_cards)
        if cards and estimate_tokens(candidate_text) > budget:
            break
        cards.append(card)
        if len(cards) >= card_limit:
            break

    if not cards:
        fallback = _safe_text(str(entries[0].get("payload_char") or ""), 800)
        if not fallback:
            return {"text": "", "cards": [], "used_tokens": 0}
        fallback_text = truncate_text_by_tokens(fallback, budget)
        return {"text": fallback_text, "cards": [fallback_text], "used_tokens": estimate_tokens(fallback_text)}

    text_body = "\n\n".join(cards)
    if include_header:
        header = (
            "====== Optional File Notes Cards ======\n"
            f"cards: {len(cards)} | token_budget: {budget}\n\n"
        )
        final_text = header + text_body
    else:
        final_text = text_body
    final_text = truncate_text_by_tokens(final_text, budget)
    return {"text": final_text, "cards": cards, "used_tokens": estimate_tokens(final_text)}


# Backward-compatible aliases for older imports. The payload now represents
# optional file notes, not generated AI metadata.
parse_metatext_payload = parse_file_notes_payload
compile_metatext_cards = compile_file_notes_cards

