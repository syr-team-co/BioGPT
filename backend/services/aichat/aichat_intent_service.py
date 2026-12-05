from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from backend.services.files.file_meta_registry_service import get_file_bundle_by_path

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
FILES_ROOT = os.path.join(PROJECT_ROOT, "files")


def _is_windows_abs_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.match(r"^[a-zA-Z]:[\\/]", text))


def _windows_to_wsl_path(path: str) -> str:
    text = str(path or "").strip()
    match = re.match(r"^([a-zA-Z]):[\\/](.*)$", text)
    if not match:
        return text
    drive, rest = match.groups()
    rest_wsl = rest.replace("\\", "/")
    return f"/mnt/{drive.lower()}/{rest_wsl}"


def resolve_default_file_context(get_default_file_path_fn: Callable[[str], str | None]):
    default_file_path = get_default_file_path_fn("user1") or FILES_ROOT
    if default_file_path and not os.path.isabs(default_file_path) and not _is_windows_abs_path(default_file_path):
        default_file_path = os.path.abspath(os.path.join(PROJECT_ROOT, default_file_path))
    if default_file_path and not os.path.exists(default_file_path):
        if default_file_path.startswith("/mnt/"):
            match = re.match(r"/mnt/([a-zA-Z])/(.*)", default_file_path)
            if match:
                drive, rest = match.groups()
                win_path = f"{drive.upper()}:/{rest}"
                if os.path.exists(win_path):
                    default_file_path = win_path
        elif _is_windows_abs_path(default_file_path):
            wsl_path = _windows_to_wsl_path(default_file_path)
            if os.path.exists(wsl_path):
                default_file_path = wsl_path

    available_files = []
    if os.path.exists(default_file_path):
        available_files = [f for f in os.listdir(default_file_path) if not f.startswith(".")]

    files_context = ", ".join(available_files) if available_files else "No files in directory"
    return default_file_path, available_files, files_context


ANALYSIS_KEYWORDS = (
    "analyze",
    "analysis",
    "plot",
    "chart",
    "graph",
    "visualize",
    "统计",
    "分析",
    "画图",
    "绘图",
    "可视化",
    "处理",
    "计算",
)


def infer_intent_without_llm(user_input: str, available_files: list[str]) -> dict:
    text = str(user_input or "").strip()
    lower_text = text.lower()
    target_file = None
    for file_name in available_files or []:
        clean_name = str(file_name or "").strip()
        if clean_name and clean_name.lower() in lower_text:
            target_file = clean_name
            break
    looks_like_analysis = any(keyword.lower() in lower_text for keyword in ANALYSIS_KEYWORDS)
    if not looks_like_analysis:
        data_exts = (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".rds", ".h5ad", ".h5", ".loom", ".mtx")
        looks_like_analysis = any(ext in lower_text for ext in data_exts)
    if looks_like_analysis and target_file is None and len(available_files or []) == 1:
        target_file = available_files[0]
    return {"intent": "analysis" if looks_like_analysis else "chat", "target_file": target_file}


def detect_intent_with_llm(client, user_input: str, history_str: str, files_context: str, model: str):
    router_prompt = f"""
        You are the "Router AI" for a Data Analysis Agent.
        Your job is to classify the user's intent and identify any target files.

        [Context Info]
        - Available Files in Dir: {files_context}
        - Recent Conversation History:
        {history_str}

        [User Input]
        "{user_input}"

        [Task]
        1. Analyze if the user wants to perform data analysis, plotting, coding, or file processing.
           - If YES -> intent: "analysis"
           - If NO (Casual chat, greeting, general knowledge) -> intent: "chat"
        2. Identify the TARGET FILE.
           - If user explicitly mentions a file, use it.
           - If user implies a file (e.g., "plot the graph", "process it"), INFER it from the Conversation History.
           - If no file is involved, target_file: null.

        [Output Format]
        Return ONLY a JSON object: {{"intent": "analysis" | "chat", "target_file": "filename.csv" | null}}
        """
    request_kwargs = {
        "model": model,
        "messages": [{"role": "user", "content": router_prompt}],
        "temperature": 1,
        "response_format": {"type": "json_object"},
    }
    if client.__class__.__name__ == "CodexOAuthChatClient":
        request_kwargs["timeout"] = (5, 10)
        request_kwargs["max_retries"] = 1
    else:
        request_kwargs["timeout"] = 15
    router_resp = client.chat.completions.create(**request_kwargs)
    return router_resp.choices[0].message.content


def normalize_target_file(target_file: str | None, available_files: list[str]):
    if not target_file:
        return target_file, None
    if target_file in available_files:
        return target_file, None

    candidates = [f for f in available_files if target_file in f]
    if candidates:
        corrected = candidates[0]
        step_msg = f"2.1 Auto-corrected filename: {target_file} -> {corrected}"
        return corrected, step_msg

    return target_file, None


def resolve_target_file_context(target_file: str, default_file_path: str):
    full_path = os.path.join(default_file_path, target_file)
    real_path = os.path.abspath(_windows_to_wsl_path(full_path)).replace("\\", "/")
    notes_str = ""
    file_found = False

    try:
        bundle = get_file_bundle_by_path(full_path, auto_register=False)
        if not bundle.get("file") and real_path != full_path:
            bundle = get_file_bundle_by_path(real_path, auto_register=False)
        if bundle.get("file"):
            file_found = True
            notes = bundle.get("file_notes")
            if isinstance(notes, dict) and notes.get("payload_char"):
                notes_str = str(notes.get("payload_char") or "")
    except Exception as e:
        print(f"File notes check error: {e}")

    return {
        "full_path": full_path,
        "real_path": real_path,
        "notes_str": notes_str,
        "file_found": file_found,
    }


# Backward-compatible import name for older callers.
resolve_target_metadata = resolve_target_file_context
