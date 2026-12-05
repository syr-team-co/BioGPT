from pathlib import Path
import sys
import os
import shlex
import shutil
import subprocess
import re
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app_config import CONFIG


def _resolve_marker_command(configured: str) -> Optional[str]:
    configured = (configured or "").strip()
    candidates = []
    if configured:
        candidates.append(configured)
        candidates.append(os.path.basename(configured))
    candidates.extend(["marker_single", "marker"])

    for candidate in candidates:
        if not candidate:
            continue
        parts = shlex.split(candidate)
        if not parts:
            continue
        executable = parts[0]
        if os.path.isabs(executable):
            if os.path.exists(executable):
                return executable
            continue
        resolved = shutil.which(executable)
        if resolved:
            return resolved
    return None


def _marker_python_version(executable: str) -> Optional[tuple[int, int, int]]:
    try:
        with open(executable, "r", encoding="utf-8", errors="ignore") as script:
            first_line = script.readline().strip()
    except OSError:
        return None

    if not first_line.startswith("#!"):
        return None

    shebang = first_line[2:].strip()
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


def main() -> None:
    warnings = []
    if not CONFIG.openai_api_key:
        warnings.append("OPENAI_API_KEY is empty.")
    if not CONFIG.mysql_password:
        warnings.append("MYSQL_PASSWORD is empty.")
    if not CONFIG.openrouter_api_key:
        warnings.append("OPENROUTER_API_KEY is empty (pdf workflow AI disabled).")

    resolved_marker = _resolve_marker_command(CONFIG.marker_cmd)
    if not resolved_marker:
        warnings.append(
            f"MARKER_CMD not found: {CONFIG.marker_cmd!r} (set to marker_single or valid absolute path)."
        )
    else:
        marker_py = _marker_python_version(resolved_marker)
        if marker_py and marker_py < (3, 10, 0):
            warnings.append(
                "MARKER runtime python is <3.10; current marker/surya builds may fail. "
                "Use a Python 3.10+ marker environment."
            )

    print("Environment summary:")
    print(f"- APP_ENV: {CONFIG.app_env}")
    print(f"- BACKEND: {CONFIG.backend_host}:{CONFIG.backend_port}")
    print(f"- MYSQL: {CONFIG.mysql_user}@{CONFIG.mysql_host}:{CONFIG.mysql_port}/{CONFIG.mysql_database}")
    print(f"- REDIS: {CONFIG.redis_url}")
    print(f"- CORS origins: {len(CONFIG.cors_allowed_origins)} configured")
    print(f"- MARKER_CMD: {CONFIG.marker_cmd}")
    if resolved_marker:
        print(f"- MARKER resolved: {resolved_marker}")
        marker_py = _marker_python_version(resolved_marker)
        if marker_py:
            print(f"- MARKER python: {marker_py[0]}.{marker_py[1]}.{marker_py[2]}")

    if warnings:
        print("\nWarnings:")
        for item in warnings:
            print(f"- {item}")
    else:
        print("\nAll required keys look configured.")


if __name__ == "__main__":
    main()
