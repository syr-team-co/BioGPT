from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from app_config import CONFIG
from backend.services.aichat.image_artifact_service import public_artifact_payload, register_image_artifacts
from backend.services.aichat.aichat_execution_service import (
    execute_generated_code,
    extract_code_and_answer,
    generate_direct_aichat_response_stream,
    summarize_execution_result,
)
from backend.services.aichat.aichat_history_service import format_history_for_prompt
from backend.services.aichat.aichat_intent_service import (
    normalize_target_file,
    resolve_default_file_context,
    resolve_target_file_context,
)
from backend.services.biolab.worker.agent_session_service import build_worker_context_layers
from backend.services.biolab.worker.worker_registry_service import get_worker_record
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.shared.user_settings_service import get_biolab_memory_settings

BASE_DIR = str(Path(__file__).resolve().parents[3])
FILES_DIR = os.path.abspath(os.path.join(BASE_DIR, "files"))
FILE_URL_PREFIX = (CONFIG.file_base_url or f"http://{CONFIG.backend_host}:{CONFIG.backend_port}/file/files/").rstrip("/") + "/"
VISUAL_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp", ".tiff", ".pdf"}


def _norm_path(path_value: str) -> str:
    value = str(path_value or "").replace("\\", "/")
    while "/./" in value:
        value = value.replace("/./", "/")
    return value


def _to_public_url(full_path: str) -> str:
    abs_files_root = _norm_path(os.path.abspath(FILES_DIR)).rstrip("/")
    abs_target = _norm_path(os.path.abspath(full_path))
    if not abs_target.startswith(abs_files_root + "/"):
        return ""
    rel_path = abs_target[len(abs_files_root) + 1 :]
    segments = [quote(part) for part in rel_path.split("/") if part]
    return FILE_URL_PREFIX + "/".join(segments)


def _collect_visual_outputs(directory: str) -> dict[str, float]:
    outputs: dict[str, float] = {}
    if not directory or not os.path.exists(directory):
        return outputs

    for root, _dirs, files in os.walk(directory):
        for file_name in files:
            ext = os.path.splitext(file_name)[1].lower()
            if ext not in VISUAL_EXTENSIONS:
                continue
            full_path = os.path.join(root, file_name)
            try:
                outputs[full_path] = os.path.getmtime(full_path)
            except OSError:
                continue
    return outputs


def _extract_target_file_from_direct_response(content: str, user_input: str, available_files: list[str]) -> str | None:
    text = str(content or "")
    marker = re.search(r"(?im)^\s*target\s*file\s*:\s*(?P<file>.+?)\s*$", text)
    candidates: list[str] = []
    if marker:
        candidates.append(marker.group("file").strip().strip("`'\".,;:"))
    lower_user_input = str(user_input or "").lower()
    lower_content = text.lower()
    for file_name in available_files or []:
        clean_name = str(file_name or "").strip()
        if not clean_name:
            continue
        clean_lower = clean_name.lower()
        if clean_lower in lower_user_input or clean_lower in lower_content:
            candidates.append(clean_name)
    for candidate in candidates:
        normalized, _corrected_msg = normalize_target_file(candidate, available_files)
        if normalized:
            return normalized
    return None


