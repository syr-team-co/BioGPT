from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import requests

from backend.services.shared.codex_model_catalog import (
    CODEX_CATALOG_UPDATED_AT, CODEX_MODEL_SUGGESTIONS, CODEX_MODELS_SOURCE,
    CODEX_RETIRED_MODELS, DEFAULT_CODEX_MODEL, validate_codex_model,
)
from backend.services.shared.network_proxy_service import build_requests_session
from backend.services.shared.responses_tool_transport import (
    ParsedResponse, parse_stream, ResponseNeedsContinuation, ResponseContinuationExhausted,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CODEX_RESPONSES_BASE_URL = "https://chatgpt.com/backend-api/codex"
DEFAULT_CODEX_AUTH_FILE = PROJECT_ROOT / "instance" / "codex" / "auth.json"
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_REQUEST_ATTEMPTS = 30  # Total attempts, including the first request.
MAX_RETRY_DELAY_SECONDS = 5
MAX_RESPONSE_CONTINUATIONS = 2


def _check_cancelled(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Chat completion was aborted")


def _wait_before_retry(seconds: float, cancel_event: Any) -> None:
    """Backoff is cancellable even when the caller supplies a stop predicate."""
    deadline = time.monotonic() + seconds
    while True:
        _check_cancelled(cancel_event)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        wait = getattr(cancel_event, "wait", None)
        if callable(wait):
            wait(min(remaining, 0.1))
        else:
            time.sleep(min(remaining, 0.1))


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _provider_auth_file(provider: dict[str, Any] | None) -> Path:
    provider = provider if isinstance(provider, dict) else {}
    raw = _clean_text(provider.get("oauth_auth_file") or provider.get("auth_file"))
    if not raw:
        return DEFAULT_CODEX_AUTH_FILE
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def _provider_base_url(provider: dict[str, Any] | None) -> str:
    provider = provider if isinstance(provider, dict) else {}
    base = _clean_text(provider.get("base_url")) or DEFAULT_CODEX_RESPONSES_BASE_URL
    return base.rstrip("/")


def load_codex_oauth_credentials(provider: dict[str, Any] | None = None) -> dict[str, str]:
    path = _provider_auth_file(provider)
    if not path.exists():
        raise RuntimeError(f"Codex OAuth auth file not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface config/auth parse errors
        raise RuntimeError(f"Could not read Codex OAuth auth file: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Codex OAuth auth file is not a JSON object")
    tokens = payload.get("tokens")
    if isinstance(tokens, str):
        try:
            tokens = json.loads(tokens)
        except Exception:
            tokens = {}
    tokens = tokens if isinstance(tokens, dict) else {}
    access_token = _clean_text(tokens.get("access_token") or payload.get("OPENAI_API_KEY"))
    account_id = _clean_text(tokens.get("account_id") or payload.get("account_id"))
    if not access_token:
        raise RuntimeError("Codex OAuth access token is missing; finish Codex/OpenAI OAuth login first")
    return {"access_token": access_token, "account_id": account_id, "auth_file": str(path)}


def _messages_to_codex_payload(messages: list[dict[str, Any]] | None) -> tuple[str, list[dict[str, Any]]]:
    instructions: list[str] = []
    input_items: list[dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = _clean_text(msg.get("role") or "user")
        if role == 'assistant' and isinstance(msg.get('responses_output'), list):
            # Keep reasoning, phase, item IDs and call IDs for stateless follow-ups.
            input_items.extend(msg['responses_output'])
            continue
        if role == 'tool' and msg.get('tool_call_id'):
            input_items.append({'type': 'function_call_output', 'call_id': msg['tool_call_id'],
                                'output': str(msg.get('content') or '')})
            continue
        content = msg.get("content")
        if content is None and not msg.get('tool_calls'):
            continue
        content_rows = content if isinstance(content, list) else None
        text = str(content or '') if content_rows is None else "\n".join(
            str(part.get("text") or "")
            for part in content_rows
            if isinstance(part, dict)
            and str(part.get("type") or "") in {"text", "input_text", "output_text"}
        )
        if role == "system":
            instructions.append(text)
            continue
        if role == "tool":
            role = "user"
            text = f"[tool result]\n{text}"
        if role not in {"user", "assistant", "developer"}:
            role = "user"
        content_type = "output_text" if role == "assistant" else "input_text"
        response_content: list[dict[str, Any]] = []
        if text:
            response_content.append({"type": content_type, "text": text})
        if content_rows is not None and role != "assistant":
            for part in content_rows:
                if not isinstance(part, dict) or str(part.get("type") or "") != "image_url":
                    continue
                image_url = part.get("image_url")
                if isinstance(image_url, dict):
                    image_url = image_url.get("url")
                image_url = str(image_url or "").strip()
                if image_url:
                    response_content.append({"type": "input_image", "image_url": image_url})
        if response_content:
            input_items.append({"role": role, "content": response_content})
        if role == 'assistant':
            for call in msg.get('tool_calls') or []:
                fn = call.get('function') or {}
                input_items.append({'type': 'function_call', 'call_id': call['id'],
                                    'name': fn['name'], 'arguments': fn['arguments']})
    if not input_items:
        input_items.append({"role": "user", "content": [{"type": "input_text", "text": " "}]})
    instruction_text = "\n\n".join(item for item in instructions if item).strip()
    if not instruction_text:
        instruction_text = "You are a helpful assistant."
    return instruction_text, input_items


def _parse_responses_stream(
    response: requests.Response,
    *,
    on_text_delta: Any = None,
    cancel_event: Any = None,
    budget: Any = None,
) -> ParsedResponse:
    return parse_stream(response, on_text_delta=on_text_delta, cancel_event=cancel_event, budget=budget)


def _format_codex_oauth_error(exc: Exception) -> dict[str, Any]:
    raw = str(exc)
    if "token_invalidated" in raw or "authentication token has been invalidated" in raw.lower():
        return {
            "ok": False,
            "error_code": "token_invalidated",
            "error": "Codex OAuth login is invalidated. Log out, then run Codex OAuth login again and retry the provider test.",
            "raw_error": raw[:1000],
        }
    return {"ok": False, "error": raw}


class CodexOAuthChatClient:
    """Small chat.completions-compatible facade over ChatGPT/Codex Responses OAuth.

    Native function calls name tools; only syrBioGPT executes them locally.
    """

    supports_native_tools = True

    def __init__(self, provider: dict[str, Any] | None = None, *, timeout_seconds: int = 180):
        self.provider = provider if isinstance(provider, dict) else {}
        self.timeout_seconds = max(10, int(timeout_seconds or 180))
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat_completions_create))

    def tool_response_repair_message(self, reason, *, resumable=False):
        if resumable:
            from .codex_tool_format import repair_message
            return repair_message(reason)
        return {"role": "developer", "content":
                "Correct the SAME response using the advertised native function tools. "
                "No tool from the rejected response was executed. Do not repeat successful tools. "
                "Format error: " + str(reason)[:1000]}

    def _headers(self) -> dict[str, str]:
        creds = load_codex_oauth_credentials(self.provider)
        headers = {
            "Authorization": f"Bearer {creds['access_token']}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
        }
        if creds.get("account_id"):
            headers["chatgpt-account-id"] = creds["account_id"]
        return headers

    def _chat_completions_create(self, *, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        if kwargs.get('_syrbiogpt_request_control') is None:
            # Direct clients (e.g. Settings probes) do not have the agent
            # completer's waiter. Give them the same late-result boundary so a
            # blocked DNS/connect/read cannot defeat the independent watchdog.
            from .cancellable_request import CancellableRequest
            cancel = kwargs.get('_syrbiogpt_cancel_event')
            _check_cancelled(cancel)
            control = CancellableRequest()
            nested = {**kwargs, '_syrbiogpt_request_control': control}
            control.start(lambda _:self._chat_completions_create(model=model, messages=messages, **nested))
            while not control.done.wait(.1):
                if cancel is not None and cancel.is_set():
                    control.cancel()
                    raise InterruptedError("Chat completion was aborted")
            _check_cancelled(cancel)
            if control.error is not None:
                raise control.error
            return control.value
        if kwargs.get('_syrbiogpt_session'):
            from .codex_resume_service import complete
            return complete(self.provider, {'model': model, 'messages': messages, **kwargs})
        from dataclasses import replace
        from .model_request_budget import RequestBudget, RequestPolicy
        from .codex_request_monitor import monitored_request
        policy = RequestPolicy.from_options({"timeout": self.timeout_seconds, **kwargs})
        # Legacy response continuations are separately bounded and are not
        # network retries. The absolute/idle clock still spans all of them.
        policy = replace(policy, max_attempts=policy.max_attempts + MAX_RESPONSE_CONTINUATIONS)
        budget = RequestBudget(policy, cancel=kwargs.get('_syrbiogpt_cancel_event'))
        with monitored_request(kwargs, budget) as register:
            return self._legacy_chat_completions_create(model=model, messages=messages,
                _budget=budget, _register_abort=register, **kwargs)

    def _legacy_chat_completions_create(self, *, model, messages, _budget, _register_abort, **kwargs):
        selected_model = _clean_text(model) or DEFAULT_CODEX_MODEL
        validate_codex_model(selected_model)
        cancel_event = kwargs.pop("_syrbiogpt_cancel_event", None)
        on_text_delta = kwargs.pop("_syrbiogpt_on_text_delta", None)
        on_request_progress = kwargs.pop("_syrbiogpt_on_request_progress", None)
        wait_until_resumed = kwargs.pop("_syrbiogpt_wait_until_resumed", None)
        kwargs.pop("_syrbiogpt_register_cancel_callback", None)  # Owned by monitored_request.
        instructions, input_items = _messages_to_codex_payload(messages)
        payload: dict[str, Any] = {
            "model": selected_model,
            "instructions": instructions,
            "input": input_items,
            "store": False,
            "stream": True,
        }
        if kwargs.get('tools'):
            payload['tools'] = [
                {'type': 'function', **item['function'], 'strict': False}
                for item in kwargs['tools'] if item.get('type') == 'function']
            choice = kwargs.get('tool_choice', 'auto')
            if isinstance(choice, dict) and isinstance(choice.get('function'), dict):
                choice = {'type': 'function', 'name': choice['function']['name']}
            payload.update(tool_choice=choice, parallel_tool_calls=False,
                           include=['reasoning.encrypted_content'])
        # ChatGPT/Codex Responses rejects some public Responses parameters such as
        # max_output_tokens on this OAuth route. Keep the request minimal.
        url = f"{_provider_base_url(self.provider)}/responses"
        last_error: Exception | None = None
        text = ""
        response_id = ""
        parsed_response = None
        raw_timeout = kwargs.get("timeout")
        if isinstance(raw_timeout, (tuple, list)) and len(raw_timeout) >= 2:
            connect_timeout = max(1, float(raw_timeout[0] or 5))
            read_timeout = max(1, float(raw_timeout[1] or self.timeout_seconds))
        elif raw_timeout is not None:
            read_timeout = max(1, float(raw_timeout or self.timeout_seconds))
            connect_timeout = max(1, min(10, read_timeout / 3))
        else:
            connect_timeout = DEFAULT_CONNECT_TIMEOUT
            read_timeout = self.timeout_seconds
        try:
            requested_attempts = kwargs.get("max_retries")
            max_attempts = DEFAULT_REQUEST_ATTEMPTS if requested_attempts is None else max(1, int(requested_attempts))
        except Exception:
            max_attempts = DEFAULT_REQUEST_ATTEMPTS

        def notify(phase: str, message: str, attempt: int) -> None:
            if callable(on_request_progress):
                try:
                    on_request_progress({"phase": phase, "message": message,
                        "attempt": attempt, "max_attempts": max_attempts,
                        "connect_timeout": connect_timeout, "read_timeout": read_timeout})
                except Exception:
                    # A disconnected observer/UI must not replay a model request.
                    pass

        def retry(attempt: int, reason: str) -> bool:
            _check_cancelled(cancel_event)
            if attempt >= max_attempts:
                notify("failed", f"Model request failed: {reason}. Attempted {attempt}/{max_attempts} times.", attempt)
                return False
            _budget.retrying(reason)
            notify("retry_wait", f"Model request: {reason}. Retrying ({attempt + 1}/{max_attempts})...", attempt)
            _wait_before_retry(min(1.5 * attempt, MAX_RETRY_DELAY_SECONDS), cancel_event)
            return True

        # Retries concern model transport only. Tools are executed by the caller
        # after a complete response and must never be replayed here.
        attempt = 1
        continuations = []
        while attempt <= max_attempts:
            _check_cancelled(cancel_event)
            # Pause is a request boundary, not a provider failure. Keep the
            # current messages/tool receipts and resume this same attempt.
            if callable(wait_until_resumed):
                wait_until_resumed()
                _check_cancelled(cancel_event)
            _budget.begin_attempt()
            notify("connecting", f"Connecting to the model ({attempt}/{max_attempts}); connection timeout: {connect_timeout:g}s...", attempt)
            try:
                with build_requests_session(url) as session:
                    with session.post(
                        url,
                        headers=self._headers(),
                        json=payload,
                        timeout=(connect_timeout, read_timeout),
                        stream=True,
                    ) as resp:
                        from backend.services.shared.cancellable_request import close_response
                        _register_abort(lambda response=resp: close_response(response))
                        _check_cancelled(cancel_event)
                        if resp.status_code >= 400:
                            detail = resp.text[:1000]
                            if resp.status_code in {408, 429} or resp.status_code >= 500:
                                last_error = RuntimeError(f"Codex OAuth request failed ({resp.status_code}): {detail}")
                                if retry(attempt, f"HTTP {resp.status_code}"):
                                    attempt += 1
                                    continue
                            else:
                                notify("failed", f"Model request rejected: HTTP {resp.status_code}. Not retried.", attempt)
                            raise RuntimeError(f"Codex OAuth request failed ({resp.status_code}): {detail}")
                        notify("waiting_response", "Connected to the model. Waiting for a response...", attempt)
                        _budget.connected()
                        parsed_response = _parse_responses_stream(
                            resp,
                            on_text_delta=on_text_delta,
                            cancel_event=cancel_event,
                            budget=_budget,
                        )
                        text, response_id = parsed_response
                        last_error = None
                        break
            except InterruptedError:
                raise
            except ResponseNeedsContinuation as exc:
                _check_cancelled(cancel_event)
                continuations.append(exc.response_structure)
                if len(continuations) > MAX_RESPONSE_CONTINUATIONS:
                    raise ResponseContinuationExhausted(continuations) from exc
                # Only complete items may be continued. Never parse commentary as
                # a tool, replay an executed call, or accept a truncated stream.
                payload['input'] = [*payload['input'], *exc.output, {
                    'role': 'user', 'content': [{'type': 'input_text', 'text':
                        'Continue from the existing conversation and completed tool results. '
                        'The last response had no final answer or function call. '
                        'If work remains, issue the next valid function call using the advertised tools; '
                        'otherwise give a final answer (including a real blocker if needed). '
                        'Do not repeat completed operations or treat progress text as an executed tool.'}]}]
                notify('continuing_response',
                       f'Model returned no actionable result. Continuing ({len(continuations)}/{MAX_RESPONSE_CONTINUATIONS}); completed tool results are retained.', attempt)
                continue
            except requests.RequestException as exc:
                _check_cancelled(cancel_event)
                last_error = exc
                reason = ("connection timed out" if isinstance(exc, requests.ConnectTimeout) else
                          "response read timed out" if isinstance(exc, requests.ReadTimeout) else "network connection error")
                if retry(attempt, reason):
                    attempt += 1
                    continue
                raise RuntimeError(f"Codex OAuth request failed after {attempt} attempts: {exc}") from exc
        if last_error is not None:
            raise RuntimeError(f"Codex OAuth request failed: {last_error}")
        message = SimpleNamespace(content=text, tool_calls=None)
        if isinstance(parsed_response, ParsedResponse):
            message.tool_calls = parsed_response.tool_calls or None
            message.responses_output = parsed_response.output
            message.response_diagnostic = parsed_response.diagnostic
            if continuations:
                message.response_diagnostic = {**message.response_diagnostic,
                    'continuation_count': len(continuations), 'continuation_responses': continuations}
        choice = SimpleNamespace(message=message)
        return SimpleNamespace(id=response_id, choices=[choice])


def create_codex_oauth_client(provider: dict[str, Any] | None = None) -> CodexOAuthChatClient:
    return CodexOAuthChatClient(provider)


def codex_oauth_model_catalog(provider: dict[str, Any] | None = None) -> dict[str, Any]:
    """Suggestions only; reading the CLI cache does not prove account access.

    Never return cache instructions, authentication data, or another account's
    cache. New/unknown Model IDs remain usable through the editable selector.
    """
    rows = {model: {"id": model, "label": model, "source": "suggested"} for model in CODEX_MODEL_SUGGESTIONS}
    fetched_at = None
    cache = _provider_auth_file(provider).parent / "models_cache.json"
    try:
        if cache.is_file() and not cache.is_symlink() and cache.stat().st_size <= 16 * 1024 * 1024:
            payload = json.loads(cache.read_text(encoding="utf-8"))
            fetched_at = _clean_text(payload.get("fetched_at"))[:80] or None
            for model in (payload.get("models") or [])[:128]:
                if not isinstance(model, dict) or model.get("visibility") == "hide":
                    continue
                model_id = _clean_text(model.get("slug"))
                # These were retired from ChatGPT-authenticated Codex; don't
                # re-advertise them because an old CLI cache still lists them.
                if not model_id or len(model_id) > 128 or any(c.isspace() for c in model_id) or model_id in CODEX_RETIRED_MODELS:
                    continue
                rows[model_id] = {"id": model_id, "label": _clean_text(model.get("display_name"))[:160] or model_id, "source": "local_cache"}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {"models": list(rows.values()), "cache_fetched_at": fetched_at, "availability_verified": False,
            "recommended_model": DEFAULT_CODEX_MODEL, "retired_models": sorted(CODEX_RETIRED_MODELS),
            "catalog_updated_at": CODEX_CATALOG_UPDATED_AT, "source_url": CODEX_MODELS_SOURCE}


def test_codex_oauth_provider(provider: dict[str, Any] | None = None, *, model: str = "") -> dict[str, Any]:
    provider = provider if isinstance(provider, dict) else {}
    requested_model = _clean_text(model) or DEFAULT_CODEX_MODEL
    try:
        creds = load_codex_oauth_credentials(provider)
        client = create_codex_oauth_client(provider)
        resp = client.chat.completions.create(
            model=requested_model,
            messages=[
                {"role": "system", "content": "You are a minimal connectivity tester."},
                {"role": "user", "content": "Reply with pong only."},
            ],
        )
    except Exception as exc:  # noqa: BLE001 - provider tests should report actionable UI errors
        return _format_codex_oauth_error(exc)
    return {
        "ok": True,
        "checked_via": "codex_oauth.responses",
        "requested_model": requested_model,
        "completion_id": getattr(resp, "id", ""),
        "models_preview": [requested_model],
        "auth_file": creds.get("auth_file"),
    }
