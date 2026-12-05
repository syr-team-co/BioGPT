"""Codex ChatGPT-login candidates, not API availability or account access.

Reviewed 2026-10-30 against https://learn.chatgpt.com/docs/models.
Keep this separate from API-key model discovery and persisted Run bindings.
"""

DEFAULT_CODEX_MODEL = "gpt-6.1-sol"
CODEX_MODEL_SUGGESTIONS = (
    DEFAULT_CODEX_MODEL,
    "gpt-6-astra",
    "gpt-6.1-terra",
    "gpt-6-luna",
    "gpt-6-sol",
)
CODEX_RETIRED_MODELS = frozenset({
    "gpt-5.5", "gpt-5.4", "gpt-5.4-mini", "gpt-5.3-codex-spark",
})
CODEX_MODELS_SOURCE = "https://learn.chatgpt.com/docs/models#gp-t-55-retirement"
CODEX_CATALOG_UPDATED_AT = "2026-10-30"


class CodexModelUnavailableError(RuntimeError):
    """Safe, actionable error for a known retired ChatGPT-login model."""


def validate_codex_model(model: str) -> None:
    if model in CODEX_RETIRED_MODELS:
        raise CodexModelUnavailableError(
            f"Model '{model}' has retired from Codex with ChatGPT sign-in. "
            f"In Settings, verify an available model (recommended: {DEFAULT_CODEX_MODEL}), "
            "then select Use this model and Save. No automatic model switch was made. "
            "This retirement does not apply to OpenAI API-key access."
        )
