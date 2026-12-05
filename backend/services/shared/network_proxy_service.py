from __future__ import annotations

import ipaddress
import os
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
import requests

from backend.services.shared.user_settings_service import (
    get_network_proxy_settings,
    mask_proxy_url,
    normalize_proxy_url,
)

_PROXY_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def _clean_host(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    elif text.count(":") == 1:
        host, port = text.rsplit(":", 1)
        if port.isdigit():
            text = host
    return text.lstrip(".")


def _host_matches(host: str, rule: str) -> bool:
    clean_host = _clean_host(host)
    clean_rule = _clean_host(rule)
    if not clean_host or not clean_rule:
        return False
    if clean_rule == "*":
        return True
    try:
        network = ipaddress.ip_network(clean_rule, strict=False)
        return ipaddress.ip_address(clean_host) in network
    except ValueError:
        pass
    return clean_host == clean_rule or clean_host.endswith(f".{clean_rule}")


def should_bypass_proxy(target_url: str, bypass_hosts: list[str] | None = None) -> bool:
    try:
        host = urlsplit(str(target_url or "").strip()).hostname or ""
    except ValueError:
        return False
    return any(_host_matches(host, rule) for rule in (bypass_hosts or []))


def get_effective_proxy(target_url: str = "", *, for_worker: bool = False) -> str:
    settings = get_network_proxy_settings(include_secret=True)
    if not bool(settings.get("enabled")):
        return ""
    if for_worker and not bool(settings.get("apply_to_workers", True)):
        return ""
    proxy_url = str(settings.get("proxy_url") or "").strip()
    if not proxy_url:
        return ""
    if target_url and should_bypass_proxy(target_url, settings.get("bypass_hosts") or []):
        return ""
    return proxy_url


def build_httpx_client(target_url: str = "") -> httpx.Client:
    proxy_url = get_effective_proxy(target_url)
    return httpx.Client(proxy=proxy_url or None, trust_env=False)


def build_requests_session(target_url: str = "") -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    proxy_url = get_effective_proxy(target_url)
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    return session


def apply_network_proxy_to_environment(
    environment: dict[str, str] | None = None,
    *,
    for_worker: bool = False,
) -> dict[str, str]:
    env = dict(environment if environment is not None else os.environ)
    for key in _PROXY_KEYS:
        env.pop(key, None)
    settings = get_network_proxy_settings(include_secret=True)
    proxy_url = get_effective_proxy(for_worker=for_worker)
    if not proxy_url:
        return env
    bypass = ",".join(str(item) for item in settings.get("bypass_hosts") or [] if str(item).strip())
    env.update(
        {
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
            "NO_PROXY": bypass,
            "no_proxy": bypass,
        }
    )
    return env


def get_worker_proxy_environment(*, include_disabled: bool = False) -> dict[str, str]:
    settings = get_network_proxy_settings(include_secret=True)
    proxy_url = get_effective_proxy(for_worker=True)
    if not proxy_url:
        if include_disabled:
            return {key: "" for key in _PROXY_KEYS}
        return {}
    bypass = ",".join(str(item) for item in settings.get("bypass_hosts") or [] if str(item).strip())
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "NO_PROXY": bypass,
        "no_proxy": bypass,
        # Do not let a proxy baked into an older image bypass this setting.
        "ALL_PROXY": "",
        "all_proxy": "",
    }


def test_proxy_connection(proxy_url: str = "") -> dict[str, Any]:
    candidate = normalize_proxy_url(proxy_url) if str(proxy_url or "").strip() else get_network_proxy_settings(
        include_secret=True
    ).get("proxy_url", "")
    candidate = normalize_proxy_url(candidate)
    if not candidate:
        raise ValueError("Enter or save an HTTP/HTTPS proxy URL first")

    target_url = "https://example.com/"
    session = requests.Session()
    session.trust_env = False
    session.proxies.update({"http": candidate, "https": candidate})
    started = time.monotonic()
    try:
        response = session.get(target_url, timeout=(5, 12), allow_redirects=True)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if response.status_code >= 500:
            raise RuntimeError(f"Proxy returned HTTP {response.status_code}")
        return {
            "ok": True,
            "proxy_url_masked": mask_proxy_url(candidate),
            "target_url": target_url,
            "status_code": response.status_code,
            "elapsed_ms": elapsed_ms,
        }
    except requests.RequestException as exc:
        safe_message = str(exc).replace(candidate, mask_proxy_url(candidate))
        raise RuntimeError(safe_message) from exc
    finally:
        session.close()
