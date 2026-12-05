"""Native Anthropic Messages transport with our existing completion interface.

This is an API-key adapter, not a Claude subscription/OAuth token importer.
All tools still run in BioGPT's loop, Runtime, and File Service. No second agent
loop or provider-owned shell is introduced. HTTP clients remain cancellable.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
from openai import APIStatusError, AuthenticationError, RateLimitError

from .network_proxy_service import build_httpx_client


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    result = []
    for part in content or []:
        kind = part.get("type")
        if kind in {"text", "input_text"}:
            result.append({"type": "text", "text": str(part.get("text") or "")})
        elif kind == "image_url":
            image = part.get("image_url") or {}
            url = image if isinstance(image, str) else image.get("url", "")
            if url.startswith("data:"):
                header, data = url.split(",", 1)
                if not header.endswith(";base64"):
                    raise ValueError("Claude images require base64 data URLs")
                source = {"type": "base64", "media_type": header[5:-7], "data": data}
            else:
                source = {"type": "url", "url": url}
            result.append({"type": "image", "source": source})
        else:
            raise ValueError("Unsupported Claude input content type: " + str(kind))
    return result


def messages_body(kwargs):
    messages, system = [], []
    for item in kwargs.get("messages", []):
        role = item.get("role")
        if role in {"system", "developer"}:
            system.extend(_blocks(item.get("content")))
            continue
        if role == "tool":
            role = "user"
            content = [{"type": "tool_result", "tool_use_id": item["tool_call_id"],
                        "content": _blocks(item.get("content")) or ""}]
        elif role in {"user", "assistant"}:
            content = _blocks(item.get("content"))
            for call in item.get("tool_calls") or []:
                fn = call["function"]
                args = fn.get("arguments", "{}")
                content.append({"type": "tool_use", "id": call["id"], "name": fn["name"],
                                "input": json.loads(args) if isinstance(args, str) else args})
        else:
            raise ValueError("Unsupported Claude message role: " + str(role))
        if content:
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"].extend(content)
            else:
                messages.append({"role": role, "content": content})
    body = {"model": kwargs["model"], "messages": messages,
            "max_tokens": kwargs.get("max_tokens", kwargs.get("max_completion_tokens", 8192))}
    if kwargs.get("response_format", {}).get("type") == "json_object":
        system.append({"type": "text", "text": "Return only a valid JSON object, without Markdown fences."})
    if system:
        body["system"] = system
    for key in ("temperature", "top_p", "stream", "metadata"):
        if key in kwargs:
            body[key] = kwargs[key]
    if kwargs.get("stop"):
        body["stop_sequences"] = kwargs["stop"] if isinstance(kwargs["stop"], list) else [kwargs["stop"]]
    if kwargs.get("tools"):
        body["tools"] = [{"name": tool["function"]["name"],
                          "description": tool["function"].get("description", ""),
                          "input_schema": tool["function"].get("parameters", {"type": "object"})}
                         for tool in kwargs["tools"]]
        choice = kwargs.get("tool_choice", "auto")
        body["tool_choice"] = ({"type": "tool", "name": choice["function"]["name"]}
                               if isinstance(choice, dict) else
                               {"type": {"required": "any"}.get(choice, choice)})
    return body


def _completion(data):
    text, calls = [], []
    for block in data.get("content", []):
        if block.get("type") == "text":
            text.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append(SimpleNamespace(id=block["id"], type="function", function=SimpleNamespace(
                name=block["name"], arguments=json.dumps(block.get("input", {}), ensure_ascii=False))))
    finish = "length" if data.get("stop_reason") == "max_tokens" else "tool_calls" if calls else "stop"
    return SimpleNamespace(id=data.get("id", ""), model=data.get("model", ""),
        choices=[SimpleNamespace(message=SimpleNamespace(role="assistant", content="".join(text), tool_calls=calls or None),
                                 finish_reason=finish)], usage=data.get("usage", {}))


class _MessageStream:
    """Close the HTTP response, not a generator executing in another thread."""
    def __init__(self, factory):
        self.closed, self.response = False, None
        self.iterator = factory(self)

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        return next(self.iterator)

    def close(self):
        self.closed = True
        if self.response is not None:
            self.response.close()


class AnthropicClient:
    def __init__(self, *, api_key, base_url, http_client=None, timeout=None):
        if not api_key:
            raise ValueError("Claude API key is missing; configure an Anthropic API key, not a subscription token")
        self.api_key, self.base_url = api_key, base_url.rstrip("/")
        self.timeout = timeout or httpx.Timeout(180, connect=10)
        self.http_client = http_client or build_httpx_client(self.base_url)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.models = SimpleNamespace(list=self.list_models)

    def with_options(self, *, http_client=None, timeout=None, **kwargs):
        return AnthropicClient(api_key=self.api_key, base_url=self.base_url,
                               http_client=http_client or self.http_client, timeout=timeout or self.timeout)

    def close(self):
        self.http_client.close()

    def _headers(self):
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}

    @staticmethod
    def _check(response):
        if response.is_error:
            try:
                body = response.json()
            except ValueError:
                body = {}
            error = body.get("error", {})
            message = error.get("message", "Claude API request failed")
            cls = AuthenticationError if response.status_code in {401, 403} else RateLimitError if response.status_code == 429 else APIStatusError
            raise cls(message=message, response=response, body=body)

    def list_models(self):
        response = self.http_client.get(self.base_url + "/models", headers=self._headers(), timeout=self.timeout)
        self._check(response)
        return SimpleNamespace(data=[SimpleNamespace(**item) for item in response.json().get("data", [])])

    def create(self, **kwargs):
        body = messages_body(kwargs)
        if body.get("stream"):
            return _MessageStream(lambda stream: self._stream(body, stream))
        response = self.http_client.post(self.base_url + "/messages", headers=self._headers(), json=body, timeout=self.timeout)
        self._check(response)
        return _completion(response.json())

    def _stream(self, body, stream):
        with self.http_client.stream("POST", self.base_url + "/messages", headers=self._headers(), json=body, timeout=self.timeout) as response:
            stream.response = response
            if stream.closed:
                return
            if response.is_error:
                response.read()
                self._check(response)
            tool_indexes = {}
            for line in response.iter_lines():
                if stream.closed:
                    return
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:].strip())
                kind, delta = event.get("type"), SimpleNamespace(content=None, tool_calls=None)
                finish = None
                if kind == "content_block_start" and event["content_block"].get("type") == "tool_use":
                    block = event["content_block"]
                    index = tool_indexes.setdefault(event["index"], len(tool_indexes))
                    delta.tool_calls = [SimpleNamespace(index=index, id=block["id"], type="function",
                        function=SimpleNamespace(name=block["name"], arguments=""))]
                elif kind == "content_block_delta":
                    value = event["delta"]
                    if value.get("type") == "text_delta":
                        delta.content = value.get("text", "")
                    elif value.get("type") == "input_json_delta":
                        delta.tool_calls = [SimpleNamespace(index=tool_indexes[event["index"]], id=None,
                            function=SimpleNamespace(name=None, arguments=value.get("partial_json", "")))]
                    else:
                        continue
                elif kind == "message_delta":
                    finish = {"tool_use": "tool_calls", "max_tokens": "length"}.get(event["delta"].get("stop_reason"), "stop")
                elif kind == "error":
                    raise RuntimeError("Claude stream error: " + str(event.get("error", {}).get("message", "unknown")))
                else:
                    continue
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)])
