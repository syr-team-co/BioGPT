"""Saved models use synthetic probes and isolated settings, never real accounts."""
from copy import deepcopy
import json

import pytest

from test_model_provider_settings import api, isolated
from backend.services.shared import model_library_service as library
from backend.services.shared import user_settings_service as settings
from backend.services.shared import openai_client_service as clients


@pytest.fixture
def probe(monkeypatch):
    calls = []
    def verify(provider, key, model, **kwargs):
        calls.append((deepcopy(provider), key, model, kwargs))
        return {'ok': True, 'requested_model': model, 'tool_protocol': 'native',
                'capabilities': {'authentication': 'verified', 'chat': 'verified',
                                 'tool_calls': 'verified', 'vision': 'not_tested'}}
    monkeypatch.setattr(library, 'probe_model_provider', verify)
    return calls


def payload(model='model-a', provider_id='claude'):
    return {'provider_id': provider_id, 'model': model, 'name': 'My ' + model,
            'provider': {'display_name': 'Claude API', 'provider_type': 'anthropic',
                         'base_url': 'https://api.anthropic.com/v1', 'api_key_source': 'secret',
                         'api_key': 'fixture-key-not-public', 'enabled': True}}


def save(client, model='model-a', **changes):
    body = payload(model)
    body.update(changes)
    response = client.post('/api/settings/models/verify-and-save', json=body)
    assert response.status_code == 200, response.get_json()
    result = response.get_json()['data']
    assert result['saved'], result
    return result, next(m for m in result['models'] if m['model'] == model)


def test_existing_default_import_is_read_only_not_claimed_verified(isolated):
    client = api()
    before = settings.get_app_settings()['model_routes']
    result = client.get('/api/settings/models').get_json()['data']
    current = next(m for m in result['models'] if m['is_default'])
    assert current['model'] == before['worker']['model']
    assert current['verification_status'] == 'not_tested' and current['legacy']
    assert not library._path().exists()
    assert settings.get_app_settings()['model_routes'] == before


def test_multiple_models_per_connection_survive_reload_without_switching_default(isolated, probe):
    client = api()
    before = settings.get_app_settings()['model_routes']
    first, a = save(client)
    second, b = save(client, 'model-b', provider={**first['providers']['claude'], 'api_key': ''})
    assert a['id'] != b['id']
    assert len([m for m in second['models'] if m['provider_id'] == 'claude']) == 2
    loaded = client.get('/api/settings/models').get_json()['data']
    assert all(m['verification_status'] == 'verified' for m in loaded['models'] if m['provider_id'] == 'claude')
    assert probe[-1][1] == 'fixture-key-not-public'
    assert settings.resolve_provider_api_key('claude', loaded['providers']['claude']) == 'fixture-key-not-public'
    assert settings.get_app_settings()['model_routes'] == before
    assert 'fixture-key-not-public' not in json.dumps(loaded)
    assert 'fingerprint' not in json.dumps(loaded)
    assert 'fixture-key-not-public' not in library._path().read_text()


def test_default_is_saved_in_one_request_and_frozen_runs_keep_their_binding(isolated, probe, monkeypatch):
    client = api()
    legacy = next(m for m in client.get('/api/settings/models').get_json()['data']['models'] if m['is_default'])
    _, a = save(client)
    response = client.post('/api/settings/models/' + a['id'] + '/default')
    assert response.status_code == 200
    assert settings.resolve_model_route('worker')['model'] == 'model-a'
    frozen = clients.snapshot_model_route('worker')
    _, b = save(client, 'model-b')
    client.post('/api/settings/models/' + b['id'] + '/default')
    assert settings.resolve_model_route('worker')['model'] == 'model-b'
    assert any(m['id'] == legacy['id'] for m in client.get('/api/settings/models').get_json()['data']['models']), 'Switching defaults must retain the imported previous model'
    monkeypatch.setattr(clients, '_build_client_from_provider', lambda *a, **kw: object())
    assert clients.resolve_openai_route('worker', binding=frozen)['model'] == 'model-a'
    assert len(probe) == 2, 'Switching defaults is not another paid model test'


