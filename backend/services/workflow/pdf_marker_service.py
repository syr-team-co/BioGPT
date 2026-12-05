from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections import deque
from typing import Iterator, Optional


def path_win_to_wsl(win_path: str) -> str:
    if ":" in win_path:
        drive, rest = win_path.split(":", 1)
        cleaned_rest = rest.replace("\\", "/")
        return f"/mnt/{drive.lower()}{cleaned_rest}"
    return win_path


def resolve_marker_command(configured_marker_cmd: str) -> Optional[str]:
    configured = (configured_marker_cmd or "").strip()
    if configured and os.path.isabs(configured):
        if os.path.exists(configured):
            return configured
        fallback = shutil.which(os.path.basename(configured))
        return fallback
    if configured:
        found = shutil.which(configured)
        if found:
            return found
    return shutil.which("marker_single")


def read_python_version_from_shebang(executable: str) -> Optional[tuple[int, int, int]]:
    try:
        with open(executable, "r", encoding="utf-8", errors="ignore") as script:
            first_line = script.readline().strip()
    except OSError:
        return None

    if not first_line.startswith("#!"):
        return None

    shebang = first_line[2:].strip()
    if not shebang:
        return None

    try:
        parts = shlex.split(shebang)
    except ValueError:
        return None
    if not parts:
        return None

    interpreter = parts[0]
    if os.path.basename(interpreter) == "env":
        if len(parts) < 2:
            return None
        interpreter = shutil.which(parts[1]) or parts[1]

    if not interpreter:
        return None

    try:
        proc = subprocess.run(
            [interpreter, "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except Exception:
        return None

    if proc.returncode != 0:
        return None

    match = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?\s*$", proc.stdout.strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def build_marker_runtime_error(marker_cmd: str, output_tail: str) -> Optional[str]:
    is_surya_py39_typing_error = (
        "surya/schema.py" in output_tail
        and "unsupported operand type(s) for |: '_GenericAlias' and 'NoneType'" in output_tail
    )
    if not is_surya_py39_typing_error:
        return None
    return (
        "Marker runtime compatibility error: installed marker/surya requires Python 3.10+, "
        f"but MARKER_CMD resolved to {marker_cmd}. "
        "Use a Python 3.10+ environment for marker and set MARKER_CMD to that env's marker_single."
    )


def run_marker_stream(
    pdf_path_win: str,
    *,
    marker_cmd: str,
    marker_output_base_wsl: str,
) -> Iterator[dict]:
    pdf_path_wsl = path_win_to_wsl(pdf_path_win)
    file_name = os.path.splitext(os.path.basename(pdf_path_win))[0]
    output_dir_wsl = marker_output_base_wsl
    resolved_marker_cmd = resolve_marker_command(marker_cmd)

    if not resolved_marker_cmd:
        yield {
            "type": "error",
            "data": (
                "Marker executable not found. "
                "Install marker and/or set MARKER_CMD (e.g. MARKER_CMD=marker_single). "
                f"Current MARKER_CMD={marker_cmd!r}"
            ),
        }
        return

    yield {"type": "log", "data": f"[WSL] Starting Marker for: {pdf_path_wsl}"}
    marker_runtime_py = read_python_version_from_shebang(resolved_marker_cmd)
    if marker_runtime_py:
        marker_runtime_text = f"{marker_runtime_py[0]}.{marker_runtime_py[1]}.{marker_runtime_py[2]}"
        yield {"type": "log", "data": f"[WSL] Marker runtime python: {marker_runtime_text}"}
        if marker_runtime_py < (3, 10, 0):
            yield {
                "type": "log",
                "data": "[WARN] Marker runtime is Python <3.10; current marker/surya versions may fail.",
            }

    command = [
        "stdbuf",
        "-oL",
        resolved_marker_cmd,
        pdf_path_wsl,
        "--output_dir",
        output_dir_wsl,
    ]
    yield {"type": "log", "data": f"[WSL] Command: {' '.join(command)}"}

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
        )

        tail_lines = deque(maxlen=80)
        assert process.stdout is not None
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            tail_lines.append(line)
            if "%|" in line or "it/s" in line:
                yield {"type": "progress", "data": line}
            else:
                yield {"type": "log", "data": line}

        process.wait()

        if process.returncode == 0:
            yield {"type": "log", "data": "Marker conversion finished."}
            expected_md_dir = os.path.join(output_dir_wsl, file_name).replace("\\", "/")
            expected_md_file = os.path.join(expected_md_dir, f"{file_name}.md").replace("\\", "/")
            yield {"type": "result_path", "data": expected_md_file}
            return

        output_tail = "\n".join(tail_lines)
        compatibility_error = build_marker_runtime_error(resolved_marker_cmd, output_tail)
        if compatibility_error:
            yield {"type": "error", "data": compatibility_error}
            return
        yield {"type": "error", "data": f"Marker failed with code {process.returncode}"}

    except Exception as e:
        yield {"type": "error", "data": str(e)}
