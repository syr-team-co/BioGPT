"""Probe results must say why a provider refused: a wrong key, no credit, an unavailable model and a rate
limit are different problems for the user. Also covers the blank Base URL guard and null usage fields."""
import types

import pytest

from backend.services.shared import model_provider_probe as probe
from backend.services.shared import model_provider_registry as registry
from backend.services.shared.performance_trace import record_usage


class ApiError(Exception):
    def __init__(self, status, text, headers=None):
        super().__init__(f"Error code: {status} - {text}")
        self.status_code = status
        self.response = types.SimpleNamespace(status_code=status, headers=headers or {})


class Message:
    def __init__(self, content="", tool_calls=None):
        self.content, self.tool_calls = content, tool_calls


class Client:
    """Scripted chat client: each item is a Message or an exception to raise."""
    def __init__(self, script):
        self.script, self.calls = list(script), 0
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **_kwargs):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=item)])


def tool_call():
    return types.SimpleNamespace(id="call_1", type="function",
                                 function=types.SimpleNamespace(name="probe_echo", arguments='{"value":"PROBE_OK"}'))


PASSING = [Message("PROBE_OK"), Message("", [tool_call()]), Message("PROBE_OK")]
PROVIDER = {"provider_type": "openai_compatible", "base_url": "https://api.example.com/v1", "provider_family": "custom"}


def run(monkeypatch, script, vision=False):
    client = Client(script)
    monkeypatch.setattr(probe, "_client", lambda provider, key: client)
    monkeypatch.setattr(probe.time, "sleep", lambda seconds: None)
    return probe.probe_model_provider(PROVIDER, "sk-test-key-000000000000", "m", test_vision=vision), client


@pytest.mark.parametrize("error,code,authentication,chat", [
    (ApiError(401, "Authentication Fails, Your api key is invalid"), "invalid_key", "failed", "not_tested"),
    (ApiError(402, "Your prepayment credits are depleted."), "insufficient_credit", "verified", "not_tested"),
    (ApiError(402, "This request requires more credits, or fewer max_tokens."), "insufficient_credit", "verified", "not_tested"),
    (ApiError(429, "You exceeded your current quota, please check your plan and billing details."), "insufficient_credit", "verified", "not_tested"),
    (ApiError(429, "request reached organization RPM rate limit, limit: 3"), "rate_limited", "verified", "not_tested"),
    (ApiError(403, "Access to model denied. AccessDenied.Unpurchased"), "model_unavailable", "not_tested", "failed"),
    (ApiError(404, "This model models/x is no longer available to new users."), "model_unavailable", "not_tested", "failed"),
    (ApiError(503, "overloaded"), "provider_error", "not_tested", "not_tested"),
])
def test_first_request_refusals_are_not_all_authentication_failures(monkeypatch, error, code, authentication, chat):
    result, _ = run(monkeypatch, [error])
    assert result["ok"] is False and result["error_code"] == code and result["hint"]
    assert result["capabilities"]["authentication"] == authentication
    assert result["capabilities"]["chat"] == chat


def test_unknown_first_failure_keeps_the_conservative_authentication_failure(monkeypatch):
    result, _ = run(monkeypatch, [RuntimeError("boom")])
    assert result["capabilities"]["authentication"] == "failed" and "hint" not in result


def test_rate_limited_image_check_waits_and_then_passes(monkeypatch):
    limited = ApiError(429, "RPM rate limit, limit: 3", {"retry-after": "7"})
    result, client = run(monkeypatch, [*PASSING, limited, Message("Red")], vision=True)
    assert result["ok"] and result["capabilities"]["vision"] == "verified"
    assert "vision_error" not in result and "warning" not in result and client.calls == 5


def test_image_check_that_stays_rate_limited_is_not_reported_as_a_model_failure(monkeypatch):
    limited = ApiError(429, "RPM rate limit")
    result, client = run(monkeypatch, [*PASSING, limited, limited, limited], vision=True)
    assert result["ok"] and result["capabilities"]["vision"] == "not_tested" and client.calls == 6
    assert "could not be tested" in result["warning"]


