"""Saved models, separate from shared connections and the selected runtime route.

Verification is server-owned and bound to connection/credential identity. Reads
import legacy selections in memory only. No project files or running bindings
are changed. Model inference happens only on explicit verify-and-save.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

from . import user_settings_service as settings
from .model_provider_probe import probe_model_provider, safe_error

CONNECTION_FIELDS = (
    'provider_type', 'base_url', 'api_version', 'api_key_source', 'api_key_env',
    'command', 'oauth_auth_file', 'claude_config_dir',
)
EDITABLE_FIELDS = (*CONNECTION_FIELDS, 'display_name', 'provider_family', 'enabled')


class ModelLibraryConflict(ValueError):
    pass


def _path():
    source = settings._settings_file_path()
    return source.with_name(source.stem + '.models.json')


def _read():
    try:
        value = json.loads(_path().read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'entries': {}, 'hidden': [], 'auth_epochs': {}}
    except (OSError, ValueError) as exc:
        raise ValueError('Saved model records could not be read; no configuration was changed') from exc
    if not isinstance(value, dict) or not isinstance(value.get('entries'), dict):
        raise ValueError('Invalid saved model records; no configuration was changed')
    return value


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _identity(provider):
    kind = provider.get('provider_type')
    if kind == 'claude_code':
        from .claude_code_service import config_dir
        return kind + ':' + str(config_dir(provider).resolve())
    if kind == 'openai_codex_oauth':
        from .codex_cli_service import _provider_auth_file
        return kind + ':' + str(_provider_auth_file(provider).resolve())
    return ''


def _fingerprint(provider_id, provider, library):
    native = provider.get('provider_type') in {'claude_code', 'openai_codex_oauth'}
    return _hash({
        **{key: str(provider.get(key) or '') for key in CONNECTION_FIELDS},
        'credential': _hash('' if native else settings.resolve_provider_api_key(provider_id, provider)),
        'auth_epoch': library.get('auth_epochs', {}).get(_identity(provider), ''),
    })


def invalidate_login(provider):
    """Native token refresh is CLI-owned. Explicit login/logout invalidates shared accounts."""
    identity = _identity(provider)
    if not identity:
        return
    with settings._settings_write_guard():
        library = _read()
        library.setdefault('auth_epochs', {})[identity] = uuid.uuid4().hex
        settings._write_settings_file(_path(), library)


def _entries(config, library):
    entries = deepcopy(library['entries'])
    candidates = [(p, r.get('model')) for r in config['model_routes'].values()
                  if (p := r.get('provider_id'))]
    routed_pairs = set(candidates)
    candidates += [(p, v.get('test_model')) for p, v in config['model_providers'].items()]
    pairs = {(row['provider_id'], row['model']) for row in entries.values()}
    for provider_id, model in candidates:
        if not model or (provider_id, model) in pairs:
            continue
        entry_id = 'legacy_' + _hash([provider_id, model])[:24]
        if entry_id not in library.get('hidden', []) or (provider_id, model) in routed_pairs:
            entries[entry_id] = {'id': entry_id, 'provider_id': provider_id,
                                 'model': model, 'name': model, 'legacy': True}
            pairs.add((provider_id, model))
    return entries


def _usable(result, model):
    result = result or {}
    caps = (result or {}).get('capabilities') or {}
    return (result.get('ok') is True and result.get('requested_model') == model
            and all(caps.get(key) == 'verified' for key in ('authentication', 'chat', 'tool_calls')))


def _snapshot(config, library):
    route = config['model_routes'].get('worker', {})
    rows = []
    for entry in _entries(config, library).values():
        provider = config['model_providers'].get(entry['provider_id'], {})
        verification = entry.get('verification', {})
        valid = bool(provider and verification.get('fingerprint') ==
                     _fingerprint(entry['provider_id'], provider, library))
        result = verification.get('result') if valid else None
        rows.append({key: value for key, value in entry.items() if key != 'verification'} | {
            'provider_name': provider.get('display_name', entry['provider_id']),
            'provider_type': provider.get('provider_type', ''),
            'enabled': bool(provider.get('enabled')),
            'is_default': route.get('provider_id') == entry['provider_id'] and route.get('model') == entry['model'],
            'verification_status': ('verified' if _usable(result, entry['model']) else 'failed') if valid
                                   else 'stale' if verification else 'not_tested',
            'verified_at': verification.get('checked_at'), 'verification': result,
        })
    return {'models': sorted(rows, key=lambda r: (not r['is_default'], r['name'].lower())),
            'providers': config['model_providers'], 'default_route': route}


def list_models():
    with settings._settings_write_guard():
        return _snapshot(settings.get_app_settings(), _read())


def _text(value, label, maximum=300):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or '\x00' in value:
        raise ValueError('Provide a valid ' + label)
    return value.strip()


def verify_and_save(payload):
    model = _text(payload.get('model'), 'Model ID')
    provider_id = _text(payload.get('provider_id'), 'connection ID', 64)
    if settings._normalize_provider_id(provider_id) != provider_id:
        raise ValueError('Invalid connection ID')
    entry_id = _text(payload['id'], 'saved model ID', 80) if payload.get('id') else 'model_' + uuid.uuid4().hex
    name = _text(payload.get('name') or model, 'model name', 160)
    with settings._settings_write_guard():
        before = settings.get_app_settings()
        library = _read()
        previous = _entries(before, library).get(entry_id)
        if payload.get('id') and not previous:
            raise ModelLibraryConflict('This saved model changed or was removed. Refresh the list.')
        existing = before['model_providers'].get(provider_id, {})
        draft = payload.get('provider', existing)
        if not isinstance(draft, dict):
            raise ValueError('Provide connection settings')
        candidate = {**existing, **{k: draft[k] for k in EDITABLE_FIELDS if k in draft}}
        if candidate.get('provider_type') not in {
            'openai_compatible', 'anthropic', 'azure_openai', 'openai_codex_oauth', 'claude_code', 'gemini',
        }:
            raise ValueError('Select a supported connection protocol')
        if candidate.get('enabled') is False:
            raise ValueError('Enable this connection before verifying a model')
        provider_map = {**before['model_providers'], provider_id: candidate}
        candidate = settings._normalize_settings({'model_providers': provider_map})['model_providers'][provider_id]
        for key in ('api_key', 'clear_api_key'):
            if key == 'api_key' and (candidate.get('api_key_source') != 'secret' or not str(draft.get(key) or '').strip()):
                continue  # Blank means keep the saved key, never clear it after a successful probe.
            if key in draft:
                candidate[key] = draft[key]
        baseline = _fingerprint(provider_id, existing, library)
        candidate_fingerprint = _fingerprint(provider_id, candidate, library)
        key = '' if candidate['provider_type'] in {'claude_code', 'openai_codex_oauth'} else settings.resolve_provider_api_key(provider_id, candidate)
    # Never hold the settings lock while waiting for a model.
    try:
        result = probe_model_provider(candidate, key, model, test_vision=payload.get('test_vision') is True)
    except Exception as exc:
        result = {'ok': False, 'requested_model': model, 'error': safe_error(exc, key)}
    if not _usable(result, model):
        # A failed re-test of the SAME saved connection/model must not leave a
        # green historical badge. Unsaved credential edits never invalidate an
        # unrelated, previously verified connection.
        if previous and previous['model'] == model and previous['provider_id'] == provider_id:
            with settings._settings_write_guard():
                config, latest = settings.get_app_settings(), _read()
                if (candidate_fingerprint == baseline
                        and _fingerprint(provider_id, config['model_providers'].get(provider_id, {}), latest) == baseline
                        and _entries(config, latest).get(entry_id) == previous):
                    latest['entries'][entry_id] = {**previous, 'verification': {
                        'checked_at': datetime.now(timezone.utc).isoformat(), 'fingerprint': baseline, 'result': result}}
                    settings._write_settings_file(_path(), latest)
        return {'saved': False, 'result': result}
    with settings._settings_write_guard():
        current, library = settings.get_app_settings(), _read()
        if (current['model_providers'].get(provider_id, {}) != existing
                or _fingerprint(provider_id, current['model_providers'].get(provider_id, {}), library) != baseline
                or _fingerprint(provider_id, candidate, library) != candidate_fingerprint
                or _entries(current, library).get(entry_id) != previous):
            raise ModelLibraryConflict('Connection, credentials or model changed during verification. Retry with the current settings.')
        library['entries'] = _entries(current, library)
        duplicates = [e for e in _entries(current, library).values()
                      if e['provider_id'] == provider_id and e['model'] == model and e['id'] != entry_id]
        if duplicates:
            if previous:
                raise ModelLibraryConflict('This model is already saved under this connection. Edit that entry instead.')
            entry_id = duplicates[0]['id']
        if entry_id.startswith('legacy_'):
            # Imported IDs describe a particular provider/model pair. Give a
            # saved entry its own identity so editing it cannot overwrite a
            # still-selected legacy default on the next read.
            library['entries'].pop(entry_id, None)
            library['hidden'] = sorted(set(library.get('hidden', [])) | {entry_id})
            entry_id = 'model_' + uuid.uuid4().hex
        if entry_id not in library['entries'] and len(library['entries']) >= 200:
            raise ValueError('At most 200 saved models are supported')
        providers = {**current['model_providers'], provider_id: candidate}
        saved = settings.update_app_settings({'model_providers': providers}, _lock_held=True)
        provider = saved['model_providers'][provider_id]
        library['entries'][entry_id] = {
            'id': entry_id, 'name': name, 'provider_id': provider_id, 'model': model,
            'verification': {'checked_at': datetime.now(timezone.utc).isoformat(),
                             'fingerprint': _fingerprint(provider_id, provider, library), 'result': result},
        }
        settings._write_settings_file(_path(), library)
        return {'saved': True, 'result': result, **_snapshot(saved, library)}


def set_default(entry_id):
    with settings._settings_write_guard():
        config, library = settings.get_app_settings(), _read()
        entry = _entries(config, library).get(entry_id)
        if not entry:
            raise ValueError('Saved model not found')
        row = next(row for row in _snapshot(config, library)['models'] if row['id'] == entry_id)
        if row['verification_status'] != 'verified' or not row['enabled']:
            raise ModelLibraryConflict('Verify and save this model with its current connection before setting it as default.')
        library['entries'] = _entries(config, library)
        settings._write_settings_file(_path(), library)
        routes = deepcopy(config['model_routes'])
        routes['worker'] = {**routes.get('worker', {}), 'provider_id': entry['provider_id'],
                            'model': entry['model'], 'enabled': True}
        config = settings.update_app_settings({'model_routes': routes}, _lock_held=True)
        return _snapshot(config, library)


def set_default_enabled(enabled):
    if not isinstance(enabled, bool):
        raise ValueError('Provide an enabled boolean')
    with settings._settings_write_guard():
        config, library = settings.get_app_settings(), _read()
        routes = deepcopy(config['model_routes'])
        routes['worker']['enabled'] = enabled
        config = settings.update_app_settings({'model_routes': routes}, _lock_held=True)
        return _snapshot(config, library)


def remove_model(entry_id):
    with settings._settings_write_guard():
        config, library = settings.get_app_settings(), _read()
        entry = _entries(config, library).get(entry_id)
        if not entry:
            raise ValueError('Saved model not found')
        route = config['model_routes'].get('worker', {})
        if route.get('provider_id') == entry['provider_id'] and route.get('model') == entry['model']:
            raise ModelLibraryConflict('Set another model as default before removing the current default.')
        library['entries'] = _entries(config, library)
        library['entries'].pop(entry_id, None)
        hidden = set(library.get('hidden', []))
        hidden.update([entry_id, 'legacy_' + _hash([entry['provider_id'], entry['model']])[:24]])
        library['hidden'] = sorted(hidden)
        settings._write_settings_file(_path(), library)
        return _snapshot(config, library)