@pytest.mark.parametrize('change', [
    {'api_key': 'changed-key'}, {'base_url': 'https://another.example/v1'},
    {'api_key_source': 'env', 'api_key_env': 'ANOTHER_PROVIDER_KEY'},
    {'provider_type': 'openai_compatible'}, {'api_version': 'different'},
])
def test_connection_changes_invalidate_saved_verification(isolated, probe, change):
    client = api()
    result, a = save(client)
    providers = result['providers']
    providers['claude'].update(change)
    settings.update_app_settings({'model_providers': providers})
    loaded = client.get('/api/settings/models').get_json()['data']
    assert next(m for m in loaded['models'] if m['id'] == a['id'])['verification_status'] == 'stale'
    before = settings.get_app_settings()['model_routes']
    assert client.post('/api/settings/models/' + a['id'] + '/default').status_code == 409
    assert settings.get_app_settings()['model_routes'] == before


def test_verification_cannot_be_forged_in_a_client_payload(isolated, monkeypatch):
    monkeypatch.setattr(library, 'probe_model_provider', lambda *a, **kw: {
        'ok': False, 'requested_model': 'model-a', 'error': 'Tools unavailable'})
    body = {**payload(), 'verification': {'ok': True}, 'verification_status': 'verified'}
    result = api().post('/api/settings/models/verify-and-save', json=body).get_json()['data']
    assert not result['saved']
    assert 'claude' not in settings.get_app_settings()['model_providers']
    assert not library._path().exists()


def test_failed_retest_is_persisted_without_disabling_the_existing_default(isolated, probe, monkeypatch):
    client = api()
    result, a = save(client)
    client.post('/api/settings/models/' + a['id'] + '/default')
    monkeypatch.setattr(library, 'probe_model_provider', lambda *a, **kw: {
        'ok': False, 'requested_model': 'model-a', 'error': 'Temporarily unavailable'})
    response = client.post('/api/settings/models/verify-and-save', json={
        **payload(), 'id': a['id'], 'provider': result['providers']['claude']})
    assert not response.get_json()['data']['saved']
    loaded = client.get('/api/settings/models').get_json()['data']
    row = next(m for m in loaded['models'] if m['id'] == a['id'])
    assert row['verification_status'] == 'failed' and row['is_default']
    assert client.post('/api/settings/models/' + a['id'] + '/default').status_code == 409
    assert settings.get_app_settings()['model_routes']['worker']['model'] == 'model-a'


def test_failed_unsaved_key_does_not_revoke_previous_verified_model(isolated, probe, monkeypatch):
    client = api()
    _, a = save(client)
    monkeypatch.setattr(library, 'probe_model_provider', lambda *a, **kw: {'ok': False})
    client.post('/api/settings/models/verify-and-save', json={
        **payload(), 'id': a['id'], 'provider': {**payload()['provider'], 'api_key': 'wrong-new-key'}})
    loaded = client.get('/api/settings/models').get_json()['data']
    assert next(m for m in loaded['models'] if m['id'] == a['id'])['verification_status'] == 'verified'


def test_delete_only_removes_model_not_shared_credentials_or_default(isolated, probe):
    client = api()
    _, a = save(client)
    _, b = save(client, 'model-b')
    client.post('/api/settings/models/' + a['id'] + '/default')
    assert client.delete('/api/settings/models/' + a['id']).status_code == 409
    assert client.delete('/api/settings/models/' + b['id']).status_code == 200
    loaded = client.get('/api/settings/models').get_json()['data']
    assert not any(m['id'] == b['id'] or m['model'] == 'model-b' for m in loaded['models'])
    assert settings.resolve_provider_api_key('claude', loaded['providers']['claude']) == 'fixture-key-not-public'
    assert settings.get_app_settings()['model_routes']['worker']['model'] == 'model-a'