def test_image_check_refused_for_missing_credit_is_not_tested(monkeypatch):
    result, _ = run(monkeypatch, [*PASSING, ApiError(402, "requires more credits")], vision=True)
    assert result["capabilities"]["vision"] == "not_tested"


def test_image_rejected_by_the_model_is_a_failure(monkeypatch):
    rejected = ApiError(400, "messages.content.type invalid, allowed: ['text']")
    result, _ = run(monkeypatch, [*PASSING, rejected], vision=True)
    assert result["ok"] and result["capabilities"]["vision"] == "failed"
    assert result["warning"] == "Text and tools passed, but image recognition did not pass."
    result, _ = run(monkeypatch, [*PASSING, Message("I cannot see images")], vision=True)
    assert result["capabilities"]["vision"] == "failed"


def test_tool_step_cut_short_by_rate_limit_is_not_a_tool_failure(monkeypatch):
    result, _ = run(monkeypatch, [Message("PROBE_OK"), ApiError(429, "RPM rate limit")])
    assert result["ok"] is False and result["capabilities"]["tool_calls"] == "not_tested"
    result, _ = run(monkeypatch, [Message("PROBE_OK"), Message("no tool call")])
    assert result["capabilities"]["tool_calls"] == "failed"


@pytest.mark.parametrize("provider,missing", [
    ({"provider_type": "openai_compatible", "base_url": "", "provider_family": "custom"}, True),
    ({"provider_type": "openai_compatible", "base_url": "  "}, True),
    ({"provider_type": "azure_openai", "base_url": ""}, True),
    ({"provider_type": "openai_compatible", "base_url": "", "provider_family": "openai"}, False),
    ({"provider_type": "openai_compatible", "base_url": "https://api.siliconflow.cn/v1"}, False),
    ({"provider_type": "anthropic", "base_url": ""}, False),
    ({"provider_type": "claude_code", "base_url": ""}, False),
])
def test_blank_base_url_is_only_allowed_where_the_endpoint_is_implied(provider, missing):
    assert registry.missing_base_url(provider) is missing


def test_blank_base_url_never_builds_a_client(monkeypatch):
    def forbidden(provider, key):
        raise AssertionError("a request would have gone to the SDK default endpoint")
    monkeypatch.setattr(probe, "_client", forbidden)
    provider = {"provider_type": "openai_compatible", "base_url": "", "provider_family": "custom"}
    result = probe.probe_model_provider(provider, "sk-test-key-000000000000", "m")
    assert result["ok"] is False and result["error_code"] == "base_url_required"
    assert result["capabilities"]["authentication"] == "not_tested"
    catalog = probe.discover_models(provider, "sk-test-key-000000000000")
    assert catalog["models"] == [] and catalog["error"] == registry.BASE_URL_REQUIRED


def test_domestic_presets_carry_their_endpoints():
    presets = {p["id"]: p for p in registry.catalog()}
    for name, host in {"siliconflow": "api.siliconflow.cn", "bailian": "dashscope.aliyuncs.com",
                       "zhipu": "open.bigmodel.cn", "moonshot": "api.moonshot.cn"}.items():
        assert host in presets[name]["base_url"] and presets[name]["provider_type"] == "openai_compatible"
        assert registry.provider_family({"provider_type": "openai_compatible", "base_url": presets[name]["base_url"]}) == name


def test_usage_with_null_cached_tokens_is_recorded(monkeypatch):
    seen = {}
    monkeypatch.setattr("backend.services.shared.performance_trace.record_event", lambda name, **fields: seen.update(fields))
    record_usage({"prompt_tokens": 92, "completion_tokens": 54, "total_tokens": 146,
                  "prompt_tokens_details": {"audio_tokens": None, "cached_tokens": None, "cache_write_tokens": 0}})
    assert seen["input_tokens"] == 92 and seen["cache_read_input_tokens"] == 0 and seen["output_tokens"] == 54
    seen.clear()
    record_usage({"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 40}})
    assert seen["input_tokens"] == 60 and seen["cache_read_input_tokens"] == 40
