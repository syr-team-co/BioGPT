from __future__ import annotations

from pathlib import Path

from backend.services.biolab.worker import container_runtime_service as runtime
from backend.services.biolab.worker.container_runtime_service import ContainerManager


class _FakeImage:
    def __init__(self, image_id="sha256:target"):
        self.id = image_id


class _FakeImages:
    def __init__(self, image_id="sha256:target"):
        self.image_id = image_id
        self.get_calls = []

    def get(self, image):
        self.get_calls.append(image)
        return _FakeImage(self.image_id)


class _FakeContainer:
    def __init__(self, *, source="/tmp/project", workspace_source="/tmp/worker", image_ref="biolab-base:latest", image_id="sha256:target", labels=None, status="running", memory_limit_gb=60):
        self.status = status
        self.started = False
        self.stopped = False
        self.removed = False
        self.update_calls = []
        self.commit_calls = []
        self.attrs = {
            "Mounts": [
                {"Destination": "/workspace", "Source": workspace_source},
                {"Destination": "/workspace/project_data", "Source": source},
            ],
            "Config": {
                "Image": image_ref,
                "Labels": labels or {},
            },
            "HostConfig": {
                "Memory": int(memory_limit_gb) * 1024 ** 3,
            },
            "Image": image_id,
        }

    def start(self):
        self.started = True
        self.status = "running"

    def stop(self, timeout=None):
        self.stopped = True
        self.status = "exited"

    def remove(self, force=False):
        self.removed = True

    def update(self, **kwargs):
        self.update_calls.append(kwargs)
        raw_limit = str(kwargs.get("mem_limit") or "0").strip().lower()
        if raw_limit.endswith("g"):
            self.attrs["HostConfig"]["Memory"] = int(raw_limit[:-1]) * 1024 ** 3
        return {"Warnings": None}

    def reload(self):
        return None

    def commit(self, **kwargs):
        self.commit_calls.append(kwargs)
        return _FakeImage("sha256:snapshot")


class _FakeContainers:
    def __init__(self, existing=None):
        self.existing = existing
        self.run_calls = []

    def get(self, name):
        if self.existing is None:
            raise RuntimeError("not found")
        return self.existing

    def run(self, **kwargs):
        self.run_calls.append(kwargs)
        volumes = kwargs["volumes"]
        workspace_source = next(path for path, mount in volumes.items() if mount.get("bind") == "/workspace")
        project_source = next(path for path, mount in volumes.items() if mount.get("bind") == "/workspace/project_data")
        return _FakeContainer(
            source=project_source,
            workspace_source=workspace_source,
            image_ref=kwargs["image"],
            labels=kwargs.get("labels") or {},
        )


class _FakeClient:
    def __init__(self, *, existing=None, image_id="sha256:target"):
        self.containers = _FakeContainers(existing=existing)
        self.images = _FakeImages(image_id=image_id)


class _FakeVirtualMemory:
    total = 64 * 1024 ** 3
    available = 24 * 1024 ** 3
    percent = 62.5


def _expected_labels(
    worker_id=229,
    requested="biolab_saved_229_missing:v1",
    fallback="1",
    *,
    project_root="/tmp/project",
    project_data_dir="/tmp/project",
):
    return {
        "biolab.worker_id": str(worker_id),
        "biolab.requested_image": requested,
        "biolab.image_fallback_used": fallback,
        "biolab.image_fallback_reason": "saved worker image not found: biolab_saved_229_missing:v1; using biolab-base:latest" if fallback == "1" else "",
        "biolab.memory_limit_gb": "60",
        "biolab.project_root": str(project_root),
        "biolab.project_data_dir": str(project_data_dir),
        "biolab.project_data_mount": "/workspace/project_data",
        "biolab.worker_workspace_mount": "/workspace",
    }


def test_resolve_worker_image_falls_back_to_base_when_saved_image_missing(monkeypatch):
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))

    resolved = ContainerManager.resolve_worker_image("biolab_saved_229_missing:v1")

    assert resolved["image"] == ContainerManager.BASE_WORKER_IMAGE
    assert resolved["requested_image"] == "biolab_saved_229_missing:v1"
    assert resolved["fallback_used"] is True
    assert "saved worker image not found" in str(resolved["fallback_reason"])


def test_system_resource_stats_reports_available_cpu_and_memory(monkeypatch):
    monkeypatch.setattr(runtime.psutil, "cpu_percent", lambda interval=None: 37.25)
    monkeypatch.setattr(runtime.psutil, "cpu_count", lambda logical=True: 12)
    monkeypatch.setattr(runtime.psutil, "virtual_memory", lambda: _FakeVirtualMemory())

    stats = ContainerManager.system_resource_stats()

    assert stats["available"] is True
    assert stats["scope"] == "backend_runtime"
    assert stats["cpu"] == {
        "logical_cores": 12,
        "used_percent": 37.2,
        "available_percent": 62.8,
    }
    assert stats["memory"]["total_bytes"] == 64 * 1024 ** 3
    assert stats["memory"]["available_bytes"] == 24 * 1024 ** 3
    assert stats["memory"]["available_percent"] == 37.5


