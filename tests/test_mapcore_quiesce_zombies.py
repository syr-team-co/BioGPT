"""Real isolated foreground-tool -> orphan zombie -> exit-verification checks."""
import base64
import os
from pathlib import Path
import shlex
import time
import uuid

import pytest

from backend.services.runtime import mapcore_runner as runner
from backend.tools import mapcore_process as supervisor


pytestmark = pytest.mark.skipif(
    os.getenv("MAPCORE_DOCKER_ZOMBIE_E2E") != "1",
    reason="opt-in isolated warm-image foreground/zombie lifecycle check",
)


@pytest.fixture
def foreground_container(monkeypatch):
    import docker
    from backend.services.biolab.worker.container_runtime_service import ContainerManager

    client = docker.from_env()
    owner = uuid.uuid4().hex
    # Default image USER is intentionally inherited, just like production.
    image = os.getenv("MAPCORE_QUIESCE_ZOMBIE_IMAGE", "sha256:dcbeb506a6fd028c8ebc93155c316305bf025a852b35f3a4ac3b828bf40cd761")
    container = client.containers.run(
        image, detach=True, name="mapcore-zombie-test-" + owner[:12],
        labels={"mapcore.zombie-test-owner": owner}, network_disabled=True,
        read_only=True, tmpfs={"/tmp": "rw,size=32m,mode=1777"},
        cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
        mem_limit="512m", nano_cpus=1_000_000_000, pids_limit=64,
    )
    monkeypatch.setattr(ContainerManager, "_get_client", staticmethod(lambda: client))
    monkeypatch.setattr(ContainerManager, "get_specialist_container_name", staticmethod(lambda _: container.name))
    try:
        result = container.exec_run(["python3", "-c", "import os;print(os.getuid())"])
        assert result.exit_code == 0 and result.output.strip() == b"1000"
        yield container
    finally:
        container.reload()
        assert (container.attrs["Config"].get("Labels") or {}).get("mapcore.zombie-test-owner") == owner
        assert not any(m.get("Type") == "bind" for m in container.attrs.get("Mounts", []))
        container.remove(force=True)
        client.close()


def completed_foreground_with_orphan(container):
    nonce = uuid.uuid4().hex
    marker, child_marker = "/tmp/mapcore_" + nonce + ".pid", "/tmp/orphan_" + nonce + ".pid"
    fork = (
        "import os,time\n"
        "child=os.fork()\n"
        "if child==0:\n"
        " open(" + repr(child_marker) + ",'w').write(str(os.getpid()))\n"
        " time.sleep(.05)\n"
        " os._exit(0)\n"
        "time.sleep(.2)\n"
        "os._exit(0)\n"
    )
    command = "python3 -c " + shlex.quote(fork)
    source = Path(supervisor.__file__).read_text(encoding="utf-8")
    result = container.exec_run(["python3", "-c", source, "execute", marker,
                                 base64.b64encode(command.encode()).decode()])
    assert result.exit_code == 0, result.output.decode(errors="replace")
    result = container.exec_run(["cat", child_marker])
    assert result.exit_code == 0 and result.output.strip()
    pid = int(result.output)
    state = container.exec_run(["python3", "-c", "from pathlib import Path;print(Path('/proc/" + str(pid) + "/stat').read_text().rpartition(')')[2].split()[0])"])
    assert state.exit_code == 0 and state.output.strip() == b"Z"
    denied = container.exec_run(["python3", "-c", "from pathlib import Path;Path('/proc/" + str(pid) + "/environ').read_bytes()"])
    assert denied.exit_code != 0 and b"PermissionError" in denied.output
    assert container.exec_run(["test", "!", "-e", marker]).exit_code == 0
    return nonce, pid


def test_completed_foreground_zombie_does_not_prevent_verified_quiesce(foreground_container):
    run, zombie = completed_foreground_with_orphan(foreground_container)
    assert runner.quiesce("isolated-test", run) is True
    assert foreground_container.exec_run(["test", "-f", "/tmp/mapcore_" + run + ".stop"]).exit_code == 0
    # The test's PID1 cannot reap: success is because Z is provably non-running,
    # not because the check was disabled or the whole container was stopped.
    assert foreground_container.exec_run(["test", "-d", "/proc/" + str(zombie)]).exit_code == 0


def test_zombie_exemption_does_not_hide_live_foreign_uid(foreground_container):
    run, _ = completed_foreground_with_orphan(foreground_container)
    foreign = "/tmp/foreign-live.pid"
    foreground_container.exec_run(["python3", "-c", "import os,time;open(" + repr(foreign) + ",'w').write(str(os.getpid()));time.sleep(90)"], user="0:0", detach=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = foreground_container.exec_run(["cat", foreign])
        if result.exit_code == 0 and result.output.strip():
            pid = int(result.output)
            break
        time.sleep(.05)
    else:
        pytest.fail("Foreign live test process did not start")
    assert runner.quiesce("isolated-test", run) is False
    assert foreground_container.exec_run(["test", "-d", "/proc/" + str(pid)]).exit_code == 0
