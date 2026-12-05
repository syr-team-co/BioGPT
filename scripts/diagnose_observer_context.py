"""Read-only comparison against an existing rendered Project Chat prompt.

No model calls, container inspection, metadata repair, or project writes. The
historical identity/environment prefix is held constant. Project facts come from
today's canonical records; rules and rendering come from the current template.
Run with python -m scripts.diagnose_observer_context PROJECT SNAPSHOT.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from string import Template
from time import perf_counter

from backend.services.observer.project_context import build_context_pack


def estimate(text):
    return (len(text) + 3) // 4


def compare(project: str, snapshot: str):
    raw = Path(snapshot).read_text(encoding="utf-8-sig")
    old = raw[raw.index("[BioLab Worker Runtime]"):].strip()
    selected = None
    marker = "# Selected task modification — same Specialist Chat"
    if marker in old:
        lines = old.split(marker, 1)[1].splitlines()
        selected = next((json.loads(line) for line in lines if line.startswith('{"action_id"')), None)
    worker = (selected or {}).get("worker") or {}
    started = perf_counter()
    pack = build_context_pack(project, focus_context=selected,
        specialist_instance_id=worker.get("specialist_instance_id", ""),
        worker_id=worker.get("worker_id", 0), max_tokens=3333)
    cold_ms = (perf_counter() - started) * 1000
    started = perf_counter()
    build_context_pack(project, focus_context=selected,
        specialist_instance_id=worker.get("specialist_instance_id", ""),
        worker_id=worker.get("worker_id", 0), max_tokens=3333)
    warm_ms = (perf_counter() - started) * 1000
    template = (Path(__file__).resolve().parents[1] / "backend/prompts/worker_chat_system_prompt.txt").read_text(encoding="utf-8-sig")
    prefix = old.split("[BioLab Project Context]", 1)[0]
    tail = "[BioLab Project Context]" + template.split("[BioLab Project Context]", 1)[1]
    new = (prefix + Template(tail).substitute(project_data_mount="/workspace/project_data",
            project_awareness_text=pack["text"], selected_script_block="")).strip()
    return {"estimate_method": "characters_divided_by_4_not_provider_usage",
        "main_system_before": estimate(old), "main_system_after": estimate(new),
        "main_system_reduction_percent": round(100 * (1 - estimate(new) / estimate(old)), 1),
        "selected_full_plan_preserved": bool(selected and (pack.get("focus") or {}).get("plan") == selected.get("plan")),
        "observer": pack["accounting"], "omitted": pack["omitted"],
        "catalog_tasks": [r["task_no"] for r in pack["task_directory"]],
        "cold_read_ms": round(cold_ms, 1), "warm_read_ms": round(warm_ms, 1),
        "note": "Main system only. No tool schemas/protocol, history, tool receipts or transport reminder included in this static comparison; live request accounting includes them."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("snapshot")
    args = parser.parse_args()
    print(json.dumps(compare(str(Path(args.project).resolve()), args.snapshot), ensure_ascii=False, indent=2))
