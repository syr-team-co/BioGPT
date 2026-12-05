"""Explicit, bounded model probes. No project data, files or real tools are sent.

An endpoint's public model list is discovery only. A model is verified only
after a real completion and a harmless synthetic tool/result round trip.
"""
import json
import re
import struct
import time
import zlib
import base64

import httpx

from .model_provider_registry import BASE_URL_REQUIRED, missing_base_url, suggestions
from .openai_client_service import create_openai_client_from_provider
from .tool_call_protocol import assistant_metadata, serialize_native_tool_call, uses_json_transport


def safe_error(error, *secrets):
    message = str(error)
    for secret in secrets:
        if secret:
            message = message.replace(str(secret), "[redacted]")
    message = re.sub(r"(?<![\w-])sk-[\w-]{12,}", "[redacted]", message)
    message = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", message, flags=re.I)
    return message[:1800]


def _status(error):
    status = getattr(error, "status_code", None)
    if not isinstance(status, int):
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else 0


_CREDIT = re.compile(r"insufficient|credit|balance|quota|billing|prepay|payment|arrear|欠费|余额", re.I)
_MODEL_ACCESS = re.compile(r"unpurchased|not (?:purchased|activated|eligible|authori[sz]ed)|access to model|model[_ ]not[_ ]found|"
                           r"does not exist|no longer available|not available|unsupported model|no access|未开通|无权", re.I)


def classify_error(error):
    """Why a provider refused a request: (error_code, key_accepted, user hint).

    An HTTP error is not always a wrong key. key_accepted is True only when the
    provider clearly recognised the account, None when that is unknown.
    """
    status, text = _status(error), str(error)
    if status == 401:
        return "invalid_key", False, "The provider rejected this API key (HTTP 401). Check that the key is complete and belongs to this provider."
    if status == 402 or (status in (403, 429) and _CREDIT.search(text)):
        return "insufficient_credit", True, ("The key was accepted, but the account has no usable credit or quota "
                                             f"(HTTP {status}). Top up or enable billing at the provider, then verify again.")
    if status == 429:
        return "rate_limited", True, "The key was accepted, but the provider rate-limited the request (HTTP 429). Wait a minute and verify again."
    if status in (403, 404) and _MODEL_ACCESS.search(text):
        return "model_unavailable", None, (f"This account cannot use the selected model (HTTP {status}): it is not activated, "
                                           "not purchased, retired or misspelled. Enable it at the provider or choose another model.")
    if status == 403:
        return "forbidden", None, "The provider refused the request (HTTP 403). The key may lack permission for this model or workspace."
    if status == 404:
        return "not_found", None, "The provider returned HTTP 404. Check the Base URL and the Model ID."
    if status >= 500:
        return "provider_error", None, f"The provider had a server error (HTTP {status}). Retry later."
    if not status and isinstance(error, (httpx.HTTPError, TimeoutError, ConnectionError)) or type(error).__name__ in (
            "APIConnectionError", "APITimeoutError"):
        return "network", None, "The provider could not be reached. Check the Base URL and the platform's network proxy."
    return "", None, ""


def _retry_after(error, default):
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    try:
        return min(65.0, max(1.0, float(headers.get("retry-after"))))
    except (TypeError, ValueError):
        return default


def _client(provider, key):
    client = create_openai_client_from_provider({**provider, "api_key": key}, api_key_override=key or None)
    if provider.get("provider_type") != "openai_codex_oauth" and callable(getattr(client, "with_options", None)):
        client = client.with_options(timeout=httpx.Timeout(45, connect=10), max_retries=0)
    return client


def _close(client):
    if callable(getattr(client, "close", None)):
        client.close()