def _build_bound_worker_context_prompt(
    worker_meta: dict,
    *,
    project_path: str,
    llm_route: dict,
) -> str:
    if not isinstance(worker_meta, dict) or not worker_meta.get("worker_id"):
        return ""
    try:
        worker_id = int(worker_meta.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return ""

    worker_record = None
    try:
        worker_record = get_worker_record(worker_id)
    except Exception:
        worker_record = None

    worker_name = (
        str(getattr(worker_record, "worker_name", "") or "").strip()
        or str(worker_meta.get("worker_name") or "").strip()
        or "AI Chat Assistant"
    )
    worker_type = (
        str(getattr(worker_record, "worker_type", "") or "").strip()
        or str(worker_meta.get("worker_type") or "").strip()
        or "ai_chat_assistant"
    )
    persona_prompt = (
        str(getattr(worker_record, "persona_prompt", "") or "").strip()
        or str(worker_meta.get("persona_prompt") or "").strip()
    )
    provider_type = str(llm_route.get("provider_type") or "").strip() or "unknown"
    model = str(llm_route.get("model") or "").strip() or "unknown"
    context_layers = ""
    try:
        context_layers = build_worker_context_layers(worker_id, project_path=project_path)
    except Exception:
        context_layers = ""

    blocks = [
        "[Worker Identity]",
        f"Worker name: {worker_name}",
        f"Worker type: {worker_type}",
        f"Worker DB ID: {worker_id}",
        f"Current LLM route: model={model}; provider={provider_type}",
    ]
    if persona_prompt:
        blocks.extend(["", "[Worker Persona]", persona_prompt])
    if context_layers:
        blocks.extend(["", "[Context Layers]", context_layers])
    return "\n".join(blocks).strip()


def process_request_generator(
    chat_id: str | int,
    user_input: str,
    user_message_id: int,
    *,
    get_recent_messages_fn: Callable[..., dict],
    store_message_fn: Callable[..., int],
    get_default_file_path_fn: Callable[[str], str | None],
    worker_context: dict | None = None,
):
    def format_event(event_type, data):
        return json.dumps({"type": event_type, "data": data}) + "\n"

    def now_hms() -> str:
        return datetime.now().strftime("%H:%M:%S")

    process_steps: list[str] = []
    worker_meta = worker_context if isinstance(worker_context, dict) else {}

    def push_step(msg: str):
        step_msg = f"[{now_hms()}] {msg}"
        process_steps.append(step_msg)
        return format_event("log", step_msg)

    try:
        llm_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
    except Exception as e:
        yield format_event("error", f"AI Chat worker route unavailable: {e}")
        return
    if not llm_route.get("has_api_key"):
        yield format_event("error", "Worker provider is not configured with an API key")
        return
    client = llm_route.get("client")
    pi_model = str(llm_route.get("model") or CONFIG.openai_model_pi or "gpt-5-mini").strip() or "gpt-5-mini"
    memory_cfg = get_biolab_memory_settings()
    memory_global_cfg = memory_cfg.get("global_policy", {}) if isinstance(memory_cfg, dict) else {}
    aichat_short_cfg = memory_cfg.get("short_term", {}).get("aichat", {}) if isinstance(memory_cfg, dict) else {}
    aichat_memory_enabled = bool(memory_global_cfg.get("enable_memory_system", True)) and bool(
        aichat_short_cfg.get("enabled", True)
    )
    aichat_history_turns = max(0, int(aichat_short_cfg.get("max_history_turns", 10)))
    history_str = ""
    try:
        if worker_meta:
            worker_name = str(worker_meta.get("worker_name") or "AI Chat Assistant").strip()
            worker_id = worker_meta.get("worker_id")
            suffix = f" (#{worker_id})" if worker_id else ""
            yield push_step(f"0. Worker bound: {worker_name}{suffix}.")
        if aichat_memory_enabled and aichat_history_turns > 0:
            recent_data = get_recent_messages_fn(chat_id, limit=aichat_history_turns)
            all_msgs = recent_data.get("messages", [])
            history_msgs = [m for m in all_msgs if m["id"] != user_message_id]
            history_str = format_history_for_prompt(history_msgs)
            if history_str:
                yield push_step(f"0. Short-term memory loaded ({len(history_msgs)} turns).")
        else:
            yield push_step("0. Short-term memory disabled for AIChat.")
    except Exception as e:
        print(f"Memory Load Error: {e}")

    yield push_step("1. Request received. Preparing direct AI Chat turn...")

    default_file_path, available_files, files_context = resolve_default_file_context(get_default_file_path_fn)
    worker_context_prompt = _build_bound_worker_context_prompt(
        worker_meta,
        project_path=default_file_path,
        llm_route=llm_route,
    )
    if worker_context_prompt:
        yield push_step("2. BioLab worker context loaded for AI Chat.")
    yield push_step("2. Context loaded. Generating response directly with the worker model...")

    try:
        content = ""
        for delta in generate_direct_aichat_response_stream(
            client,
            model=pi_model,
            user_input=user_input,
            history_str=history_str,
            files_context=files_context,
            default_file_path=default_file_path,
            worker_context_prompt=worker_context_prompt,
        ):
            content += delta
            yield format_event("content", {"delta": delta})
    except Exception as e:
        err_msg = f"AI Chat response generation failed: {str(e)}"
        combined_res = "=== Process Log ===\n" + "\n".join(process_steps)
        store_message_fn(chat_id=chat_id, message_text=err_msg, sender_type="model", code_res=combined_res)
        yield format_event("error", err_msg)
        return

    code_text, language, ans_text = extract_code_and_answer(content)
    target_file = _extract_target_file_from_direct_response(content, user_input, available_files) if code_text else None
    target_file, corrected_msg = normalize_target_file(target_file, available_files)
    if corrected_msg:
        yield push_step(corrected_msg)

    if not code_text:
        yield push_step("3. Entering General Chat Mode.")
        combined_res = "=== Process Log ===\n" + "\n".join(process_steps)
        store_message_fn(chat_id=chat_id, message_text=content, sender_type="model", code_res=combined_res)
        yield format_event("result", {"text": content, "trace": process_steps, "worker": worker_meta or None})
        return

    if not target_file:
        yield push_step("3. Code response has no resolved target file; returning without execution.")
        combined_res = "=== Process Log ===\n" + "\n".join(process_steps)
        store_message_fn(chat_id=chat_id, message_text=content, sender_type="model", code_res=combined_res)
        yield format_event("result", {"text": content, "trace": process_steps, "worker": worker_meta or None})
        return

    yield push_step(f"3. Entering Analysis Mode. Target: {target_file}")
    file_context = resolve_target_file_context(target_file, default_file_path)
    real_path = file_context["real_path"]
    notes_str = file_context["notes_str"]
    if notes_str:
        yield push_step("5. Optional file notes found.")
    elif file_context["file_found"]:
        yield push_step("5. No file notes found; continuing with file path and live content.")
    else:
        yield push_step("5. File record missing in file index; continuing with resolved path.")

    target_output_dir = os.path.dirname(real_path).replace("\\", "/")

    if language == "python" and code_text:
        yield push_step("7. Executing Python Code in this chat runtime...")
    elif language == "R" and code_text:
        yield push_step("7. Executing R Code in this chat runtime...")

    before_visuals = _collect_visual_outputs(target_output_dir)
    final_code, exec_res, out_language = execute_generated_code(
        base_dir=BASE_DIR,
        code_text=code_text,
        language=language,
        real_path=real_path,
        target_output_dir=target_output_dir,
        chat_id=chat_id,
        worker_context=worker_meta or None,
        host_work_dir=default_file_path,
    )
    after_visuals = _collect_visual_outputs(target_output_dir)

    # Prefer outputs newly created in this run; fallback to most recent files in target output dir.
    new_visual_paths: list[str] = []
    for path_str, mtime in sorted(after_visuals.items(), key=lambda item: item[1], reverse=True):
        old_mtime = before_visuals.get(path_str)
        if old_mtime is None or mtime > old_mtime:
            new_visual_paths.append(path_str)

    if not new_visual_paths:
        new_visual_paths = [path_str for path_str, _ in sorted(after_visuals.items(), key=lambda item: item[1], reverse=True)]

    image_urls: list[str] = []
    for path_str in new_visual_paths:
        public_url = _to_public_url(path_str)
        if public_url:
            image_urls.append(public_url)
        if len(image_urls) >= 12:
            break
    yield push_step(f"7.5. Collected {len(image_urls)} visual output(s).")

    yield push_step("7.6. AI Summarizing Execution Result...")

    try:
        summary_text = summarize_execution_result(
            client,
            model=pi_model,
            user_input=user_input,
            code_text=code_text,
            exec_res=exec_res,
        )
    except Exception as e:
        summary_text = f"Unable to generate a summary: {str(e)}"

    final_log = (
        "=== Analysis Process Log ===\n" + "\n".join(process_steps)
        + f"\n\n=== Execution Result ===\n{exec_res}"
        + f"\n\n=== Result Summary ===\n{summary_text}"
    )

    assistant_message_id = store_message_fn(
        chat_id=chat_id,
        message_text=ans_text,
        sender_type="model",
        language=out_language,
        code=final_code,
        code_res=final_log,
    )
    image_artifacts = [
        item
        for item in (
            public_artifact_payload(row)
            for row in register_image_artifacts(
                chat_id=chat_id,
                image_paths=image_urls,
                source_message_id=assistant_message_id,
                prompt=user_input,
                generated_code=final_code,
                execution_log=final_log,
                working_dir=default_file_path,
                figure_summary=summary_text,
                expression=summary_text,
            )
        )
        if item
    ]
    yield format_event(
        "result",
        {
            "text": ans_text,
            "code": final_code,
            "code_exec_res": exec_res,
            "summary": summary_text,
            "trace": process_steps,
            "images": image_urls,
            "image_artifacts": image_artifacts,
            "worker": worker_meta or None,
        },
    )
