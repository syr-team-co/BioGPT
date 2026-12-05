from __future__ import annotations

import json
from types import SimpleNamespace

from backend.services.aichat import aichat_orchestrator_service as orchestrator


def _stream_chunk(text: str):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=text),
            )
        ]
    )


class _FakeCompletions:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


class _FakeClient:
    def __init__(self, response):
        self.chat = SimpleNamespace(completions=_FakeCompletions(response))


def _events_from(generator):
    return [json.loads(line) for line in generator if line.strip()]


def test_worker_context_layers_include_full_worker_markdown_set(tmp_path, monkeypatch):
    worker_id = 240
    worker_dir = tmp_path / "instance" / "biolab_registry" / "workers" / str(worker_id)
    worker_dir.mkdir(parents=True)
    for name in ("AGENTS.md", "SOUL.md", "TOOLS.md", "MEMORY.md", "USER.md", "IDENTITY.md"):
        (worker_dir / name).write_text(f"{name} content", encoding="utf-8")

    from backend.services.biolab.worker import agent_session_service

    monkeypatch.setattr(agent_session_service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "backend.services.biolab.worker.worker_skill_registry_service.build_worker_skill_usage_prompt",
        lambda **kwargs: "# Worker Skill Playbook\nskill content",
    )

    context = agent_session_service.build_worker_context_layers(worker_id, project_path=str(tmp_path))

    for name in ("AGENTS.md", "SOUL.md", "TOOLS.md", "MEMORY.md", "USER.md", "IDENTITY.md"):
        assert f"[Worker {name}]" in context
    assert "[Worker Skill Playbook]" in context


def test_process_request_generates_general_chat_without_intent_router(tmp_path, monkeypatch):
    client = _FakeClient([_stream_chunk("Hi there.")])
    stored: list[dict] = []

    monkeypatch.setattr(
        orchestrator,
        "resolve_openai_route",
        lambda *args, **kwargs: {"has_api_key": True, "client": client, "model": "worker-model"},
    )
    monkeypatch.setattr(orchestrator, "get_biolab_memory_settings", lambda: {"global_policy": {}, "short_term": {}})
    monkeypatch.setattr(
        orchestrator,
        "build_worker_context_layers",
        lambda worker_id, project_path="": "[Worker MEMORY.md]\nremember context",
    )

    events = _events_from(
        orchestrator.process_request_generator(
            7,
            "hi",
            1,
            get_recent_messages_fn=lambda *args, **kwargs: {"messages": []},
            store_message_fn=lambda **kwargs: stored.append(kwargs) or len(stored),
            get_default_file_path_fn=lambda _username: str(tmp_path),
            worker_context={"worker_id": 42, "worker_name": "AI Chat Assistant"},
        )
    )

    logs = [event["data"] for event in events if event["type"] == "log"]
    assert any("Preparing direct AI Chat turn" in item for item in logs)
    assert not any("Initializing AI router" in item for item in logs)
    assert not any("Analyzing User Intent" in item for item in logs)
    assert stored[-1]["message_text"] == "Hi there."
    assert client.chat.completions.calls[0]["stream"] is True
    system_prompt = client.chat.completions.calls[0]["messages"][0]["content"]
    assert "[BioLab Worker Context]" in system_prompt
    assert "Worker DB ID: 42" in system_prompt
    assert "[Worker MEMORY.md]" in system_prompt


def test_process_request_executes_direct_analysis_response(tmp_path, monkeypatch):
    data_file = tmp_path / "data.csv"
    data_file.write_text("x\n1\n", encoding="utf-8")
    response = "Target File: data.csv\nI'll inspect it.\n```python\nprint('ok')\n```"
    client = _FakeClient([_stream_chunk(response)])
    stored: list[dict] = []
    captured_exec: dict = {}

    monkeypatch.setattr(
        orchestrator,
        "resolve_openai_route",
        lambda *args, **kwargs: {"has_api_key": True, "client": client, "model": "worker-model"},
    )
    monkeypatch.setattr(orchestrator, "get_biolab_memory_settings", lambda: {"global_policy": {}, "short_term": {}})
    monkeypatch.setattr(orchestrator, "summarize_execution_result", lambda *args, **kwargs: "Summary: ok")
    monkeypatch.setattr(orchestrator, "register_image_artifacts", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        orchestrator,
        "execute_generated_code",
        lambda **kwargs: captured_exec.update(kwargs) or ("final code", "exec ok", kwargs["language"]),
    )

    events = _events_from(
        orchestrator.process_request_generator(
            7,
            "分析 data.csv",
            1,
            get_recent_messages_fn=lambda *args, **kwargs: {"messages": []},
            store_message_fn=lambda **kwargs: stored.append(kwargs) or len(stored),
            get_default_file_path_fn=lambda _username: str(tmp_path),
            worker_context={"worker_id": 42, "worker_name": "AI Chat Assistant"},
        )
    )

    logs = [event["data"] for event in events if event["type"] == "log"]
    assert any("Entering Analysis Mode. Target: data.csv" in item for item in logs)
    assert captured_exec["language"] == "python"
    assert captured_exec["real_path"].endswith("data.csv")
    assert stored[-1]["code"] == "final code"
    assert stored[-1]["code_res"].startswith("=== Analysis Process Log ===")


def test_process_request_does_not_execute_code_without_target_file(tmp_path, monkeypatch):
    response = "Here is an example:\n```python\nprint('hello')\n```"
    client = _FakeClient([_stream_chunk(response)])
    stored: list[dict] = []

    monkeypatch.setattr(
        orchestrator,
        "resolve_openai_route",
        lambda *args, **kwargs: {"has_api_key": True, "client": client, "model": "worker-model"},
    )
    monkeypatch.setattr(orchestrator, "get_biolab_memory_settings", lambda: {"global_policy": {}, "short_term": {}})
    monkeypatch.setattr(
        orchestrator,
        "execute_generated_code",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("code without target file should not execute")),
    )

    events = _events_from(
        orchestrator.process_request_generator(
            7,
            "show me a python hello world",
            1,
            get_recent_messages_fn=lambda *args, **kwargs: {"messages": []},
            store_message_fn=lambda **kwargs: stored.append(kwargs) or len(stored),
            get_default_file_path_fn=lambda _username: str(tmp_path),
            worker_context={"worker_id": 42, "worker_name": "AI Chat Assistant"},
        )
    )

    logs = [event["data"] for event in events if event["type"] == "log"]
    assert any("returning without execution" in item for item in logs)
    assert stored[-1]["message_text"] == response
    assert "code" not in stored[-1]
