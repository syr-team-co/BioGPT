from backend.services.shared.codex_cli_service import _extract_urls
from backend.services.shared.update_service import _sanitize_git_output


def test_sanitize_git_output_redacts_github_tokens():
    raw = "fatal: could not read Password for 'https://ghp_863l78631@github.com': terminal prompts disabled"

    sanitized = _sanitize_git_output(raw)

    assert "ghp_863l78631" not in sanitized
    assert "https://***@github.com" in sanitized


def test_sanitize_git_output_redacts_standalone_tokens():
    raw = "remote rejected token ghp_abcdefghijklmnopqrstuvwxyz0123456789"

    sanitized = _sanitize_git_output(raw)

    assert "abcdefghijklmnopqrstuvwxyz" not in sanitized
    assert "ghp_***" in sanitized


def test_extract_urls_from_codex_login_output():
    text = "Open https://auth.openai.com/device?user_code=ABC-123, then continue."

    assert _extract_urls(text) == ["https://auth.openai.com/device?user_code=ABC-123"]
