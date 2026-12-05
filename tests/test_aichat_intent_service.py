from __future__ import annotations

from types import SimpleNamespace

from backend.services.aichat.aichat_intent_service import detect_intent_with_llm, infer_intent_without_llm


class _FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"intent":"chat","target_file":null}'))])


class CodexOAuthChatClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_FakeCompletions())


def test_detect_intent_uses_short_timeout_for_codex_oauth_client():
    client = CodexOAuthChatClient()

    payload = detect_intent_with_llm(
        client,
        user_input="hello",
        history_str="",
        files_context="data.csv",
        model="worker-model",
    )

    assert payload == '{"intent":"chat","target_file":null}'
    call = client.chat.completions.calls[0]
    assert call["timeout"] == (5, 10)
    assert call["max_retries"] == 1


def test_infer_intent_without_llm_detects_analysis_and_file():
    intent = infer_intent_without_llm("帮我分析 data.csv 并画图", ["data.csv", "notes.txt"])

    assert intent == {"intent": "analysis", "target_file": "data.csv"}
