"""Workspace/Hub executions pick up saved proxy changes without a rebuild."""
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.shared.user_settings_service import update_app_settings


@pytest.fixture
def saved_proxy(monkeypatch, tmp_path):
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(tmp_path / "secrets.json"))
    def save(**changes):
        update_app_settings({"network_proxy": {
            "enabled": True, "apply_to_workers": True,
            "proxy_url": "http://user:secret@proxy.test:7890",
            "bypass_hosts": ["localhost", "backend"], **changes,
        }})
    return save


@pytest.mark.parametrize("streaming", [False, True])
def test_existing_container_uses_latest_proxy_without_command_rewrite(monkeypatch, saved_proxy, streaming):
    calls = []
    def exec_run(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(exit_code=0, output=b"OK")
    def exec_create(container_id, command, **kwargs):
        assert container_id == "existing-specialist"
        calls.append({"cmd": command, **kwargs})
        return {"Id": "exec-test"}
    def exec_start(exec_id, **kwargs):
        assert exec_id == "exec-test"
        return iter([b"OK"])
    container = SimpleNamespace(id="existing-specialist", exec_run=exec_run)
    client = SimpleNamespace(api=SimpleNamespace(exec_create=exec_create, exec_start=exec_start))
    monkeypatch.setattr(ContainerManager, "_get_client", lambda: client)
    command = "python3 -c 'print(1)'"
    def execute():
        if streaming:
            eid, output = ContainerManager.exec_run_streaming(container, command, workdir="/workspace")
            assert eid == "exec-test" and list(output) == [b"OK"]
        else:
            assert ContainerManager.exec_command(container, command, workdir="/workspace") == (0, "OK")
        assert calls[-1]["cmd"] == ["bash", "-lc", command]
        assert calls[-1]["workdir"] == "/workspace"
        assert "secret" not in str(calls[-1]["cmd"])
        assert "PATH" not in calls[-1]["environment"]  # environment choice remains the Specialist's
        return calls[-1]["environment"]

    saved_proxy()
    first = execute()
    assert first["HTTPS_PROXY"] == "http://user:secret@proxy.test:7890"
    assert first["https_proxy"] == first["HTTP_PROXY"] == first["http_proxy"] == first["HTTPS_PROXY"]
    assert "backend" in first["NO_PROXY"]
    assert first["ALL_PROXY"] == first["all_proxy"] == ""

    saved_proxy(proxy_url="http://updated.test:8080")
    assert execute()["HTTPS_PROXY"] == "http://updated.test:8080"
    saved_proxy(enabled=False)
    assert set(execute().values()) == {""}
    saved_proxy(apply_to_workers=False)
    assert set(execute().values()) == {""}


def test_new_containers_use_the_same_network_settings(monkeypatch, saved_proxy):
    saved_proxy()
    monkeypatch.setenv("PIP_INDEX_URL", "https://packages.example/simple")
    env = ContainerManager._worker_container_environment()
    assert env["HTTPS_PROXY"] == "http://user:secret@proxy.test:7890"
    assert env["ALL_PROXY"] == env["all_proxy"] == ""
    assert env["PIP_INDEX_URL"] == "https://packages.example/simple"
