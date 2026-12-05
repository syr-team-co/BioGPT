"""Settings snapshots are read-only; writes share a cross-process transaction lock."""
import multiprocessing

import pytest

from backend.services.shared import user_settings_service as settings


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv('SYRBIO_SETTINGS_PATH', str(tmp_path / 'settings.json'))
    monkeypatch.setenv('SYRBIO_SECRETS_PATH', str(tmp_path / 'secrets.json'))
    return tmp_path


def _delayed_reader(ready, release):
    normalize = settings._normalize_settings
    def delayed(value):
        ready.set()
        assert release.wait(10)
        return normalize(value)
    settings._normalize_settings = delayed
    settings.get_app_settings()


def _patch(patch, start, done):
    assert start.wait(10)
    settings.update_app_settings(patch)
    done.set()


def _hold_guard(ready, release):
    with settings._settings_write_guard():
        ready.set()
        assert release.wait(10)


def test_existing_settings_reads_never_rewrite_or_reset_proxy(isolated, monkeypatch):
    settings.update_app_settings({'network_proxy': {'enabled': True, 'proxy_url': 'http://proxy.test:7890'}})
    path = isolated / 'settings.json'
    before = path.read_bytes(), path.stat().st_mtime_ns
    monkeypatch.setattr(settings, '_write_settings_file', lambda *a: pytest.fail('GET must not write settings'))
    for _ in range(10):
        assert settings.get_app_settings()['network_proxy']['enabled']
    assert before == (path.read_bytes(), path.stat().st_mtime_ns)


def test_delayed_reader_cannot_overwrite_a_newer_proxy_toggle(isolated):
    settings.update_app_settings({'network_proxy': {'enabled': False, 'proxy_url': 'http://proxy.test:7890'}})
    ctx = multiprocessing.get_context('spawn')
    ready, release = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_delayed_reader, args=(ready, release))
    child.start()
    try:
        assert ready.wait(10)
        settings.update_app_settings({'network_proxy': {'enabled': True}})
    finally:
        release.set()
        child.join(10)
        if child.is_alive(): child.terminate(); child.join()
    assert child.exitcode == 0
    assert settings.get_network_proxy_settings()['enabled']


def test_writes_wait_for_other_process_and_preserve_unrelated_fields(isolated):
    settings.update_app_settings({'network_proxy': {
        'enabled': True, 'proxy_url': 'http://proxy.test:7890', 'apply_to_workers': False,
        'bypass_hosts': ['custom.internal'],
    }})
    ctx = multiprocessing.get_context('spawn')
    ready, release, start, done = (ctx.Event() for _ in range(4))
    holder = ctx.Process(target=_hold_guard, args=(ready, release))
    writer = ctx.Process(target=_patch, args=({'worker_resources': {'memory_limit_gb': 17}}, start, done))
    holder.start()
    writer_started = False
    try:
        assert ready.wait(10)
        writer.start(); writer_started = True; start.set()
        assert not done.wait(0.2)
    finally:
        release.set()
        holder.join(10)
        if writer_started: writer.join(10)
        for child in (holder, writer):
            if child.is_alive(): child.terminate(); child.join()
    assert holder.exitcode == 0 and writer.exitcode == 0 and done.is_set()
    settings.update_app_settings({'network_proxy': {'enabled': False}})
    current = settings.get_app_settings()
    assert current['worker_resources']['memory_limit_gb'] == 17
    proxy = current['network_proxy']
    assert not proxy['enabled'] and not proxy['apply_to_workers'] and 'custom.internal' in proxy['bypass_hosts']
    assert settings.get_network_proxy_settings(include_secret=True)['proxy_url'] == 'http://proxy.test:7890'


def test_invalid_settings_are_not_silently_replaced_with_defaults(isolated):
    path = isolated / 'settings.json'
    path.write_text('{broken', encoding='utf-8')
    with pytest.raises(ValueError, match='not changed'):
        settings.get_app_settings()
    with pytest.raises(ValueError, match='not changed'):
        settings.update_app_settings({'network_proxy': {'enabled': False}})
    assert path.read_text() == '{broken'


def test_proxy_rejected_clear_keeps_secret_and_change_logs_are_secret_free(isolated, caplog):
    url = 'http://user:fixture-password@proxy.test:7890'
    with caplog.at_level('INFO'):
        settings.update_app_settings({'network_proxy': {'enabled': True, 'proxy_url': url}})
    with pytest.raises(ValueError, match='proxy URL'):
        settings.update_app_settings({'network_proxy': {'clear_proxy_url': True}})
    assert settings.get_network_proxy_settings(include_secret=True)['proxy_url'] == url
    assert settings.get_network_proxy_settings()['enabled']
    assert 'proxy_enabled=False->True' in caplog.text
    assert url not in caplog.text and 'fixture-password' not in caplog.text
