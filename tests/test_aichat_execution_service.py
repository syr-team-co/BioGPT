from __future__ import annotations

from types import SimpleNamespace

from backend.services.aichat import aichat_execution_service
from backend.services.aichat.aichat_execution_service import (
    execute_generated_code,
    generate_analysis_content_stream,
    generate_direct_aichat_response_stream,
    generate_general_chat_response,
    generate_general_chat_response_stream,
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


def _full_response(text: str):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text),
            )
        ]
    )


def _stream_chunk(text: str):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=text),
            )
        ]
    )


def test_general_chat_stream_accepts_full_simplenamespace_response():
    client = _FakeClient(_full_response("hello from codex adapter"))

    chunks = list(
        generate_general_chat_response_stream(
            client,
            model="worker-model",
            user_input="hi",
            history_str="",
            default_file_path="/tmp/project",
            files_context="",
            user_intent="chat",
        )
    )

    assert chunks == ["hello from codex adapter"]
    assert client.chat.completions.calls[0]["stream"] is True


def test_general_chat_stream_accepts_real_stream_chunks():
    client = _FakeClient([_stream_chunk("hel"), _stream_chunk("lo")])

    chunks = list(
        generate_general_chat_response_stream(
            client,
            model="worker-model",
            user_input="hi",
            history_str="",
            default_file_path="/tmp/project",
            files_context="",
            user_intent="chat",
        )
    )

    assert chunks == ["hel", "lo"]


def test_non_stream_completion_accepts_simplenamespace_response():
    client = _FakeClient(_full_response("plain response"))

    text = generate_general_chat_response(
        client,
        model="worker-model",
        user_input="hi",
        history_str="",
        default_file_path="/tmp/project",
        files_context="",
        user_intent="chat",
    )

    assert text == "plain response"


def test_analysis_stream_accepts_full_simplenamespace_response():
    client = _FakeClient(_full_response("```python\nprint('ok')\n```"))

    chunks = list(
        generate_analysis_content_stream(
            client,
            model="worker-model",
            user_input="analyze",
            history_str="",
            real_path="/tmp/project/data.csv",
            target_output_dir="/tmp/project",
            notes_str="",
        )
    )

    assert chunks == ["```python\nprint('ok')\n```"]


def test_direct_aichat_stream_prompts_single_model_action():
    client = _FakeClient([_stream_chunk("Target File: data.csv\n```python\nprint('ok')\n```")])

    chunks = list(
        generate_direct_aichat_response_stream(
            client,
            model="worker-model",
            user_input="analyze data.csv",
            history_str="",
            default_file_path="/tmp/project",
            files_context="data.csv",
        )
    )

    assert chunks == ["Target File: data.csv\n```python\nprint('ok')\n```"]
    call = client.chat.completions.calls[0]
    assert call["stream"] is True
    assert "Decide the next action inside this single response" in call["messages"][0]["content"]
    assert "Target File: <exact file name from Available files>" in call["messages"][0]["content"]


def test_execute_generated_python_uses_chat_runtime_paths(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_data = project_root / "project_data"
    output_dir = project_data / "outputs"
    output_dir.mkdir(parents=True)
    real_path = project_data / "data.csv"
    real_path.write_text("x\n1\n", encoding="utf-8")
    captured: dict = {}

    def fake_run_script_in_session(**kwargs):
        captured.update(kwargs)
        captured["script_content"] = open(kwargs["script_path"], encoding="utf-8").read()
        return {"runtime": "chat_session", "success": True, "exit_code": 0, "output": "ok"}

    monkeypatch.setattr(aichat_execution_service, "run_script_in_session", fake_run_script_in_session)

    final_code, exec_res, out_language = execute_generated_code(
        base_dir=str(tmp_path),
        code_text="print(file_path)\nprint(output_dir)",
        language="python",
        real_path=str(real_path),
        target_output_dir=str(output_dir),
        chat_id=7,
        worker_context={"worker_id": 42},
        host_work_dir=str(project_root),
    )

    assert exec_res == "ok"
    assert out_language == "python"
    assert captured["chat_id"] == 7
    assert captured["worker_context"]["worker_id"] == 42
    assert captured["host_work_dir"] == str(project_root)
    assert 'file_path = r"/workspace/project_data/data.csv"' in final_code
    assert 'output_dir = r"/workspace/project_data/outputs"' in final_code
    assert 'file_path = r"/workspace/project_data/data.csv"' in captured["script_content"]
