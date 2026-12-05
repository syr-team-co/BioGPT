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


def _normalize_status(raw_status: Any) -> str:
    status = str(raw_status or "").strip().lower()
    if status in {"succeeded", "completed"}:
        return "success"
    if status in {"failed", "fail"}:
        return "error"
    return status or "unknown"


def _safe_text(raw: Any, max_len: int = 240) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _to_plan_dict(plan_like: Any) -> dict[str, Any]:
    if isinstance(plan_like, dict):
        return plan_like
    if isinstance(plan_like, str):
        try:
            decoded = json.loads(plan_like)
            if isinstance(decoded, dict):
                return decoded
        except Exception:
            return {}
    return {}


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


def _status_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for node in nodes:
        status = _normalize_status(node.get("status"))
        out[status] = out.get(status, 0) + 1
    return out


def _extract_instruction_keywords(instruction: str) -> set[str]:
    out: set[str] = set()
    for token in _WORD_PATTERN.findall(str(instruction or "").lower()):
        if len(token) >= 3:
            out.add(token)
    return out


def _node_text(node: dict[str, Any]) -> str:
    return " ".join(
        [
            str(node.get("id") or ""),
            str(node.get("label") or ""),
            str(node.get("worker_type") or ""),
            str(node.get("instruction") or ""),
        ]
    ).lower()


def _rank_focus_nodes(
    nodes: list[dict[str, Any]],
    instruction: str,
    *,
    focus_nodes: int,
) -> list[str]:
    if not nodes:
        return []
    keywords = _extract_instruction_keywords(instruction)
    status_weight = {
        "running": 9,
        "error": 8,
        "failed": 8,
        "queued": 7,
        "waiting_approval": 7,
        "blocked": 6,
        "pending": 5,
        "ready": 5,
        "idle": 3,
        "success": 1,
        "unknown": 2,
    }

    scored: list[tuple[int, int, str]] = []
    for idx, node in enumerate(nodes):
        node_id = str(node.get("id") or "").strip()
        if not node_id:
            continue
        status = _normalize_status(node.get("status"))
        score = status_weight.get(status, 2)
        haystack = _node_text(node)
        if keywords:
            score += sum(2 for kw in keywords if kw in haystack)
        scored.append((score, -idx, node_id))

    scored.sort(reverse=True)
    take_n = max(1, int(focus_nodes or 1))
    return [item[2] for item in scored[:take_n]]


