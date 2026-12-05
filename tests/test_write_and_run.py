import hashlib
import json
from types import SimpleNamespace as NS

import pytest

from backend.services.biolab.worker import worker_agent_loop_service as agent


def test_write_and_run_saves_script_then_runs_selected_interpreter_with_quoted_arguments(
    monkeypatch,
):
    calls = []
    ctx = NS(on_output=lambda _: None)
    monkeypatch.setattr(
        agent, "_tool_write_file", lambda c, a: (calls.append(("write", a["path"])) or (0, "saved"))
    )
    monkeypatch.setattr(
        agent,
        "_tool_run_shell",
        lambda c, a: (calls.append(("run", a)) or (0, "checked 3 samples")),
    )
    args = {
        "path": "outputs/task/scripts/test file.py",
        "content": "print(1)",
        "language": "python",
        "executable": "/opt/env/bin/python",
        "arguments": ["sample name", "$(touch unexpected)"],
        "environment_effect": "none",
    }
    code, result = agent._tool_write_and_run(ctx, args)
    payload = json.loads(result)
    assert code == 0 and [c[0] for c in calls] == ["write", "run"]
    assert (
        calls[1][1]["command"]
        == "/opt/env/bin/python 'outputs/task/scripts/test file.py' 'sample name' '$(touch unexpected)'"
    )
    assert payload["sha256"] == hashlib.sha256(args["content"].encode()).hexdigest()
    assert payload["execution"]["output"] == "checked 3 samples"


def test_write_failure_never_starts_execution_and_runtime_failure_keeps_saved_script(monkeypatch):
    ctx = NS(on_output=lambda _: None)
    args = {"path": "script.R", "content": 'stop("error")', "language": "r"}
    monkeypatch.setattr(agent, "_tool_write_file", lambda *_: (1, "protected input"))
    monkeypatch.setattr(
        agent, "_tool_run_shell", lambda *_: pytest.fail("no execution after rejected write")
    )
    assert agent._tool_write_and_run(ctx, args)[0] == 1
    assert not ctx.last_script_written
    monkeypatch.setattr(agent, "_tool_write_file", lambda *_: (0, "saved"))
    monkeypatch.setattr(agent, "_tool_run_shell", lambda *_: (1, "R script failed"))
    code, result = agent._tool_write_and_run(ctx, args)
    assert code == 1 and json.loads(result)["write"]["status"] == "completed"
    assert agent._tool_effects_for_context(ctx, "write_and_run", args, code)["workspace_changed"]
