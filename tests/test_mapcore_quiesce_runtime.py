"""Exit verification uses the same user as the actual container tool launcher."""
import base64
import os
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import pytest

from backend.services.runtime import mapcore_runner as runner
from backend.tools import mapcore_process as supervisor
from backend.services.biolab.worker.container_runtime_service import ContainerManager


@pytest.mark.parametrize("exit_code,verified", [(0, True), (1, False), (125, False)])
def test_quiesce_inherits_default_tool_user_without_resetting_environment(monkeypatch, exit_code, verified):
    calls = []
    container = SimpleNamespace(status="running")
    def execute(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(exit_code=exit_code)
    container.exec_run = execute
    client = SimpleNamespace(containers=SimpleNamespace(get=lambda name: container))
    monkeypatch.setattr(ContainerManager, "_get_client", staticmethod(lambda: client))
    assert runner.quiesce("spi_1234567890abcdef", "run_test") is verified
    argv, kwargs = calls[0]
    assert argv[:4] == ["bash", "--noprofile", "--norc", "-c"]
    assert "user" not in kwargs
    assert "/tmp/mapcore_run_test.pid" in argv[-1]


DOCKER = os.getenv("MAPCORE_QUIESCE_DOCKER", "") == "1"
WARM = "sha256:dcbeb506a6fd028c8ebc93155c316305bf025a852b35f3a4ac3b828bf40cd761"
BASE = "sha256:fb81f8f445e118c40c931614e36880462ac73e169ac59e151547aeb7fcd2d8f6"


@pytest.fixture(params=[("nonroot", WARM, 1000), ("root", BASE, 0)], ids=["uid1000", "root"])
def isolated_container(request, monkeypatch):
    if not DOCKER:
        pytest.skip("Set MAPCORE_QUIESCE_DOCKER=1 for isolated, model-free Docker checks")
    import docker
    client = docker.from_env()
    label, image, expected_uid = request.param
    owner = uuid.uuid4().hex
    iid = "spi_" + owner[:16]
    name = ContainerManager.get_specialist_container_name(iid)
    container = client.containers.run(image, name=name, command=["sleep", "300"],
        entrypoint="/usr/bin/env", detach=True, network_disabled=True,
        labels={"biogpt.test.quiesce-owner": owner},
        tmpfs={"/workspace": "rw,size=16m,mode=1777", "/workspace/project_data": "rw,size=16m,mode=1777"})
    monkeypatch.setattr(ContainerManager, "_get_client", staticmethod(lambda: client))
    try:
        uid = container.exec_run(["python3", "-c", "import os;print(os.getuid())"])
        assert uid.exit_code == 0 and int(uid.output.strip()) == expected_uid
        assert not any(mount.get("Type") == "bind" for mount in container.attrs.get("Mounts", [])), "Never bind projects or authentication in these tests"
        yield container, iid, client
    finally:
        container.reload()
        assert (container.attrs["Config"].get("Labels") or {}).get("biogpt.test.quiesce-owner") == owner
        container.remove(force=True, v=True)
        client.close()


def launch(container, client, run_id):
    source = (Path(__file__).resolve().parents[1] / "backend/tools/mapcore_process.py").read_text()
    marker = "/tmp/mapcore_" + run_id + ".pid"
    code = "exec sleep 120"
    argv = ["python3", "-c", source, "execute", marker, base64.b64encode(code.encode()).decode()]
    execution = client.api.exec_create(container.id, argv)
    client.api.exec_start(execution["Id"], detach=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = container.exec_run(["python3", "-c", f"from pathlib import Path;p=Path({marker!r});print(p.read_text() if p.exists() else '')"])
        if result.exit_code == 0 and result.output.strip():
            return execution["Id"], marker
        if not client.api.exec_inspect(execution["Id"])["Running"]:
            pytest.fail("Synthetic supervisor exited before creating its owned marker")
        time.sleep(.05)
    pytest.fail("Synthetic supervisor did not create a marker")


def test_real_default_user_verifies_idle_completed_container(isolated_container):
    container, iid, client = isolated_container
    assert runner.quiesce(iid, "already_completed") is True
    container.reload()
    assert container.status == "running"


def test_real_stop_kills_only_its_run_and_prevents_late_launch(isolated_container):
    container, iid, client = isolated_container
    own, marker = launch(container, client, "first")
    other, _ = launch(container, client, "second")
    assert runner.quiesce(iid, "first") is True
    deadline = time.monotonic() + 5
    while client.api.exec_inspect(own)["Running"] and time.monotonic() < deadline:
        time.sleep(.05)
    assert not client.api.exec_inspect(own)["Running"]
    assert client.api.exec_inspect(other)["Running"], "An unrelated Run must remain alive"
    source = (Path(__file__).resolve().parents[1] / "backend/tools/mapcore_process.py").read_text()
    result = container.exec_run(["python3", "-c", source, "execute", marker,
                                base64.b64encode(b"echo must-not-launch").decode()])
    assert result.exit_code == 143 and b"must-not-launch" not in result.output
    assert runner.quiesce(iid, "second") is True


def test_stop_racing_with_launch_terminates_only_new_owned_group(tmp_path, monkeypatch):
    marker = tmp_path / "race.pid"
    killed = []
    class Child:
        pid = 56789
        def wait(self):
            assert marker.read_text() == str(self.pid)
            return -15
    def launch(*args, **kwargs):
        marker.with_suffix(".stop").touch()
        return Child()
    monkeypatch.setattr(supervisor.subprocess, "Popen", launch)
    monkeypatch.setattr(supervisor.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    assert supervisor.execute("exec sleep 120", str(marker)) == -15
    assert [pid for pid, sig in killed] == [56789, 56789]
    assert killed[0][1] == __import__("signal").SIGTERM
    assert not marker.exists()


def test_existing_stop_marker_is_not_rewritten_or_retimed(tmp_path):
    marker = tmp_path / "owned.stop"
    marker.write_text("existing guard")
    marker.chmod(0o400)
    before = marker.stat()
    supervisor._ensure_stop_marker(marker)
    after = marker.stat()
    assert marker.read_text() == "existing guard"
    assert (before.st_ino, before.st_mode, before.st_mtime_ns, before.st_ctime_ns) == (after.st_ino, after.st_mode, after.st_mtime_ns, after.st_ctime_ns)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
def test_stop_marker_rejects_links_and_nonregular_objects_without_external_write(tmp_path, kind):
    target, marker = tmp_path / "external.txt", tmp_path / "run.stop"
    target.write_text("must remain unchanged")
    if kind == "symlink":
        marker.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, marker)
    else:
        marker.mkdir()
    before = target.stat()
    with pytest.raises(PermissionError):
        supervisor._ensure_stop_marker(marker)
    after = target.stat()
    assert target.read_text() == "must remain unchanged"
    assert (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) == (after.st_ino, after.st_mtime_ns, after.st_ctime_ns)


def test_real_nonroot_quiesce_accepts_legacy_root_owned_regular_marker_unchanged(isolated_container):
    container, iid, client = isolated_container
    if container.attrs["Config"].get("User") not in {"1000", "1000:1000"}:
        pytest.skip("This case exercises the non-root migration boundary")
    stop = "/tmp/mapcore_legacy.stop"
    created = container.exec_run(["python3", "-c", f"from pathlib import Path;import os;p=Path({stop!r});p.write_text('legacy');p.chmod(0o400);print(p.stat().st_mtime_ns)"], user="root")
    assert created.exit_code == 0
    assert runner.quiesce(iid, "legacy") is True
    result = container.exec_run(["python3", "-c", f"from pathlib import Path;p=Path({stop!r});print(p.stat().st_uid,p.stat().st_mtime_ns)"])
    assert result.exit_code == 0 and result.output.decode().strip() == "0 " + created.output.decode().strip()


def test_real_unexpected_marker_owner_remains_fail_closed(isolated_container):
    container, iid, client = isolated_container
    created = container.exec_run(["python3", "-c", "from pathlib import Path;import os;p=Path('/tmp/mapcore_foreign.stop');p.touch();os.chown(p,12345,12345)"], user="root")
    assert created.exit_code == 0
    assert runner.quiesce(iid, "foreign") is False


@pytest.mark.parametrize("state,dead", [("Z", True), ("X", True), ("x", True), ("S", False), ("R", False), ("D", False)])
def test_process_stat_parser_handles_parentheses_in_comm(tmp_path, state, dead):
    entry = tmp_path / "123"
    entry.mkdir()
    (entry / "stat").write_text(f"123 (complex (name with ) spaces)) {state} 1 2 3 4 5")
    assert supervisor._already_dead(entry) is dead


def test_unverifiable_state_is_not_proof_of_exit(tmp_path):
    entry = tmp_path / "123"
    entry.mkdir()
    (entry / "stat").write_text("124 (other pid) Z 1 2")
    with pytest.raises(RuntimeError, match="Cannot verify"):
        supervisor._already_dead(entry)


def test_permission_race_skips_only_a_newly_proven_zombie(tmp_path, monkeypatch):
    entry = tmp_path / "123"
    entry.mkdir()
    (entry / "stat").write_text("123 (example) S 1 2")
    original = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([entry]) if path == Path("/proc") else original(path))
    read_bytes = Path.read_bytes
    def unreadable(path):
        if path.name == "environ":
            (entry / "stat").write_text("123 (example) Z 1 2")
            raise PermissionError("Process died before environ was read")
        return read_bytes(path)
    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert supervisor.stop_run(str(tmp_path / "run.pid")) == 0


def test_live_unreadable_process_still_fails_closed(tmp_path, monkeypatch):
    entry = tmp_path / "123"
    entry.mkdir()
    (entry / "stat").write_text("123 (live) S 1 2")
    original = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([entry]) if path == Path("/proc") else original(path))
    read_bytes = Path.read_bytes
    def unreadable(path):
        if path.name == "environ":
            raise PermissionError("Live process")
        return read_bytes(path)
    monkeypatch.setattr(Path, "read_bytes", unreadable)
    with pytest.raises(PermissionError):
        supervisor.stop_run(str(tmp_path / "run.pid"))


