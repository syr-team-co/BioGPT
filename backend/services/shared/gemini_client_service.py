"""Gemini API-key transport through Google's documented compatibility endpoint.

BioGPT still owns tools, files, cancellation and Run checkpoints. This is not
Gemini CLI/OAuth and does not start a provider agent or invent CLI resume IDs.
Signed tool/message metadata is carried by the shared native-tool protocol.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlsplit

from openai import OpenAI

from .network_proxy_service import build_httpx_client

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


def is_gemini_endpoint(base_url):
    try:
        return urlsplit(str(base_url or '')).hostname == 'generativelanguage.googleapis.com'
    except ValueError:
        return False


def compatibility_base_url(base_url):
    value = str(base_url or DEFAULT_BASE_URL).strip().rstrip('/')
    parsed = urlsplit(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc or parsed.query or parsed.fragment or parsed.username:
        raise ValueError('Provide a Gemini compatibility Base URL without credentials or query parameters')
    if is_gemini_endpoint(value) and parsed.path.rstrip('/') in {'', '/v1beta', '/v1'}:
        value += ('/v1beta' if not parsed.path else '') + '/openai'
    return value + '/'


def _model_id(value):
    # The Google catalog may use resource names; chat/completions takes the ID.
    return str(value or '').strip().removeprefix('models/')


def completion_options(kwargs):
    options = deepcopy(kwargs)
    options['model'] = _model_id(options.get('model'))
    if not options['model']:
        raise ValueError('Select a Gemini Model ID first')
    for message in options.get('messages', []):
        if message.get('role') == 'developer':
            message['role'] = 'system'
    # Older installed SDKs do not declare reasoning_effort, even though Google's
    # endpoint supports it. extra_body sends the same JSON without dropping the
    # caller's choice or requiring an unrelated global SDK upgrade.
    if 'reasoning_effort' in options:
        extra = options.setdefault('extra_body', {})
        effort = options.pop('reasoning_effort')
        if 'reasoning_effort' in extra and extra['reasoning_effort'] != effort:
            raise ValueError('Conflicting Gemini reasoning_effort settings')
        extra['reasoning_effort'] = effort
    if 'max_completion_tokens' in options:
        limit = options.pop('max_completion_tokens')
        if 'max_tokens' in options and options['max_tokens'] != limit:
            raise ValueError('Conflicting Gemini output token limits')
        options['max_tokens'] = limit
    # Do not tune thinking or temperature globally: let the selected model use
    # its own defaults, and preserve explicit caller choices.
    return options


class GeminiClient:
    supports_native_tools = True
    # Probes include thinking tokens; 1024 can truncate an otherwise valid reply.
    probe_max_tokens = 8192
    verification_tool_rounds = 2

    def __init__(self, *, api_key, base_url=None, http_client=None, timeout=None, max_retries=2):
        if not str(api_key or '').strip():
            raise ValueError('Gemini API key is missing; use a Google AI Studio API key')
        self.api_key = api_key
        self.base_url = compatibility_base_url(base_url)
        self._client = OpenAI(api_key=api_key, base_url=self.base_url,
            http_client=http_client or build_httpx_client(self.base_url),
            timeout=timeout if timeout is not None else 180, max_retries=max_retries)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.models = SimpleNamespace(list=self.list_models)

    def create(self, **kwargs):
        # Keep the SDK stream intact, including close(), extras and HTTP errors.
        return self._client.chat.completions.create(**completion_options(kwargs))

    def list_models(self):
        result = self._client.models.list()
        return SimpleNamespace(data=[SimpleNamespace(id=_model_id(item.id)) for item in result.data])

    def with_options(self, **kwargs):
        # SDK options/cancellation use a request-owned HTTP client. Never replace
        # the shared instance or discard its Gemini-specific behavior.
        clone = object.__new__(GeminiClient)
        clone.api_key, clone.base_url = self.api_key, self.base_url
        clone._client = self._client.with_options(**kwargs)
        clone.chat = SimpleNamespace(completions=SimpleNamespace(create=clone.create))
        clone.models = SimpleNamespace(list=clone.list_models)
        return clone

    def close(self):
        self._client.close()