def discover_models(provider, key):
    hints = suggestions(provider)
    if provider.get("provider_type") == "openai_codex_oauth":
        from .openai_codex_oauth_service import codex_oauth_model_catalog
        return codex_oauth_model_catalog(provider)
    if provider.get("provider_type") == "claude_code":
        from .claude_code_service import model_catalog
        return model_catalog(provider)
    if missing_base_url(provider):
        return {"models": [], "suggestions": hints, "availability_verified": False,
                "source": "suggestions", "error": BASE_URL_REQUIRED}
    client = None
    try:
        client = _client(provider, key)
        models = client.models.list()
        ids = list(dict.fromkeys(str(item.id) for item in models.data if getattr(item, "id", None)))[:1000]
        return {"models": ids, "suggestions": hints, "availability_verified": False, "source": "provider_catalog"}
    except Exception as exc:
        return {"models": [], "suggestions": hints, "availability_verified": False,
                "source": "suggestions", "error": safe_error(exc, key)}
    finally:
        if client is not None:
            _close(client)


def _call(client, model, messages, **extra):
    kwargs = {"model": model, "messages": messages, "max_tokens": getattr(client, 'probe_max_tokens', 1024), **extra}
    if client.__class__.__module__.endswith("openai_codex_oauth_service") or getattr(client, "supports_host_controls", False):
        kwargs.update(timeout=45, max_retries=1)  # Explicit probes never use the 30-attempt execution policy.
    try:
        return client.chat.completions.create(**kwargs).choices[0].message
    except Exception as exc:
        # Older OpenAI-compatible endpoints and newer OpenAI models disagree on
        # this parameter. Retry only that documented shape error, never auth.
        message = str(exc).lower()
        if "max_tokens" not in message or not any(w in message for w in ("unsupported", "not supported", "use", "unknown")):
            raise
        kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        return client.chat.completions.create(**kwargs).choices[0].message


def _ok(message):
    return "PROBE_OK" in str(getattr(message, "content", "") or "")


def _json(text):
    value = str(text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value)
    return json.loads(value)


def _json_tools(client, model):
    messages = [{"role": "system", "content":
        'You are testing a JSON tool protocol. Only return a JSON object. To call the harmless '
        'probe_echo tool, return {"tool":"probe_echo","args":{"value":"PROBE_OK"}}. '
        'After receiving its result, return {"final":"PROBE_OK"}.'},
        {"role": "user", "content": "Call probe_echo now with value PROBE_OK."}]
    first = _call(client, model, messages)
    call = _json(first.content)
    if call.get("tool") != "probe_echo" or call.get("args", {}).get("value") != "PROBE_OK":
        raise ValueError("The model did not return the requested JSON tool call")
    messages.extend([{"role": "assistant", "content": first.content},
                     {"role": "user", "content": 'Tool result for probe_echo: {"value":"PROBE_OK"}. Finish now.'}])
    final = _json(_call(client, model, messages).content)
    if final.get("final") != "PROBE_OK":
        raise ValueError("The model did not consume the JSON tool result")


def _native_tools(client, model):
    tools = [{"type": "function", "function": {"name": "probe_echo",
        "description": "Harmless test tool. Echoes the supplied value; never accesses files or network.",
        "parameters": {"type": "object", "properties": {"value": {"type": "string"}},
                       "required": ["value"], "additionalProperties": False}}}]
    rounds = getattr(client, 'verification_tool_rounds', 1)
    instruction = ("Call probe_echo with value PROBE_OK twice sequentially, waiting for each tool result. "
                   "After both results reply PROBE_OK.") if rounds > 1 else (
                   "Call probe_echo with value PROBE_OK; after its result reply PROBE_OK.")
    messages = [{"role": "user", "content": instruction}]
    for _turn in range(rounds):
        first = _call(client, model, messages, tools=tools, tool_choice="auto")
        calls = getattr(first, "tool_calls", None) or []
        if len(calls) != 1 or calls[0].function.name != "probe_echo" or _json(calls[0].function.arguments).get("value") != "PROBE_OK":
            raise ValueError("The model did not return the requested native tool call")
        call = calls[0]
        assistant = {"role": "assistant", "content": first.content or "", "tool_calls": [serialize_native_tool_call(call)],
                     **assistant_metadata(first)}
        messages.extend([assistant, {"role": "tool", "tool_call_id": call.id, "content": '{"value":"PROBE_OK"}'}])
    if not _ok(_call(client, model, messages, tools=tools, tool_choice="auto")):
        raise ValueError("The model did not consume the native tool result")


