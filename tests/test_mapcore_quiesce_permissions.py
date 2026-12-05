"""Opt-in real Docker checks for quiesce UID and fail-closed /proc reads.

Only private no-network/no-mount Python containers are created. No model,
project data, saved Specialist container, or credential is accessed.
"""
import os
from pathlib import Path
import time
import uuid

import pytest

from backend.services.runtime import mapcore_runner as runner


pytestmark = pytest.mark.skipif(
    os.getenv("MAPCORE_DOCKER_PERMISSION_E2E") != "1",
    reason="opt-in isolated Docker process-permission check",
)


@pytest.fixture
def private_container(monkeypatch):
    import docker
    from backend.services.biolab.worker.container_runtime_service import ContainerManager

    client = docker.from_env()
    nonce = uuid.uuid4().hex
    container = client.containers.run(
        "python:3.11-slim", ["sleep", "90"], detach=True,
        name="mapcore-permission-test-" + nonce[:12],
        labels={"mapcore.permission-test-owner": nonce},
        user="1000:1000", network_disabled=True, read_only=True,
        tmpfs={"/tmp": "rw,size=16m,mode=1777"},
        cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
        mem_limit="128m", nano_cpus=1_000_000_000, pids_limit=64,
    )
    monkeypatch.setattr(ContainerManager, "_get_client", lambda: client)
    monkeypatch.setattr(ContainerManager, "get_specialist_container_name", lambda _: container.name)
    try:
        assert container.exec_run(["id", "-u"]).output.strip() == b"1000"
        yield container
    finally:
        container.reload()
        assert container.attrs["Config"]["Labels"]["mapcore.permission-test-owner"] == nonce
        assert not container.attrs.get("Mounts")
        container.remove(force=True)
        client.close()


def test_default_uid_can_scan_its_uid1000_container_and_guard_late_launch(private_container):
    run_id = "permission_" + uuid.uuid4().hex
    assert runner.quiesce("test-only", run_id) is True
    stop = "/tmp/mapcore_" + run_id + ".stop"
    assert private_container.exec_run(["test", "-f", stop]).exit_code == 0


def test_foreign_root_environ_read_denial_remains_fail_closed(private_container):
    marker = "/tmp/foreign-root.pid"
    private_container.exec_run([
        "python3", "-c",
        "import os,time; open('" + marker + "','w').write(str(os.getpid())); time.sleep(75)",
    ], user="0:0", detach=True)
    deadline = time.monotonic() + 5
    pid = None
    while time.monotonic() < deadline:
        result = private_container.exec_run(["cat", marker])
        if result.exit_code == 0 and result.output.strip():
            pid = int(result.output.strip())
            break
        time.sleep(.05)
    assert pid is not None
    denied = private_container.exec_run([
        "python3", "-c", "from pathlib import Path; Path('/proc/" + str(pid) + "/environ').read_bytes()",
    ])
    assert denied.exit_code != 0 and b"PermissionError" in denied.output
    assert runner.quiesce("test-only", "permission_" + uuid.uuid4().hex) is False
    # An uninspectable foreign process is not silently ignored or signalled.
    assert private_container.exec_run(["test", "-d", "/proc/" + str(pid)]).exit_code == 0