def test_resolve_worker_image_uses_saved_image_when_available(monkeypatch):
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: True))

    resolved = ContainerManager.resolve_worker_image("biolab_saved_221:v1")

    assert resolved["image"] == "biolab_saved_221:v1"
    assert resolved["fallback_used"] is False


def test_save_worker_image_uses_next_version_without_overwriting(monkeypatch):
    existing = _FakeContainer()
    fake_client = _FakeClient(existing=existing)
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(
        ContainerManager,
        "list_local_image_tags",
        classmethod(
            lambda cls, limit=200: [
                {"tag": "biolab_saved_239_robin:v1"},
                {"tag": "biolab_saved_239_robin:v3"},
            ]
        ),
    )

    image_tag = ContainerManager.save_worker_image(
        239,
        "Robin",
        custom_image_id="biolab_saved_239_robin:v2",
        versioned=True,
    )

    assert image_tag == "biolab_saved_239_robin:v4"
    assert existing.commit_calls[0]["repository"] == "biolab_saved_239_robin:v4"


def test_save_worker_image_supports_specialist_container_and_repository(monkeypatch):
    existing = _FakeContainer()
    fake_client = _FakeClient(existing=existing)
    monkeypatch.setattr(
        ContainerManager,
        "_get_client",
        classmethod(lambda cls: fake_client),
    )
    monkeypatch.setattr(
        ContainerManager,
        "list_local_image_tags",
        classmethod(lambda cls, limit=1000: []),
    )

    image_tag = ContainerManager.save_worker_image(
        239,
        "Robin",
        versioned=True,
        container_name_override="specialist_spi_abcdef1234567890",
        image_repository_override="biolab_specialist_spi_abcdef1234567890",
    )

    assert image_tag == "biolab_specialist_spi_abcdef1234567890:v1"
    assert existing.commit_calls[0]["repository"] == image_tag


def test_start_worker_container_uses_base_image_with_fallback_labels(tmp_path, monkeypatch):
    fake_client = _FakeClient()
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_is_not_found", lambda exc: True)
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    container = ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert isinstance(container, _FakeContainer)
    [run_call] = fake_client.containers.run_calls
    assert run_call["image"] == ContainerManager.BASE_WORKER_IMAGE
    assert run_call["labels"]["biolab.requested_image"] == "biolab_saved_229_missing:v1"
    assert run_call["labels"]["biolab.image_fallback_used"] == "1"
    assert run_call["labels"]["biolab.project_root"] == str(tmp_path)
    assert run_call["labels"]["biolab.project_data_dir"] == str(tmp_path)
    assert run_call["environment"]["BIOLAB_WORKER_WORKSPACE"] == "/workspace"
    assert run_call["environment"]["BIOLAB_PROJECT_DATA"] == "/workspace/project_data"
    assert run_call["mem_limit"] == "60g"
    assert run_call["memswap_limit"] == "60g"
    volume_binds = {mount["bind"]: source for source, mount in run_call["volumes"].items()}
    assert volume_binds["/workspace"].endswith("instance/biolab_registry/workers/229")
    assert volume_binds["/workspace/project_data"] == str(tmp_path)
    assert Path(str(tmp_path)).exists()


