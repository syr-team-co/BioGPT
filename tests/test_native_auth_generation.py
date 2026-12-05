import json
from types import SimpleNamespace

import pytest

from backend.services.shared import native_auth_generation as auth
from backend.services.shared import native_model_session as sessions
from backend.services.shared.native_process_pool import NativeProcessPool


@pytest.fixture
def auth_state(monkeypatch, tmp_path):
    monkeypatch.setattr(sessions, 'ROOT', tmp_path / 'state')
    return tmp_path


def test_absent_generation_read_is_nonmutating(auth_state):
    assert auth.read_generation('claude_code', auth_state / 'official-home') == '0'
    assert not sessions.ROOT.exists() and not (auth_state / 'official-home').exists()


def test_generation_bumps_are_atomic_scoped_metadata_not_credentials(auth_state):
    home = auth_state / 'official-home'
    home.mkdir()
    credentials = home / '.credentials.json'
    credentials.write_text('PRIVATE-CREDENTIAL-CONTENTS-MUST-NOT-BE-READ')
    first = auth.bump_generation('claude_code', home)
    second = auth.bump_generation('claude_code', home)
    assert first != second and auth.read_generation('claude_code', home) == second
    assert auth.read_generation('codex', home) == '0'
    assert auth.read_generation('claude_code', auth_state / 'other-home') == '0'
    markers = list((sessions.ROOT / '.auth-generations').iterdir())
    assert len(markers) == 1 and markers[0].suffix == '.json'
    row = json.loads(markers[0].read_text())
    assert set(row) == {'schema', 'generation', 'updated_at'}
    assert 'PRIVATE-CREDENTIAL' not in markers[0].read_text()
    assert str(home) not in markers[0].read_text()
    assert credentials.read_text() == 'PRIVATE-CREDENTIAL-CONTENTS-MUST-NOT-BE-READ'


def test_second_process_pool_observes_shared_auth_generation(auth_state):
    home = auth_state / 'official-home'
    pool_a, pool_b = NativeProcessPool(), NativeProcessPool()
    def factory():
        return SimpleNamespace(closed=False)
    def close(value):
        value.closed = True
    def checkout(pool):
        return pool.lease('scope', auth.read_generation('claude_code', home), 'cursor', factory,
                          close=close, alive=lambda value: not value.closed)
    try:
        with checkout(pool_b) as before:
            before.retain('cursor')
        # Worker A bumps shared metadata; Worker B's local pool is not touched.
        auth.bump_generation('claude_code', home)
        pool_a.retire_matching(lambda key: key == 'scope')
        assert not before.value.closed
        with checkout(pool_b) as after:
            assert before.value.closed and not after.reused and after.value is not before.value
            after.retain('cursor')
    finally:
        pool_a.close()
        pool_b.close()


def test_invalid_marker_fails_closed_instead_of_reusing_zero_generation(auth_state):
    home = auth_state / 'official-home'
    auth.bump_generation('claude_code', home)
    marker = next((sessions.ROOT / '.auth-generations').glob('*.json'))
    marker.write_text('{"generation": "invalid"}')
    with pytest.raises(RuntimeError, match='metadata is invalid'):
        auth.read_generation('claude_code', home)
    auth.bump_generation('claude_code', home)
    assert len(auth.read_generation('claude_code', home)) == 32


def test_generation_metadata_refuses_a_symlinked_storage_directory(auth_state):
    sessions.ROOT.mkdir()
    outside = auth_state / 'outside'
    outside.mkdir()
    try:
        (sessions.ROOT / '.auth-generations').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('Symlinks unavailable')
    with pytest.raises(ValueError, match='symlinked'):
        auth.bump_generation('claude_code', auth_state / 'official-home')
    assert not list(outside.iterdir())
