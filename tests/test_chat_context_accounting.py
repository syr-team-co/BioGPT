from backend.services.session.chat_context_accounting import request_accounting


def test_native_tool_definitions_and_receipts_are_counted():
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "edit"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "function": {"name": "read"}}]},
                {"role": "tool", "name": "read", "content": "real receipt"}]
    tools = [{"type": "function", "function": {"name": "read", "description": "x" * 400}}]
    without = request_accounting(messages, budget=100)
    actual = request_accounting(messages, tools=tools, budget=100)
    assert actual["tools"] > 100
    assert actual["current"] == without["current"] + actual["tools"]
    assert actual["current"] == actual["system"] + actual["history"] + actual["tools"]
    assert actual["over_budget"] and actual["includes_tool_definitions"]


def test_json_transport_catalog_is_counted_in_system_not_twice():
    plain = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}]
    with_catalog = [{"role": "system", "content": "Tool catalog: " + "x" * 4000}, *plain]
    before = request_accounting(plain)
    actual = request_accounting(with_catalog)
    assert actual["system"] > before["system"] + 1000
    assert actual["history"] == before["history"]
    assert actual["tools"] == 0 and actual["includes_tool_definitions"]
    assert actual["current"] == actual["system"] + actual["history"]
    assert actual["estimate_method"] == "characters_divided_by_4"


def test_image_base64_is_not_counted_as_text_tokens():
    messages = [{'role':'user','content':[{'type':'text','text':'Inspect this figure'},
        {'type':'image_url','image_url':{'url':'data:image/jpeg;base64,' + 'a' * 300000}}]}]
    actual = request_accounting(messages)
    assert actual['current'] < 100 and actual['image_count'] == 1
    assert not actual['image_tokens_included']
    assert actual['estimate_method'] == 'characters_divided_by_4_text_only'
