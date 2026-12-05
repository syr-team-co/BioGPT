from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable
from typing import Any

from backend.services.aichat.aichat_runtime_service import host_to_runtime_path, run_script_in_session


def _completion_choice_text(completion: Any) -> str:
    try:
        choices = getattr(completion, "choices", None)
        if choices is None and isinstance(completion, dict):
            choices = completion.get("choices")
        if not choices:
            return ""
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message") or {}
            delta = first.get("delta") or {}
            content = message.get("content") or delta.get("content")
            return str(content or "")
        message = getattr(first, "message", None)
        if message is not None:
            content = getattr(message, "content", None)
            if content is not None:
                return str(content or "")
        delta = getattr(first, "delta", None)
        if delta is not None:
            content = getattr(delta, "content", None)
            if content is not None:
                return str(content or "")
    except Exception:
        return ""
    return ""


def _iter_completion_text(completion: Any):
    if completion is None:
        return
    if isinstance(completion, (str, bytes)):
        yield completion.decode("utf-8", errors="replace") if isinstance(completion, bytes) else completion
        return
    if isinstance(completion, dict) or not isinstance(completion, Iterable):
        text = _completion_choice_text(completion)
        if text:
            yield text
        return
    for chunk in completion:
        delta = _completion_choice_text(chunk)
        if delta:
            yield delta


def _completion_text(completion: Any) -> str:
    return "".join(_iter_completion_text(completion))


def generate_general_chat_response(
    client,
    *,
    model: str,
    user_input: str,
    history_str: str,
    default_file_path: str,
    files_context: str,
    user_intent: str,
) -> str:
    sys_prompt = f"""You are BioGPT, an intelligent assistant.
            Current Dir: {default_file_path}. Files: {files_context}.

            [Recent Conversation History]
            {history_str}

            User's intent is classified as: {user_intent}.
            If they asked for analysis but no file is specified, guide them to upload or select a file.

            The user does not know how to do this. Do not instruct the user on what they should do; instead, state internally how you will modify or resolve the issue in the next step.
            """
    gen_resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_input}],
        temperature=1,
    )
    return _completion_text(gen_resp)


def generate_general_chat_response_stream(
    client,
    *,
    model: str,
    user_input: str,
    history_str: str,
    default_file_path: str,
    files_context: str,
    user_intent: str,
):
    sys_prompt = f"""You are BioGPT, an intelligent assistant.
            Current Dir: {default_file_path}. Files: {files_context}.

            [Recent Conversation History]
            {history_str}

            User's intent is classified as: {user_intent}.
            If they asked for analysis but no file is specified, guide them to upload or select a file.

            The user does not know how to do this. Do not instruct the user on what they should do; instead, state internally how you will modify or resolve the issue in the next step.
            """
    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_input}],
        temperature=1,
        stream=True,
    )
    yield from _iter_completion_text(stream)


def generate_analysis_content(
    client,
    *,
    model: str,
    user_input: str,
    history_str: str,
    real_path: str,
    target_output_dir: str,
    notes_str: str = "",
) -> str:
    sys_prompt = f"""
You are a Python and R Data Analyst(BioGPT).
        Python and R execution happens inside the current AI Chat temporary runtime session.
        Dependencies installed by the code are for this chat session only and are not saved to a worker image.

        Task:
        1. First, briefly explain your analysis plan or data insights in natural language.
        2. Then, produce the required code based on the target file, optional file notes, and the user’s request.

        Target File: {real_path}
        Output Dir: {target_output_dir}
        Optional File Notes: {notes_str or "(none provided)"}

        [Recent Conversation History]
        {history_str}
        Rules:
        1. Write python or R code to solve: "{user_input}"
        2. SAVE plots to the output directory using the variable `output_dir` (already set).
        3. If loading a .rds file in R, use readRDS(file_path).
        4. Python code MUST be wrapped in ```python ... ```; R code MUST be wrapped in ```R ... ```
        5. Do NOT call setwd() anywhere in R code. Use absolute paths via `output_dir` and `file_path` variables.
        6. Do NOT redefine `file_path` or `output_dir` variables — they are already injected at the top of the script.
        """

    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": sys_prompt}],
        temperature=1,
    )
    return _completion_text(resp)


