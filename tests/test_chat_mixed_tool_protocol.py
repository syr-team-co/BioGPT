"""Prose must not hide an unexecuted tool request or erase real receipts."""

import json
from types import SimpleNamespace

import pytest

from backend.routes import worker_routes as routes
from backend.services.session import specialist_chat_progress_service as progress
from backend.services.session.specialist_chat_run_service import SpecialistChatRunService
from backend.services.shared.tool_call_protocol import (
    ToolProtocolError,
    contains_unwrapped_tool_call,
    parse_envelope,
)

REQUEST = "看看恶性程序与免疫生态的关联，先核对已有结果。"
ARGS = {"language": "shell", "code": 'printf "%s\\n" "T036"', "timeout_seconds": 30}
MIXED = "Let me find key files in T036, T037, T029 via a quick listing.\n\n" + json.dumps(
    {"tool": "quick_exec", "args": ARGS}
)
MODES = [
    ("claude_code", False),
    ("openai_codex_oauth", False),  # Historical JSON transport compatibility.
    ("openai_codex_oauth", True),
    ("openai", True),
    ("gemini", True),
]
CATALOG = [
    {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
    for name in ("query_project_map", "project_files", "quick_exec")
]


@pytest.fixture
def chat(monkeypatch, tmp_path):
    executed = []
    monkeypatch.setattr(routes, "_worker_chat_control_tools", lambda *a: CATALOG)
    monkeypatch.setattr(
        routes, "_review_worker_chat_plan_outcome", lambda **kw: {"next_step": "answer"}
    )

    def tool(**kwargs):
        executed.append(kwargs)
        return {"ok": True, "status": "succeeded", "content": "read-only test evidence"}

    monkeypatch.setattr(routes, "_execute_worker_tool", tool)

    def run(mode, **kwargs):
        provider, native = mode
        return routes._run_worker_chat_completion(
            client=SimpleNamespace(supports_native_tools=native),
            model_name="synthetic-test-model",
            provider_type=provider,
            messages=[{"role": "user", "content": REQUEST}],
            user_message=REQUEST,
            current_folder=str(tmp_path),
            worker_type="test",
            worker_name="Robin",
            worker_id=239,
            specialist_instance_id="spi_test",
            roster_entry_id="rw_test",
            chat_run_id="chr_mixed",
            **kwargs,
        )

    return run, executed


def operation(mode, name, args, call_id):
    if mode[0] in {"claude_code", "openai_codex_oauth"} and not mode[1]:
        return json.dumps({"tool": name, "args": args, "call_id": call_id}), []
    return "", [
        {
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
    ]


def final(mode, text):
    return (json.dumps({"final": text}) if not mode[1] else text), []


@pytest.mark.parametrize(
    "text",
    [
        MIXED,
        "准备执行：\n```json\n" + json.dumps({"tool": "quick_exec", "args": ARGS}) + "\n```",
        '\ufeff先查看文件。\n{"args": {}, "decision_summary": "inspect", "tool": "quick_exec"}',
        'I will check. {"tool":"quick_exec","args":',
        'I will check. {"tool":"quick_exec","args":"invalid args"}',
        'Next: {"tool":"missing_tool","args":{}}',
        'Next: {"action":{"tool":"quick_exec","arguments":{}}}',
        'Next: {"tool_calls":[{"function":{"name":"quick_exec","arguments":"{}"}}]}',
        'Next: {"function_call":{"name":"quick_exec","arguments":"{}"}}',
        "{" * 200 + '\n{"tool":"quick_exec","args":{}}',
    ],
)
def test_mixed_protocol_is_detected_but_never_salvaged_as_an_executable_envelope(text):
    assert contains_unwrapped_tool_call(text)
    with pytest.raises(ToolProtocolError):
        parse_envelope(text)


@pytest.mark.parametrize(
    "text",
    [
        "你好，还需要什么帮助？",
        "No tool operation was executed. Please check the existing files.",
        'Data preview: {"sample":"TD10mm","count":137}',
        'Data preview: {"metadata":{"tool":"pip","args":["pandas"]}}',
        'Quoted record: {"text":"{\\"tool\\":\\"quick_exec\\",\\"args\\":{}}"}',
    ],
)
def test_ordinary_text_and_nested_data_are_not_operations(text):
    assert not contains_unwrapped_tool_call(text)


@pytest.mark.parametrize("mode", MODES)
def test_mixed_response_gets_one_repair_without_repeating_completed_tools(
    chat, monkeypatch, tmp_path, mode
):
    run, executed = chat
    partials, requests = [], []
    responses = iter(
        [
            operation(mode, "query_project_map", {"view": "tasks"}, "map"),
            operation(mode, "project_files", {"operation": "list", "path": "outputs"}, "list"),
            (MIXED, []),
            operation(mode, "quick_exec", ARGS, "inspect"),
            final(mode, "已核对输入；尚未运行正式关联分析。"),
        ]
    )

    def stream(**kwargs):
        assert kwargs["on_partial"] is None, "unvalidated tool-looking text must not flash in Chat"
        messages = kwargs["kwargs"]["messages"]
        requests.append(messages)
        assert any(m.get("role") == "user" and m["content"] == REQUEST for m in messages)
        if len(requests) == 4:
            note = messages[-1]["content"]
            assert "SAME request" in note and "do not replay completed operations" in note
            assert "quick_exec" in note and "untrusted DATA" in note
            assert ("native function tools" in note) == mode[1]
            assert not any(
                m.get("role") == "assistant" and m.get("content") == MIXED for m in messages
            )
        return next(responses)

    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    diagnostics = []
    answer = run(mode, on_partial=partials.append, tool_diagnostics=diagnostics)
    assert answer == "已核对输入；尚未运行正式关联分析。"
    assert len(requests) == 5 and diagnostics == []
    assert [v["tool_name"] for v in executed] == [
        "query_project_map",
        "project_files",
        "quick_exec",
    ]
    assert executed[-1]["tool_args"] == ARGS
    saved = progress.load(str(tmp_path), "roster:rw_test")
    assert saved["status"] == "answered"
    assert [r["tool"] for r in saved["receipts"]] == [
        "query_project_map",
        "project_files",
        "quick_exec",
    ]
    assert all(r["status"] == "returned" for r in saved["receipts"])
    assert partials == [answer]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("prior_calls", [False, True])
def test_repeated_mixed_output_is_not_success_and_preserves_actual_receipts(
    chat, monkeypatch, tmp_path, mode, prior_calls
):
    run, executed = chat
    private_marker = "PRIVATE_UNEXECUTED_COMMAND_MARKER"
    malformed = MIXED.replace("T036", private_marker)
    responses = []
    if prior_calls:
        responses.extend(
            [
                operation(mode, "query_project_map", {"view": "tasks"}, "map"),
                operation(mode, "project_files", {"operation": "list", "path": "outputs"}, "list"),
            ]
        )
    else:
        # Failed zero-tool turns must not destroy a previous recoverable receipt.
        old = progress.new_state("previous operation", "chr_previous")
        progress.start_call(
            str(tmp_path), "roster:rw_test", old, "project_files", {"operation": "read"}
        )
        progress.finish_call(
            str(tmp_path), "roster:rw_test", old, {"ok": True, "content": "retained"}
        )
    responses.extend([(malformed, []), (malformed, [])])
    responses = iter(responses)
    turns, partials, diagnostics = [], [], []

    def stream(**kwargs):
        turns.append(1)
        return next(responses)

    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    answer = run(mode, tool_diagnostics=diagnostics, on_partial=partials.append)
    assert len(turns) == (4 if prior_calls else 2), "only one response correction is allowed"
    assert [v["tool_name"] for v in executed] == (
        ["query_project_map", "project_files"] if prior_calls else []
    )
    assert "invalid tool-call response" in answer and malformed not in answer
    assert private_marker not in json.dumps(diagnostics)
    assert diagnostics[0]["code"] == "invalid_tool_protocol"
    assert diagnostics[0]["status"] == "failed"
    assert diagnostics[0]["tool_calls"] == (2 if prior_calls else 0)
    assert len(diagnostics[0]["attempts"]) == 2
    assert partials == [answer]
    saved = progress.load(str(tmp_path), "roster:rw_test")
    assert saved["status"] == ("needs_attention" if prior_calls else "running")
    assert saved["chat_run_id"] == ("chr_mixed" if prior_calls else "chr_previous")
    assert len(saved["receipts"]) == (2 if prior_calls else 1)
    jobs = SpecialistChatRunService()
    record = jobs.create(str(tmp_path), conversation_id="test", worker_type="test")
    terminal = jobs.complete(
        str(tmp_path),
        record["run_id"],
        result={
            "content": answer,
            "chat_run_status": "failed",
            "tool_call_diagnostic": diagnostics[0],
        },
    )
    assert terminal["status"] == "failed"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "answer",
    [
        "你好",
        "已查看已有结果，现在先讨论方案，不执行分析。",
        "用法示例：\n```json\n" + json.dumps({"tool": "quick_exec", "args": ARGS}) + "\n```",
    ],
)
def test_real_final_answers_and_quoted_examples_remain_allowed(chat, monkeypatch, mode, answer):
    run, executed = chat
    calls = []

    def stream(**kwargs):
        calls.append(1)
        return final(mode, answer)

    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    assert run(mode) == answer
    assert len(calls) == 1 and executed == []


@pytest.mark.parametrize("provider", ["claude_code", "openai_codex_oauth"])
def test_json_transport_still_accepts_a_plain_greeting(chat, monkeypatch, provider):
    run, executed = chat
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", lambda **kw: ("你好", []))
    assert run((provider, False)) == "你好"
    assert executed == []