def test_deleting_legacy_test_model_does_not_resurrect_on_refresh(isolated):
    from test_model_provider_settings import save_api
    client = api()
    save_api(client)
    row = next(m for m in client.get('/api/settings/models').get_json()['data']['models'] if m['model'] == 'fixture-model')
    assert client.delete('/api/settings/models/' + row['id']).status_code == 200
    assert not any(m['model'] == 'fixture-model' for m in client.get('/api/settings/models').get_json()['data']['models'])


def test_duplicate_save_updates_same_entry_not_duplicate_connections(isolated, probe):
    client = api()
    _, a = save(client)
    result, b = save(client)
    assert a['id'] == b['id']
    assert len([m for m in result['models'] if m['provider_id'] == 'claude']) == 1


def test_editing_legacy_default_preserves_old_default_until_explicit_switch(isolated, probe):
    client = api()
    settings.update_app_settings({'model_providers': {'claude': payload()['provider']},
        'model_routes': {'worker': {'provider_id': 'claude', 'model': 'old-model', 'enabled': True}}})
    old = next(m for m in client.get('/api/settings/models').get_json()['data']['models'] if m['is_default'])
    result, new = save(client, 'new-model', id=old['id'])
    assert new['id'] != old['id'] and not new['is_default']
    assert next(m for m in result['models'] if m['is_default'])['model'] == 'old-model'
    assert settings.get_app_settings()['model_routes']['worker']['model'] == 'old-model'


def test_other_settings_and_proxy_are_not_overwritten(isolated, probe):
    settings.update_app_settings({'network_proxy': {'enabled': True, 'proxy_url': 'http://proxy.test:7890'},
                                  'worker_resources': {'memory_limit_gb': 17}})
    client = api()
    _, a = save(client)
    client.post('/api/settings/models/' + a['id'] + '/default')
    result = settings.get_app_settings()
    assert result['network_proxy']['enabled'] and result['worker_resources']['memory_limit_gb'] == 17
    assert settings.get_network_proxy_settings(include_secret=True)['proxy_url'] == 'http://proxy.test:7890'


def test_changes_during_model_request_do_not_save_a_stale_receipt(isolated, probe, monkeypatch):
    client = api()
    saved, a = save(client)
    good = library.probe_model_provider
    def race(*args, **kwargs):
        providers = settings.get_model_provider_settings()
        providers['claude']['base_url'] = 'https://changed.example/v1'
        settings.update_app_settings({'model_providers': providers})
        return good(*args, **kwargs)
    monkeypatch.setattr(library, 'probe_model_provider', race)
    response = client.post('/api/settings/models/verify-and-save', json={
        **payload(), 'id': a['id'], 'provider': saved['providers']['claude']})
    assert response.status_code == 409
    assert settings.get_model_provider_setting('claude')['base_url'] == 'https://changed.example/v1'


@pytest.mark.parametrize('kind,field', [('claude_code', 'claude_config_dir'), ('openai_codex_oauth', 'oauth_auth_file')])
def test_native_login_invalidation_applies_to_connections_sharing_account(isolated, probe, kind, field):
    client = api()
    provider = {'display_name': 'Native', 'provider_type': kind, 'api_key_source': 'none',
                field: str(isolated / 'native-account'), 'enabled': True}
    _, a = save(client, provider=provider)
    _, b = save(client, 'model-b', provider_id='native2', provider=provider)
    assert probe[0][1] == ''
    library.invalidate_login(provider)
    rows = client.get('/api/settings/models').get_json()['data']['models']
    assert all(m['verification_status'] == 'stale' for m in rows if m['id'] in {a['id'], b['id']})


def test_default_enable_switch_persists_without_changing_model(isolated):
    client = api()
    before = settings.get_app_settings()['model_routes']['worker']
    response = client.post('/api/settings/models/default-enabled', json={'enabled': False})
    assert response.status_code == 200
    assert response.get_json()['data']['default_route'] == {**before, 'enabled': False}
    assert client.post('/api/settings/models/default-enabled', json={'enabled': 'false'}).status_code == 400


def test_invalid_or_corrupt_library_is_not_silently_replaced(isolated):
    library._path().write_text('{broken')
    assert api().get('/api/settings/models').status_code == 400
    assert library._path().read_text() == '{broken'