def generate_analysis_content_stream(
    client,
    *,
    model: str,
    user_input: str,
    history_str: str,
    real_path: str,
    target_output_dir: str,
    notes_str: str = "",
):
    sys_prompt = f"""
You are a Python and R Data Analyst(BioGPT).
        Python and R execution happens inside the current AI Chat temporary runtime session.
        Dependencies installed by the code are for this chat session only and are not saved to a worker image.

        Task:
        1. First, briefly explain your analysis plan or data insights in natural language.
        2. Then, produce the required code based on the target file, optional file notes, and the user's request.

        Target File: {real_path}
        Output Dir: {target_output_dir}
        Optional File Notes: {notes_str or "(none provided)"}

        [Recent Conversation History]
        {history_str}
        Rules:
        1. Write python or R code to solve: "{user_input}"
        2. SAVE plots to the output directory using the variable `output_dir` (already set).
        3. If loading a .rds file in R, use readRDS(file_path).
        4. Python code MUST be wrapped in ```python ... ```; R code MUST be wrapped in ```R ... ```
        5. Do NOT call setwd() anywhere in R code. Use absolute paths via `output_dir` and `file_path` variables.
        6. Do NOT redefine `file_path` or `output_dir` variables — they are already injected at the top of the script.
        """

    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": sys_prompt}],
        temperature=1,
        stream=True,
    )
    yield from _iter_completion_text(stream)


def generate_direct_aichat_response_stream(
    client,
    *,
    model: str,
    user_input: str,
    history_str: str,
    default_file_path: str,
    files_context: str,
    worker_context_prompt: str = "",
):
    worker_context_block = str(worker_context_prompt or "").strip()
    worker_context_section = (
        f"\n[BioLab Worker Context]\n{worker_context_block}\n"
        if worker_context_block
        else ""
    )
    sys_prompt = f"""
You are AI Chat Assistant, a BioGPT workspace assistant.
{worker_context_section}
You are operating as the bound BioLab Worker in the AI Chat surface. Use the worker identity,
memory, tools notes, and skill playbook above when available. Do not claim that you used
agent tools or inspected the runtime unless this turn contains actual execution results.

Current directory: {default_file_path}
Available files: {files_context}

[Recent Conversation History]
{history_str}

Decide the next action inside this single response:

1. If the user is casually chatting or asking a general question, answer directly.
2. If the user wants file/data analysis, plotting, coding, or file processing and a target file is clear, first write:
   Target File: <exact file name from Available files>
   Then briefly explain the plan and include one executable Python or R code block.
3. If analysis is requested but no target file is clear, ask one concise clarification question and do not write code.

Code rules for analysis responses:
- Python code MUST be wrapped in ```python ... ```.
- R code MUST be wrapped in ```R ... ```.
- Use the already injected variables `file_path` and `output_dir`; do not redefine them.
- Save plots or generated files under `output_dir`.
- Do not call setwd() in R.
- Dependencies installed by code are only for this AI Chat temporary session and are not saved to a worker image.
"""
    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_input}],
        temperature=1,
        stream=True,
    )
    yield from _iter_completion_text(stream)


def extract_code_and_answer(content: str):
    code_pattern = r"```(?P<lang>python|py|R|r)?\s*\n(?P<code>.*?)\s*```"
    matches = re.findall(code_pattern, content, re.DOTALL | re.IGNORECASE)

    code_text = ""
    language = "text"
    if matches:
        last_match = matches[-1]
        raw_lang = last_match[0].lower() if last_match[0] else "python"
        code_text = last_match[1].strip()
        language = "R" if raw_lang in ["r", "rscript"] else "python"

    ans_text = re.sub(code_pattern, "", content, flags=re.DOTALL).strip()
    return code_text, language, ans_text


def _write_generated_script(base_dir: str, filename: str, final_code: str) -> str:
    code_dir = os.path.join(base_dir, "code")
    os.makedirs(code_dir, exist_ok=True)
    script_path = os.path.join(code_dir, filename)
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(final_code)
    return script_path


def _subprocess_output(run_result: subprocess.CompletedProcess[str]) -> str:
    if run_result.returncode == 0:
        return run_result.stdout
    return run_result.stdout + "\nError:\n" + run_result.stderr


def _python_header(*, file_path: str, output_dir: str) -> str:
    return f"""
import os
import pandas as pd
import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np
file_path = r"{file_path}"
output_dir = r"{output_dir}"
if not os.path.exists(output_dir): os.makedirs(output_dir, exist_ok=True)
"""


def _r_header(*, file_path: str, output_dir: str) -> str:
    return f"""
# R Environment Setup
dir.create("{output_dir}", showWarnings = FALSE)
setwd("{output_dir}")
file_path <- "{file_path}"
output_dir <- "{output_dir}"
# User Code Starts Below
"""


def _run_local_script(script_path: str, language: str, *, cwd: str) -> str:
    try:
        if language == "R":
            run_result = subprocess.run(
                ["Rscript", script_path],
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=1000,
                errors="ignore",
            )
        else:
            run_result = subprocess.run(
                [sys.executable, script_path],
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=1060,
            )
        return _subprocess_output(run_result)
    except FileNotFoundError:
        if language == "R":
            return "ERROR: Rscript command not found. Please ensure R is installed and 'Rscript' is in your system PATH."
        return "ERROR: Python command not found."
    except Exception as e:
        return str(e)