def test_dead_state_uses_ascii_fields_not_decoding_arbitrary_process_name(tmp_path):
    entry = tmp_path / "123"
    entry.mkdir()
    (entry / "stat").write_bytes(b"123 (nonutf8\xff) Z 1 2 3")
    assert supervisor._already_dead(entry) is True


def test_real_orphan_zombie_does_not_block_quiesce_or_kill_other_live_run(isolated_container):
    container, iid, client = isolated_container
    source = ("import os,time;pid=os.fork();"
              "\nif pid == 0: os._exit(0)\n"
              "print(pid,flush=True);time.sleep(.1);os._exit(0)")
    result = container.exec_run(["python3", "-c", source])
    assert result.exit_code == 0
    zombie = int(result.output.strip())
    evidence = container.exec_run(["python3", "-c", f"from pathlib import Path;print(Path('/proc/{zombie}/stat').read_text().rsplit(')',1)[1].split()[0])"])
    assert evidence.exit_code == 0 and evidence.output.strip() == b"Z"
    own, _ = launch(container, client, "own_with_zombie")
    unrelated, _ = launch(container, client, "unrelated_with_zombie")
    assert runner.quiesce(iid, "own_with_zombie") is True
    deadline = time.monotonic() + 5
    while client.api.exec_inspect(own)["Running"] and time.monotonic() < deadline:
        time.sleep(.05)
    assert not client.api.exec_inspect(own)["Running"]
    assert client.api.exec_inspect(unrelated)["Running"]
    assert runner.quiesce(iid, "unrelated_with_zombie") is True