def _dependency_maps(nodes: list[dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    deps_map: dict[str, list[str]] = {}
    dependents_map: dict[str, list[str]] = {}
    node_ids = {str(node.get("id") or "").strip() for node in nodes}
    node_ids.discard("")

    for node in nodes:
        node_id = str(node.get("id") or "").strip()
        if not node_id:
            continue
        deps_raw = node.get("dependencies") or []
        deps: list[str] = []
        if isinstance(deps_raw, list):
            for dep in deps_raw:
                dep_id = str(dep or "").strip()
                if dep_id and dep_id in node_ids:
                    deps.append(dep_id)
                    dependents_map.setdefault(dep_id, []).append(node_id)
        deps_map[node_id] = deps
    return deps_map, dependents_map


def _expand_subgraph(
    seed_ids: list[str],
    deps_map: dict[str, list[str]],
    dependents_map: dict[str, list[str]],
    *,
    max_nodes: int,
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()

    def add(node_id: str) -> None:
        if not node_id or node_id in seen:
            return
        seen.add(node_id)
        ordered.append(node_id)

    for seed in seed_ids:
        add(seed)
        for parent in deps_map.get(seed, []):
            add(parent)
        for child in dependents_map.get(seed, []):
            add(child)
        if len(ordered) >= max_nodes:
            break
    return ordered[:max_nodes]


def _find_latest_plan_snapshot(recent_history: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    for event in reversed(recent_history or []):
        if str(event.get("type") or "") != "plan_json":
            continue
        content = event.get("content")
        if isinstance(content, dict):
            return content
    return None


def _plan_state_diff_lines(previous_plan: dict[str, Any] | None, current_plan: dict[str, Any]) -> list[str]:
    if not isinstance(previous_plan, dict):
        return ["- no previous Project Flow snapshot"]

    prev_nodes_raw = previous_plan.get("nodes") if isinstance(previous_plan.get("nodes"), list) else []
    curr_nodes_raw = current_plan.get("nodes") if isinstance(current_plan.get("nodes"), list) else []

    prev_map = {
        str(node.get("id") or "").strip(): _normalize_status(node.get("status"))
        for node in prev_nodes_raw
        if isinstance(node, dict) and str(node.get("id") or "").strip()
    }
    curr_map = {
        str(node.get("id") or "").strip(): _normalize_status(node.get("status"))
        for node in curr_nodes_raw
        if isinstance(node, dict) and str(node.get("id") or "").strip()
    }

    lines: list[str] = []
    added = sorted(set(curr_map) - set(prev_map))
    removed = sorted(set(prev_map) - set(curr_map))
    for node_id in added[:8]:
        lines.append(f"- added node: {node_id} status={curr_map.get(node_id, 'unknown')}")
    for node_id in removed[:8]:
        lines.append(f"- removed node: {node_id} previous_status={prev_map.get(node_id, 'unknown')}")

    changed = 0
    for node_id in sorted(set(curr_map).intersection(prev_map)):
        prev_status = prev_map[node_id]
        curr_status = curr_map[node_id]
        if prev_status != curr_status:
            lines.append(f"- status changed: {node_id} {prev_status} -> {curr_status}")
            changed += 1
            if changed >= 12:
                break

    if not lines:
        lines.append("- no status delta detected")
    return lines


def _recent_runtime_signals(recent_history: list[dict[str, Any]] | None) -> list[str]:
    out: list[str] = []
    if not recent_history:
        return ["- none"]
    for event in reversed(recent_history):
        event_type = str(event.get("type") or "").strip()
        if event_type in {"plan_json", "pi_response"}:
            continue
        content = event.get("content")
        if isinstance(content, dict):
            label = _safe_text(content.get("task_id") or content.get("id") or "", 40)
            status = _safe_text(content.get("status") or content.get("state") or "", 24)
            if label or status:
                out.append(f"- [{event_type}] {label} {status}".strip())
                continue
        out.append(f"- [{event_type}] {_safe_text(content, 140)}")
        if len(out) >= 10:
            break
    return out or ["- none"]


def build_project_flow_focus_context(
    existing_plan_like: dict[str, Any] | str | None,
    *,
    instruction: str,
    recent_history: list[dict[str, Any]] | None,
    focus_nodes: int,
    token_budget: int,
    include_state_diff: bool = True,
) -> dict[str, Any]:
    plan_data = _to_plan_dict(existing_plan_like)
    nodes = [node for node in (plan_data.get("nodes") or []) if isinstance(node, dict)]
    team = [item for item in (plan_data.get("team_roster") or []) if isinstance(item, dict)]

    focus_seed_ids = _rank_focus_nodes(nodes, instruction, focus_nodes=focus_nodes)
    deps_map, dependents_map = _dependency_maps(nodes)
    focus_ids = _expand_subgraph(
        focus_seed_ids,
        deps_map,
        dependents_map,
        max_nodes=max(2, int(focus_nodes or 1) * 2),
    )
    if not focus_ids:
        for node in nodes[: max(2, int(focus_nodes or 1))]:
            node_id = str(node.get("id") or "").strip()
            if node_id:
                focus_ids.append(node_id)

    node_map = {
        str(node.get("id") or "").strip(): node
        for node in nodes
        if str(node.get("id") or "").strip()
    }

    status_counts = _status_counts(nodes)
    status_summary = ", ".join([f"{name}:{count}" for name, count in sorted(status_counts.items())]) or "none"

    roster_summary = ", ".join(
        [
            f"{_safe_text(item.get('worker_type'), 48)}({_safe_text(item.get('worker_name'), 48) or 'auto'})"
            for item in team[:8]
        ]
    ) or "none"

    lines: list[str] = []
    lines.append("[Plan Snapshot]")
    lines.append(f"- nodes_total: {len(nodes)}")
    lines.append(f"- team_total: {len(team)}")
    lines.append(f"- status_counts: {status_summary}")
    lines.append(f"- team_roster: {roster_summary}")
    lines.append("")
    lines.append("[Focused Subgraph]")
    for node_id in focus_ids:
        node = node_map.get(node_id)
        if not node:
            continue
        deps = node.get("dependencies") or []
        if not isinstance(deps, list):
            deps = []
        outputs = node.get("outputs") if isinstance(node.get("outputs"), list) else []
        expected_outputs = (
            node.get("expected_outputs") if isinstance(node.get("expected_outputs"), list) else []
        )
        lines.append(
            "- id={id} status={status} worker={worker} deps={deps} label={label}".format(
                id=_safe_text(node_id, 32),
                status=_safe_text(_normalize_status(node.get("status")), 20),
                worker=_safe_text(node.get("worker_type"), 40) or "unknown",
                deps=",".join([_safe_text(dep, 24) for dep in deps[:4]]) or "-",
                label=_safe_text(node.get("label"), 120) or "-",
            )
        )
        if outputs:
            out_text = ", ".join(_safe_text(item, 48) for item in outputs[:4])
            lines.append(f"  outputs={out_text}")
        if expected_outputs:
            exp_text = ", ".join(_safe_text(item, 60) for item in expected_outputs[:3])
            lines.append(f"  expected_outputs={exp_text}")

    lines.append("")
    lines.append("[Recent Runtime Signals]")
    lines.extend(_recent_runtime_signals(recent_history))

    if include_state_diff:
        lines.append("")
        lines.append("[State Diff vs Previous Snapshot]")
        previous_plan = _find_latest_plan_snapshot(recent_history)
        lines.extend(_plan_state_diff_lines(previous_plan, plan_data))

    lines.append("")
    lines.append("[Current Instruction]")
    lines.append(_safe_text(instruction, 800))

    text = "\n".join(lines).strip()
    text = truncate_text_by_tokens(text, max(300, int(token_budget or 0)))
    return {"text": text, "focus_node_ids": focus_ids, "plan_data": plan_data}