def execute_generated_code(
    *,
    base_dir: str,
    code_text: str,
    language: str,
    real_path: str,
    target_output_dir: str,
    chat_id: str | int | None = None,
    worker_context: dict | None = None,
    host_work_dir: str | None = None,
):
    final_code = ""
    exec_res = ""
    out_language = language
    runtime_enabled = chat_id is not None and bool(str(host_work_dir or "").strip())

    if language == "python" and code_text:
        code_text = re.sub(r"(^\s*file_path\s*=.*)", r"# \1", code_text, flags=re.MULTILINE)
        code_text = re.sub(r"(^\s*output_dir\s*=.*)", r"# \1", code_text, flags=re.MULTILINE)
        host_final_code = _python_header(file_path=real_path, output_dir=target_output_dir) + "\n\n" + code_text
        final_code = host_final_code
        script_base_dir = target_output_dir if os.path.isdir(target_output_dir) else base_dir
        script_path = _write_generated_script(script_base_dir, f"script_{int(time.time())}.py", final_code)

        if runtime_enabled:
            runtime_final_code = _python_header(
                file_path=host_to_runtime_path(str(host_work_dir), real_path),
                output_dir=host_to_runtime_path(str(host_work_dir), target_output_dir),
            ) + "\n\n" + code_text
            final_code = runtime_final_code
            script_path = _write_generated_script(script_base_dir, os.path.basename(script_path), final_code)
            result = run_script_in_session(
                chat_id=chat_id,
                worker_context=worker_context,
                host_work_dir=str(host_work_dir),
                script_path=script_path,
                language="python",
            )
            if result.get("runtime") == "chat_session":
                exec_res = str(result.get("output") or "")
            else:
                final_code = host_final_code
                script_path = _write_generated_script(script_base_dir, os.path.basename(script_path), final_code)
                exec_res = "AI Chat runtime unavailable; fell back to local execution.\n" + _run_local_script(
                    script_path,
                    "python",
                    cwd=base_dir,
                )
        else:
            exec_res = _run_local_script(script_path, "python", cwd=base_dir)
    elif language == "R" and code_text:
        r_real_path = real_path.replace("\\", "/")
        r_output_dir = target_output_dir.replace("\\", "/")
        code_text = re.sub(r"(^\s*file_path\s*=.*)", r"# \1", code_text, flags=re.MULTILINE)
        code_text = re.sub(r"(^\s*output_dir\s*=.*)", r"# \1", code_text, flags=re.MULTILINE)
        code_text = re.sub(r"(^\s*setwd\s*\(.*?\))", r"# \1", code_text, flags=re.MULTILINE)
        host_final_code = _r_header(file_path=r_real_path, output_dir=r_output_dir) + "\n\n" + code_text
        final_code = host_final_code
        script_base_dir = target_output_dir if os.path.isdir(target_output_dir) else base_dir
        script_path = _write_generated_script(script_base_dir, f"script_{int(time.time())}.R", final_code)

        if runtime_enabled:
            runtime_real_path = host_to_runtime_path(str(host_work_dir), real_path).replace("\\", "/")
            runtime_output_dir = host_to_runtime_path(str(host_work_dir), target_output_dir).replace("\\", "/")
            runtime_final_code = _r_header(file_path=runtime_real_path, output_dir=runtime_output_dir) + "\n\n" + code_text
            final_code = runtime_final_code
            script_path = _write_generated_script(script_base_dir, os.path.basename(script_path), final_code)
            result = run_script_in_session(
                chat_id=chat_id,
                worker_context=worker_context,
                host_work_dir=str(host_work_dir),
                script_path=script_path,
                language="R",
            )
            if result.get("runtime") == "chat_session":
                exec_res = str(result.get("output") or "")
            else:
                final_code = host_final_code
                script_path = _write_generated_script(script_base_dir, os.path.basename(script_path), final_code)
                exec_res = "AI Chat runtime unavailable; fell back to local execution.\n" + _run_local_script(
                    script_path,
                    "R",
                    cwd=base_dir,
                )
            out_language = "R"
        else:
            exec_res = _run_local_script(script_path, "R", cwd=base_dir)
            out_language = "R"
    else:
        exec_res = "Execution Skipped (Only text response generated)."

    return final_code, exec_res, out_language


def summarize_execution_result(
    client,
    *,
    model: str,
    user_input: str,
    code_text: str,
    exec_res: str,
) -> str:
    exec_context = exec_res[:4000] + "...(truncated)" if len(exec_res) > 4000 else exec_res
    summary_prompt = f"""
        You are a Data Analysis Assistant.

        [User Request]
        "{user_input}"

        [Executed Code]
        {code_text}

        [Execution Output]
        {exec_context}

        Task:
        Based on the Execution Output, provide a concise summary or conclusion to answer the User Request in English unless the user explicitly requests another language.
        Must start with 'Summary：'.
        """

    sum_resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": summary_prompt}],
        temperature=1,
    )
    return _completion_text(sum_resp).strip()
