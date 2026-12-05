"""Small provider catalog. Endpoint/protocol metadata is not an auth profile.

Inspired by OpenClaw's separation of provider definitions, credentials, and
the primary provider/model reference. Suggestions are never proof of access.
"""
from copy import deepcopy


PRESETS = {
    "codex": {
        "label": "OpenAI Codex OAuth", "provider_type": "openai_codex_oauth",
        "base_url": "https://chatgpt.com/backend-api/codex", "api_key_env": "",
        "models": [], "auth": "oauth",
    },
    "openai": {
        "label": "OpenAI API", "provider_type": "openai_compatible",
        "base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY",
        "models": [], "auth": "api_key",
    },
    "openrouter": {
        "label": "OpenRouter", "provider_type": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY",
        "models": [], "auth": "api_key",
    },
    "deepseek": {
        "label": "DeepSeek", "provider_type": "openai_compatible",
        "base_url": "https://api.deepseek.com", "api_key_env": "DEEPSEEK_API_KEY",
        "models": ["deepseek-flash", "deepseek-v4-pro"], "auth": "api_key",
    },
    "anthropic": {
        "label": "Claude API", "provider_type": "anthropic",
        "base_url": "https://api.anthropic.com/v1", "api_key_env": "ANTHROPIC_API_KEY",
        "models": ["claude-sonnet-4-6", "claude-opus-4-6"], "auth": "api_key",
    },
    "gemini": {
        "label": "Google Gemini API", "provider_type": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key_env": "GEMINI_API_KEY", "models": [], "auth": "api_key",
    },
    "siliconflow": {
        "label": "SiliconFlow", "provider_type": "openai_compatible",
        "base_url": "https://api.siliconflow.cn/v1", "api_key_env": "SILICONFLOW_API_KEY",
        "models": [], "auth": "api_key",
    },
    "bailian": {
        "label": "Alibaba Cloud Bailian / Qwen", "provider_type": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key_env": "DASHSCOPE_API_KEY",
        "models": [], "auth": "api_key",
    },
    "zhipu": {
        "label": "Zhipu GLM", "provider_type": "openai_compatible",
        "base_url": "https://open.bigmodel.cn/api/paas/v4", "api_key_env": "ZHIPUAI_API_KEY",
        "models": [], "auth": "api_key",
    },
    "moonshot": {
        "label": "Moonshot Kimi", "provider_type": "openai_compatible",
        "base_url": "https://api.moonshot.cn/v1", "api_key_env": "MOONSHOT_API_KEY",
        "models": [], "auth": "api_key",
    },
    "claude_code": {
        "label": "Claude Code login", "provider_type": "claude_code",
        "base_url": "", "api_key_env": "", "models": ["sonnet", "opus", "haiku"],
        "auth": "cli",
    },
    "custom": {
        "label": "Custom OpenAI-compatible API", "provider_type": "openai_compatible",
        "base_url": "", "api_key_env": "", "models": [], "auth": "api_key",
    },
}


def catalog():
    return [{"id": key, **deepcopy(value)} for key, value in PRESETS.items()]


def provider_family(provider):
    kind = provider.get("provider_type")
    if kind == "openai_codex_oauth":
        return "codex"
    if kind == "anthropic":
        return "anthropic"
    if kind == "claude_code":
        return "claude_code"
    if kind == "gemini":
        return "gemini"
    family = str(provider.get("provider_family") or "").strip()
    if family in PRESETS:
        return family
    from urllib.parse import urlsplit
    try:
        host = urlsplit(str(provider.get("base_url") or "")).hostname or ""
    except ValueError:
        host = ""
    return {"api.openai.com": "openai", "openrouter.ai": "openrouter",
            "api.deepseek.com": "deepseek", "api.anthropic.com": "anthropic",
            "generativelanguage.googleapis.com": "gemini", "api.siliconflow.cn": "siliconflow",
            "dashscope.aliyuncs.com": "bailian", "open.bigmodel.cn": "zhipu",
            "api.moonshot.cn": "moonshot"}.get(host, "custom")


def missing_base_url(provider):
    """True for an API-key connection that names no endpoint.

    The OpenAI SDK silently falls back to api.openai.com when no base URL is
    given, which would send another provider's key to OpenAI. Only a connection
    explicitly declared as OpenAI may rely on that default.
    """
    kind = str(provider.get("provider_type") or "openai_compatible").strip().lower()
    if kind not in {"openai_compatible", "azure_openai"} or str(provider.get("base_url") or "").strip():
        return False
    return kind == "azure_openai" or str(provider.get("provider_family") or "").strip() != "openai"


BASE_URL_REQUIRED = ("Enter the provider's Base URL first (for example https://api.example.com/v1). "
                     "No request was sent and the API key was not used.")


def suggestions(provider):
    return list(PRESETS[provider_family(provider)]["models"])
