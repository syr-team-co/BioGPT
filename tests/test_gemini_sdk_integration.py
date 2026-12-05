"""Use the installed SDK, not the legacy suite's process-wide OpenAI stub."""
import os
from pathlib import Path
import subprocess
import sys


def test_gemini_real_sdk_boundary(tmp_path):
    root = Path(__file__).resolve().parents[1]
    environment = {**os.environ, 'SYRBIO_SETTINGS_PATH':str(tmp_path / 'settings.json'),
                   'SYRBIO_SECRETS_PATH':str(tmp_path / 'secrets.json')}
    # Importing the real SDK before pytest prevents conftest from substituting
    # DummyOpenAI. All HTTP goes through MockTransport; no real credentials or
    # provider requests are used. Other suites keep their existing test stubs.
    code = ('import sys; sys.path.insert(0, "tests"); import openai, pytest; '
            'raise SystemExit(pytest.main(["tests/fixtures/gemini_sdk_checks.py", "-q"]))')
    result = subprocess.run([sys.executable, '-c', code], cwd=root, env=environment,
                            capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
