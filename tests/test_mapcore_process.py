"""Real child-process checks for the embedded Task Run supervisor."""
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

import pytest

from backend.tools import mapcore_process as supervisor


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Task Runtime uses Linux containers")


def r_environment(root, label):
    """A test-only Rscript, with a path different for each instance."""
    binary = root / label / "bin"
    binary.mkdir(parents=True)
    script = binary / "Rscript"
    script.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$PATH" "$R_LIBS_USER" '
                      '"$R_HOME" "$CONDA_PREFIX" "$LD_LIBRARY_PATH" "$BIOGPT_MAPCORE_RUN"\n')
    script.chmod(0o755)
    return binary


def set_environment(monkeypatch, binary):
    values = {
        "PATH": str(binary) + ":/usr/bin:/bin",
        "R_LIBS_USER": str(binary.parent / "user-library"),
        "R_HOME": str(binary.parent / "lib/R"),
        "CONDA_PREFIX": str(binary.parent),
        "LD_LIBRARY_PATH": str(binary.parent / "lib"),
        "BIOGPT_MAPCORE_RUN": "outer-marker",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("BASH_ENV", raising=False)
    return values


@pytest.mark.parametrize("label", ["specialist-A", "specialist-B"])
def test_inherits_current_instance_environment_and_finds_rscript_first_time(tmp_path, monkeypatch, capfd, label):
    binary = r_environment(tmp_path, label)
    environment = set_environment(monkeypatch, binary)
    marker = tmp_path / (label + ".pid")
    assert supervisor.execute("set -euo pipefail; Rscript", str(marker)) == 0
    assert capfd.readouterr().out.splitlines() == [
        str(binary / "Rscript"), environment["PATH"], environment["R_LIBS_USER"],
        environment["R_HOME"], environment["CONDA_PREFIX"],
        environment["LD_LIBRARY_PATH"], marker.stem,
    ]
    assert not marker.exists()
    # Preparing a child must not alter the parent or another instance's state.
    assert all(os.environ[name] == value for name, value in environment.items())


def test_command_can_explicitly_select_another_environment(tmp_path, monkeypatch, capfd):
    initial = r_environment(tmp_path, "initial")
    selected = r_environment(tmp_path, "selected")
    environment = set_environment(monkeypatch, initial)
    setup = tmp_path / "activate.sh"
    setup.write_text("export PATH=" + shlex.quote(str(selected) + ":/usr/bin:/bin") + "\n"
                     "export R_LIBS_USER=" + shlex.quote(str(selected.parent / "custom-library")) + "\n"
                     "export CONDA_PREFIX=" + shlex.quote(str(selected.parent)) + "\n")
    marker = tmp_path / "explicit-selection.pid"
    assert supervisor.execute("set -euo pipefail; source " + shlex.quote(str(setup)) + "; Rscript", str(marker)) == 0
    lines = capfd.readouterr().out.splitlines()
    assert lines[0] == str(selected / "Rscript")
    assert lines[1] == str(selected) + ":/usr/bin:/bin"
    assert lines[2] == str(selected.parent / "custom-library")
    assert lines[4] == str(selected.parent)
    assert os.environ["PATH"] == environment["PATH"]


def test_noninteractive_environment_configuration_is_still_honored(tmp_path, monkeypatch, capfd):
    binary = r_environment(tmp_path, "configured")
    set_environment(monkeypatch, binary)
    setup = tmp_path / "noninteractive.sh"
    setup.write_text("export R_LIBS_USER=/custom/explicit/library\n")
    monkeypatch.setenv("BASH_ENV", str(setup))
    assert supervisor.execute("Rscript", str(tmp_path / "noninteractive.pid")) == 0
    assert capfd.readouterr().out.splitlines()[2] == "/custom/explicit/library"


@pytest.mark.parametrize("code", [0, 23, 127])
def test_propagates_exit_status_and_removes_process_marker(tmp_path, code):
    marker = tmp_path / "status.pid"
    assert supervisor.execute("exit " + str(code), str(marker)) == code
    assert not marker.exists()


def test_pending_stop_prevents_launch(tmp_path, monkeypatch):
    marker = tmp_path / "already-stopped.pid"
    marker.with_suffix(".stop").touch()
    def unexpected(*args, **kwargs):
        pytest.fail("A stopped Run must not start any shell")
    monkeypatch.setattr(supervisor.subprocess, "Popen", unexpected)
    assert supervisor.execute("exit 0", str(marker)) == 143


def test_process_group_and_instance_environment_are_passed_unchanged(tmp_path, monkeypatch):
    calls, killed = [], []
    marker = tmp_path / "launch.pid"
    monkeypatch.setenv("PATH", "/custom/instance/bin:/usr/bin:/bin")
    def launch(argv, **kwargs):
        calls.append((argv, kwargs))
        class Child:
            pid = 56789
            def wait(self):
                assert marker.read_text() == str(self.pid)
                return 17
        return Child()
    monkeypatch.setattr(supervisor.subprocess, "Popen", launch)
    monkeypatch.setattr(supervisor.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    assert supervisor.execute("custom analysis", str(marker)) == 17
    argv, options = calls[0]
    assert argv == ["bash", "-c", "custom analysis"]
    assert options["start_new_session"] is True
    assert options["env"] == {**os.environ, "BIOGPT_MAPCORE_RUN": marker.stem}
    assert killed == [(56789, signal.SIGKILL)]


def test_stop_only_terminates_its_own_supervised_run(tmp_path, monkeypatch):
    processes, children = [], []
    markers = [tmp_path / "first.pid", tmp_path / "second.pid"]
    try:
        for marker in markers:
            process = subprocess.Popen([sys.executable, "-c",
                "from backend.tools.mapcore_process import execute; "
                "import sys; sys.exit(execute('exec sleep 60', sys.argv[1]))", str(marker)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            processes.append(process)
            deadline = time.monotonic() + 10
            while not marker.exists() or not marker.read_text():
                if process.poll() is not None:
                    pytest.fail(str(process.communicate()))
                if time.monotonic() >= deadline:
                    pytest.fail("Supervisor did not create its process marker")
                time.sleep(0.01)
            children.append(int(marker.read_text()))
        # Limit the /proc probe to these owned test processes, not host processes.
        original = Path.iterdir
        def owned(self):
            if self == Path("/proc"):
                return iter([Path("/proc") / str(pid) for pid in children])
            return original(self)
        monkeypatch.setattr(Path, "iterdir", owned)
        assert supervisor.stop_run(str(markers[0])) == 0
        processes[0].communicate(timeout=5)
        assert processes[0].returncode != 0
        assert not markers[0].exists()
        assert processes[1].poll() is None and markers[1].exists()
        assert supervisor.execute("exit 0", str(markers[0])) == 143
    finally:
        for pid in children:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for process in processes:
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
