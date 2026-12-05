"""Decode Linux fd arguments without confusing them with 64-bit pointers."""
import pytest

pytest.importorskip('fcntl', reason='Linux project sandbox')
from backend.tools.project_write_sandbox import _target


def test_root_apt_config_is_command_scoped_and_cleaned(monkeypatch, tmp_path):
    import os
    from contextlib import ExitStack
    from pathlib import Path
    from backend.tools.project_write_sandbox import _package_environment
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.delenv('APT_CONFIG', raising=False)
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    with ExitStack() as pins:
        env = _package_environment(pins)
        path = Path(env['APT_CONFIG'])
        assert path.parent == Path('/tmp')
        assert path.read_text() == 'APT::Sandbox::User "root";\nDpkg::Use-Pty "0";\n'
        assert path.stat().st_mode & 0o777 == 0o600
        assert 'APT_CONFIG' not in os.environ
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('configured', ['/tmp/custom-apt.conf', ''])
def test_explicit_apt_configuration_is_preserved(monkeypatch, configured):
    import os
    from contextlib import ExitStack
    from backend.tools.project_write_sandbox import _package_environment
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv('APT_CONFIG', configured)
    with ExitStack() as pins:
        assert _package_environment(pins)['APT_CONFIG'] == configured


def test_nonroot_does_not_receive_root_package_manager_defaults(monkeypatch):
    import os
    from contextlib import ExitStack
    from backend.tools.project_write_sandbox import _package_environment
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.delenv('APT_CONFIG', raising=False)
    with ExitStack() as pins:
        assert 'APT_CONFIG' not in _package_environment(pins)


@pytest.mark.parametrize('encoded', [-100, (1 << 32) - 100, (1 << 64) - 100])
def test_current_directory_accepts_both_syscall_integer_encodings(encoded):
    assert _target(123, encoded, 'package.egg-info') == '/proc/123/cwd/package.egg-info'


@pytest.mark.parametrize('encoded', [-100, (1 << 32) - 100, (1 << 64) - 100])
def test_absolute_path_does_not_use_the_directory_fd(encoded):
    assert _target(123, encoded, '/tmp/package.egg-info') == '/proc/123/root/tmp/package.egg-info'


@pytest.mark.parametrize('fd', [0, 3, 42])
def test_real_directory_and_file_descriptors_are_preserved(fd):
    assert _target(123, fd, 'package.py') == f'/proc/123/fd/{fd}/package.py'
    assert _target(123, fd) == f'/proc/123/fd/{fd}'


@pytest.mark.parametrize('encoded', [-1, (1 << 32) - 1, (1 << 64) - 1])
def test_invalid_negative_descriptor_is_not_current_directory(encoded):
    assert _target(123, encoded, 'package.py') == '/proc/123/fd/-1/package.py'