def _red_square(side=256):
    # 256 px: OpenAI-family models misread a 32 px square (turquoise, orange, white) although
    # their image input works, which made this probe report a false failure.
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
    raw += chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * side) * side)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def probe_model_provider(provider, key, model, *, test_vision=False):
    if not str(model or "").strip():
        return {"ok": False, "error": "Select a test model first. Discovery is not a model capability test."}
    capabilities = {"authentication": "not_tested", "chat": "not_tested", "tool_calls": "not_tested", "vision": "not_tested"}
    result = {"ok": False, "requested_model": model, "checked_via": "completion_and_tool_roundtrip", "capabilities": capabilities}
    if missing_base_url(provider):
        return {**result, "error": BASE_URL_REQUIRED, "error_code": "base_url_required", "hint": BASE_URL_REQUIRED}
    client = None
    try:
        client = _client(provider, key)
        reply = _call(client, model, [{"role": "user", "content": "Reply with exactly PROBE_OK."}])
        capabilities["authentication"] = "verified"
        if not _ok(reply):
            capabilities["chat"] = "failed"
            raise ValueError("The selected model did not return the requested non-empty test reply")
        capabilities["chat"] = "verified"
        # Verify the transport the agent loop will really use for this client
        # (the same rule as _select_transport_and_completer). A JSON-only model is
        # not a verified native-tool model even if it can imitate JSON.
        if uses_json_transport(str(provider.get("provider_type") or "").strip().lower(), client):
            _json_tools(client, model)
            protocol = "json"
        else:
            _native_tools(client, model)
            protocol = "native"
        capabilities["tool_calls"] = "verified"
        result.update(ok=True, tool_protocol=protocol)
        if test_vision:
            question = [{"role": "user", "content": [
                {"type": "text", "text": "What solid color is this square? Reply with just the English color name."},
                {"type": "image_url", "image_url": {"url": _red_square()}}]}]
            for wait in (20.0, 45.0, None):
                try:
                    image = _call(client, model, question)
                    capabilities["vision"] = "verified" if "red" in str(image.content or "").lower() else "failed"
                    result.pop("vision_error", None)
                    break
                except Exception as exc:
                    code, _accepted, hint = classify_error(exc)
                    result["vision_error"] = safe_error(exc, key)
                    if code == "rate_limited" and wait is not None:
                        # Low-tier accounts allow only a few requests per minute and
                        # the checks above already used them; wait instead of
                        # reporting that the model cannot read images.
                        time.sleep(_retry_after(exc, wait))
                        continue
                    # Only a refusal of the image itself says something about the model.
                    could_not_run = code in {"rate_limited", "insufficient_credit", "provider_error", "network"}
                    capabilities["vision"] = "not_tested" if could_not_run else "failed"
                    if could_not_run:
                        result["warning"] = "Text and tools passed. Image input could not be tested: " + hint
                    break
            if capabilities["vision"] == "failed":
                result["warning"] = "Text and tools passed, but image recognition did not pass."
        return result
    except Exception as exc:
        result["error"] = safe_error(exc, key)
        code, accepted, hint = classify_error(exc)
        if code:
            result.update(error_code=code, hint=hint)
        if capabilities["chat"] == "verified":
            # A quota or rate-limit refusal says nothing about tool support.
            capabilities["tool_calls"] = "not_tested" if code in {
                "rate_limited", "insufficient_credit", "provider_error"} else "failed"
        elif capabilities["authentication"] != "verified":
            # Only a rejected key is an authentication failure. Missing credit,
            # an unavailable model, rate limits and network errors are not.
            capabilities["authentication"] = ("verified" if accepted else "failed" if code in {"invalid_key", ""}
                                              else "not_tested")
            if code in {"model_unavailable", "forbidden", "not_found"}:
                capabilities["chat"] = "failed"
        if "token_invalidated" in str(exc) or "invalidated" in str(exc).lower():
            result["error_code"] = "token_invalidated"
        return result
    finally:
        if client is not None:
            _close(client)