def test_start_worker_container_mounts_explicit_project_data_subfolder(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_data = project_root / "project_data"
    project_data.mkdir(parents=True)
    fake_client = _FakeClient()
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_is_not_found", lambda exc: True)
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(project_root),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    [run_call] = fake_client.containers.run_calls
    volume_binds = {mount["bind"]: source for source, mount in run_call["volumes"].items()}
    assert volume_binds["/workspace/project_data"] == str(project_data)
    assert run_call["labels"]["biolab.project_root"] == str(project_root)
    assert run_call["labels"]["biolab.project_data_dir"] == str(project_data)


def test_start_specialist_container_uses_instance_identity_and_workspace(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    project_root.mkdir()
    workspace = project_root / ".biolab" / "specialists" / "instances" / "spi_0123456789abcdef" / "workspace"
    fake_client = _FakeClient()
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_is_not_found", lambda exc: True)
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    container = ContainerManager.start_specialist_container(
        instance_id="spi_0123456789abcdef",
        legacy_worker_id=229,
        host_work_dir=str(project_root),
        workspace_host_dir=str(workspace),
    )

    assert isinstance(container, _FakeContainer)
    [run_call] = fake_client.containers.run_calls
    assert run_call["name"] == "specialist_spi_0123456789abcdef"
    assert run_call["labels"]["biolab.worker_id"] == "229"
    assert run_call["labels"]["biolab.runtime_kind"] == "specialist_instance"
    assert run_call["labels"]["biolab.specialist_instance_id"] == "spi_0123456789abcdef"
    volume_binds = {mount["bind"]: source for source, mount in run_call["volumes"].items()}
    assert volume_binds["/workspace"] == str(workspace.resolve())
    assert volume_binds["/workspace/project_data"] == str(project_root.resolve())


def test_start_worker_container_reuses_matching_existing_container(tmp_path, monkeypatch):
    labels = _expected_labels(project_root=str(tmp_path), project_data_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(source=str(tmp_path), workspace_source=workspace_source, image_ref=ContainerManager.BASE_WORKER_IMAGE, image_id="sha256:target", labels=labels)
    fake_client = _FakeClient(existing=existing, image_id="sha256:target")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)

    container = ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert container is existing
    assert fake_client.containers.run_calls == []
    assert existing.removed is False


def test_start_worker_container_recreates_existing_container_when_image_id_changed(tmp_path, monkeypatch):
    labels = _expected_labels(project_root=str(tmp_path), project_data_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(source=str(tmp_path), workspace_source=workspace_source, image_ref=ContainerManager.BASE_WORKER_IMAGE, image_id="sha256:old", labels=labels)
    fake_client = _FakeClient(existing=existing, image_id="sha256:new")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    container = ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert isinstance(container, _FakeContainer)
    assert existing.stopped is True
    assert existing.removed is True
    assert len(fake_client.containers.run_calls) == 1


def test_start_worker_container_updates_existing_container_when_memory_limit_changed(tmp_path, monkeypatch):
    labels = _expected_labels(project_root=str(tmp_path), project_data_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    monkeypatch.setattr(runtime, "_worker_memory_limit_gb", lambda: 60)
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(
        source=str(tmp_path),
        workspace_source=workspace_source,
        image_ref=ContainerManager.BASE_WORKER_IMAGE,
        image_id="sha256:target",
        labels=labels,
        memory_limit_gb=4,
    )
    fake_client = _FakeClient(existing=existing, image_id="sha256:target")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert existing.stopped is False
    assert existing.removed is False
    assert existing.update_calls == [{"mem_limit": "60g", "memswap_limit": "60g"}]
    assert fake_client.containers.run_calls == []


def test_auxiliary_runtime_preserves_running_project_mount(tmp_path, monkeypatch):
    active_project = tmp_path / "active-project"
    requested_project = tmp_path / "training-workspace"
    active_project.mkdir()
    requested_project.mkdir()
    labels = _expected_labels(
        project_root=str(active_project),
        project_data_dir=str(active_project),
    )
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(
        source=str(active_project),
        workspace_source=workspace_source,
        image_ref=ContainerManager.BASE_WORKER_IMAGE,
        image_id="sha256:target",
        labels=labels,
    )
    fake_client = _FakeClient(existing=existing, image_id="sha256:target")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)

    container = ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(requested_project),
        custom_image_id="biolab_saved_229_missing:v1",
        preserve_running_mount=True,
    )

    assert container is existing
    assert existing.stopped is False
    assert existing.removed is False
    assert fake_client.containers.run_calls == []


def test_start_worker_container_recreates_existing_container_when_fallback_label_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(
        source=str(tmp_path),
        workspace_source=workspace_source,
        image_ref=ContainerManager.BASE_WORKER_IMAGE,
        image_id="sha256:target",
        labels={"biolab.worker_id": "229", "biolab.requested_image": ContainerManager.BASE_WORKER_IMAGE, "biolab.image_fallback_used": "0"},
    )
    fake_client = _FakeClient(existing=existing, image_id="sha256:target")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert existing.stopped is True
    assert existing.removed is True
    assert len(fake_client.containers.run_calls) == 1


def test_start_worker_container_recreates_existing_container_without_workspace_mount(tmp_path, monkeypatch):
    labels = _expected_labels(project_root=str(tmp_path), project_data_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "PROJECT_ROOT", str(tmp_path / "repo"))
    workspace_source = str(tmp_path / "repo" / "instance" / "biolab_registry" / "workers" / "229")
    existing = _FakeContainer(source=str(tmp_path), workspace_source=workspace_source, image_ref=ContainerManager.BASE_WORKER_IMAGE, image_id="sha256:target", labels=labels)
    existing.attrs["Mounts"] = []
    fake_client = _FakeClient(existing=existing, image_id="sha256:target")
    monkeypatch.setattr(ContainerManager, "_get_client", classmethod(lambda cls: fake_client))
    monkeypatch.setattr(ContainerManager, "image_exists", classmethod(lambda cls, image: image == cls.BASE_WORKER_IMAGE))
    monkeypatch.setattr(runtime, "_translate_to_host_path", lambda path: path)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)

    ContainerManager.start_worker_container(
        worker_db_id=229,
        host_work_dir=str(tmp_path),
        custom_image_id="biolab_saved_229_missing:v1",
    )

    assert existing.stopped is True
    assert existing.removed is True
    assert len(fake_client.containers.run_calls) == 1
