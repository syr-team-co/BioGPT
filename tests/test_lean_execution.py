"""Lean intake/projection only: synthetic inputs, no live project or provider."""
from types import SimpleNamespace

import pytest

from backend.services.runtime.lean_execution import build_lean_plan
from backend.services.biolab.worker import agent_session_service as prompts
from backend.services.biolab.worker import worker_agent_loop_service as loop


@pytest.fixture
def lean_enabled(monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")


def draft(**overrides):
    return build_lean_plan(**{
        "title": "Analyze supplied data", "source_request": "Keep all samples; estimate the mean.",
        "inputs": ["raw/data.csv"], "expected_outputs": ["deliverables/result.json"], **overrides,
    })


def test_explicit_intake_does_not_invent_or_truncate_requirements(lean_enabled):
    original = "Keep all samples.\n" + "x" * 10000
    result = draft(source_request=original)
    assert result["execution_semantics"]["requirements"] == []
    assert result["execution_semantics"]["assumptions"] == []
    assert result["evidence_sources"] == []
    assert "instruction" not in result  # Current Task Unit layout.
    assert "execution_profile_version" not in result  # Chosen at confirmation, not by model.
    assert result["inputs"] == ["raw/data.csv"]


@pytest.mark.parametrize("kwargs", [
    {"inputs": []}, {"inputs": ["../secret.csv"]}, {"inputs": "raw/data.csv"},
    {"expected_outputs": []}, {"expected_outputs": [None]}, {"expected_outputs": [123]},
    {"expected_outputs": ["../result.json"]},
    {"expected_outputs": ["/workspace/project_data/report.md"]},
    {"source_request": ""}, {"source_request": "bad\x00request"},
    {"source_request": "x" * 200001}, {"title": ""},
])
def test_lean_intake_rejects_implicit_or_unsafe_scope(lean_enabled, kwargs):
    with pytest.raises(ValueError):
        draft(**kwargs)


def test_new_lean_intake_is_off_by_default(monkeypatch):
    monkeypatch.delenv("BIOGPT_LEAN_EXECUTION", raising=False)
    with pytest.raises(ValueError):
        draft()


def test_lean_prompt_keeps_same_specialist_configuration_and_environment(monkeypatch):
    monkeypatch.setattr(prompts, "load_agent_session_summary", lambda *a, **kw: "saved Run progress")
    monkeypatch.setattr(prompts, "_agent_context_layers", lambda *a, **kw: "SOUL persona\nTOOLS Python=/own/env/bin/python\nMEMORY fact\nSkills catalog")
    worker = SimpleNamespace(name="Robin", worker_type="analysis")
    options = dict(worker_id=1, mode="project-execution", project_path="/isolated", llm_model="same-model")
    standard = prompts.build_agent_session_system_prompt(worker, **options)
    lean = prompts.build_agent_session_system_prompt(worker, **options, execution_profile="lean-v1")
    for preserved in ("SOUL persona", "TOOLS Python=/own/env/bin/python", "MEMORY fact", "Skills catalog", "saved Run progress", "same-model"):
        assert preserved in standard and preserved in lean
    assert "Write only inside the authorized Run directory" in lean
    assert len(lean) < len(standard)
    # Management and historical consumers retain their default behavior.
    manage = prompts.build_agent_session_system_prompt(worker, worker_id=1, execution_profile="lean-v1")
    assert "This is a Specialist management session" in manage


def test_lean_skips_unsolicited_map_scan_not_tool_or_run_history(monkeypatch):
    from backend.services.mapcore import binding
    calls = []
    monkeypatch.setattr(loop, "build_agent_session_system_prompt", lambda *a, **kw: "same configuration")
    monkeypatch.setattr(loop, "load_agent_session_messages", lambda *a, **kw: [{"role": "assistant", "content": "previous verified result"}])
    monkeypatch.setattr(loop, "build_model_user_content", lambda **kw: kw["text"])
    monkeypatch.setattr(binding, "resolve", lambda *a: SimpleNamespace(project_id="p", store=SimpleNamespace(lowres=lambda *a, **kw: calls.append(True) or {"recorded": True})))
    args = (None, 1, "mapcore--r", "project-execution", "/isolated", "original request and write boundary")
    lean = loop._build_messages(*args, transport="native", task_completion_enabled=True, execution_profile="lean-v1")
    assert calls == []
    assert "previous verified result" in str(lean)
    assert "finish_task" in lean[0]["content"]
    assert "query_project_map" in lean[0]["content"]  # Discovery remains available on demand.
    assert "original request and write boundary" in str(lean)
    standard = loop._build_messages(*args, transport="native", task_completion_enabled=True)
    assert len(calls) == 1
    assert "Project Map LowRes" in standard[0]["content"]
