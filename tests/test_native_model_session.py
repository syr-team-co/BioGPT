import pytest

from backend.services.shared import native_model_session as sessions


@pytest.fixture
def root(monkeypatch, tmp_path):
    monkeypatch.setattr(sessions, "ROOT", tmp_path)
    return tmp_path


def test_cursor_resumes_only_new_tool_results_and_survives_new_adapter_instance(root):
    context = {"scope": ["project", "run-a"], "turn_id": "turn-a"}
    before = [{"role": "system", "content": "rules"}, {"role": "user", "content": "do task"}]
    assistant = {"role": "assistant", "content": "tool request"}
    with sessions.session_cursor("provider", context, before) as cursor:
        sid = cursor.session_id
        assert not cursor.resumed
        cursor.commit(assistant)
    result = {"role": "user", "content": "tool result"}
    with sessions.session_cursor("provider", context, [*before, assistant, result]) as cursor:
        assert cursor.resumed and cursor.session_id == sid and cursor.delta == [result]
        cursor.commit({"role": "assistant", "content": "done"})


def test_chat_visible_history_can_omit_internal_tools(root):
    context = {"scope": ["project", "chat", "generation-1"], "turn_id": "a"}
    first = [{"role": "user", "content": "hello"}]
    with sessions.session_cursor("provider", context, first) as cursor:
        sid = cursor.session_id
        cursor.commit({"role": "assistant", "content": "tool"})
    internal = [
        *first,
        {"role": "assistant", "content": "tool"},
        {"role": "user", "content": "receipt"},
    ]
    with sessions.session_cursor("provider", context, internal) as cursor:
        cursor.commit({"role": "assistant", "content": '{"final":"done"}'}, visible_reply="done")
    next_turn = [
        *first,
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "next"},
    ]
    with sessions.session_cursor("provider", {**context, "turn_id": "b"}, next_turn) as cursor:
        assert cursor.resumed and cursor.session_id == sid
        assert cursor.delta == [{"role": "user", "content": "next"}]


def test_uncertain_cancelled_turn_rebuilds_without_replaying_any_tool(root):
    context = {"scope": "run", "turn_id": "a"}
    messages = [{"role": "user", "content": "work"}]
    with pytest.raises(InterruptedError):
        with sessions.session_cursor("provider", context, messages) as cursor:
            old = cursor.session_id
            raise InterruptedError("pause")
    with sessions.session_cursor("provider", context, messages) as cursor:
        assert not cursor.resumed and cursor.session_id != old
        assert cursor.delta == messages


def test_edits_clear_generations_and_different_runs_cannot_reuse_old_session(root):
    message = [{"role": "user", "content": "work"}]
    with sessions.session_cursor("provider", {"scope": ["chat", "g1"]}, message) as cursor:
        old = cursor.session_id
        cursor.commit({"role": "assistant", "content": "done"})
    for scope, messages in [
        (["chat", "g2"], message),
        (["run", "a"], message),
        (["chat", "g1"], [{"role": "user", "content": "edited"}]),
    ]:
        with sessions.session_cursor("provider", {"scope": scope}, messages) as cursor:
            assert not cursor.resumed and cursor.session_id != old
    assert "work" not in "".join(p.read_text() for p in root.rglob("cursor.json"))


@pytest.mark.parametrize('content', [None, '', 'omitted'])
def test_tool_only_assistant_empty_representations_share_fingerprint(root, content):
    context = {'scope': ['project', 'specialist-chat'], 'turn_id': 'a'}
    before = [{'role': 'user', 'content': 'inspect'}]
    call = {'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': 'call_a', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{"path":"a"}'}}]}
    with sessions.session_cursor('provider', context, before) as cursor:
        sid = cursor.session_id
        cursor.commit(call)
    host = {**call, 'content': content}
    if content == 'omitted':
        host.pop('content')
    result = {'role': 'tool', 'tool_call_id': 'call_a', 'content': 'verified'}
    with sessions.session_cursor('provider', context, [*before, host, result]) as cursor:
        assert cursor.resumed and cursor.session_id == sid and cursor.delta == [result]


@pytest.mark.parametrize('change', ['text', 'arguments', 'call_id', 'tool_result', 'image'])
def test_canonical_empty_content_does_not_hide_actual_edits(root, change):
    from copy import deepcopy
    context = {'scope': 'strict', 'turn_id': 'a'}
    messages = [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAA'}}]},
                {'role': 'tool', 'tool_call_id': 'old', 'content': 'actual result'}]
    assistant = {'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': 'c1', 'function': {'name': 'read_file', 'arguments': '{"path":"a"}'}}]}
    with sessions.session_cursor('provider', context, messages) as cursor:
        cursor.commit(assistant)
    updated = deepcopy([*messages, assistant])
    if change == 'text': updated[-1]['content'] = 'nonempty'
    elif change == 'arguments': updated[-1]['tool_calls'][0]['function']['arguments'] = '{"path":"b"}'
    elif change == 'call_id': updated[-1]['tool_calls'][0]['id'] = 'other'
    elif change == 'tool_result': updated[1]['content'] = 'edited result'
    else: updated[0]['content'][0]['image_url']['url'] = 'data:image/png;base64,BBB'
    with sessions.session_cursor('provider', context, updated) as cursor:
        assert not cursor.resumed
