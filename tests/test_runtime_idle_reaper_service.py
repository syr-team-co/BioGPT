from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from backend.services.runtime import runtime_idle_reaper_service as service


NOW = datetime(2026, 8, 29, 12, 0, 0, tzinfo=timezone.utc)


def _payload(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return {
        "instance_id": "spi_abcdef1234567890",
        "project_path": str(tmp_path),
        "workspace_path": str(workspace),
        "legacy_worker_id": 7,
        "updated_at": "2026-08-29T08:00:00+00:00",
        "last_started_at": "2026-08-29T08:00:00+00:00",
    }


def _container():
    return SimpleNamespace(
        status="running",
        attrs={"State": {"StartedAt": "2026-08-29T08:00:00+00:00"}},
    )


def _patch_idle(monkeypatch, reaper, *, execution=None, dirty=None):
    monkeypatch.setattr(service, '_mapcore_runtime_active', lambda *_args: False)
    monkeypatch.setattr(reaper, "_container_for", lambda _instance_id: _container())
    monkeypatch.setattr(
        service.specialist_system.profiles,
        "read_environment_dirty",
        lambda _workspace: dict(dirty or {}),
    )
    monkeypatch.setattr(
        service.specialist_chat_run_service,
        "activity_for_specialist",
        lambda *_args, **_kwargs: {"active": False, "last_activity_at": None},
    )
    monkeypatch.setattr(service, "has_live_turn_for_instance", lambda *_args: False)
    monkeypatch.setattr(
        service,
        "specialist_execution_runtime_activity",
        lambda *_args, **_kwargs: dict(execution or {
            "active": False,
            "has_execution_session": False,
            "last_activity_at": None,
        }),
    )
    monkeypatch.setattr(
        service.specialist_system.runtime.engine,
        "active_for_specialist",
        lambda *_args, **_kwargs: {
            "runtime_id": "rtm_test",
            "updated_at": "2026-08-29T08:00:00+00:00",
            "last_activity_at": "2026-08-29T08:00:00+00:00",
        },
    )


def test_idle_runtime_is_stopped(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(
        app_root=tmp_path,
        idle_ttl_seconds=1800,
        warm_session_ttl_seconds=14400,
    )
    _patch_idle(monkeypatch, reaper)
    stopped = []
    monkeypatch.setattr(
        service.specialist_system,
        "stop_instance",
        lambda **kwargs: stopped.append(kwargs),
    )

    result = reaper._inspect_instance(_payload(tmp_path), now=NOW)

    assert result["decision"] == "stopped_idle"
    assert stopped[0]["instance_id"] == "spi_abcdef1234567890"


def test_unsaved_environment_is_stopped_without_removing_container(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(app_root=tmp_path)
    _patch_idle(monkeypatch, reaper, dirty={"modified": True})
    stopped = []
    monkeypatch.setattr(service.specialist_system, "stop_instance", lambda **kwargs: stopped.append(kwargs))

    result = reaper._inspect_instance(_payload(tmp_path), now=NOW)

    assert result["decision"] == "stopped_idle"
    assert stopped[0]['instance_id'] == 'spi_abcdef1234567890'


def test_mapcore_paused_execution_protects_runtime(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(app_root=tmp_path)
    _patch_idle(monkeypatch, reaper)
    monkeypatch.setattr(service, '_mapcore_runtime_active', lambda *_args: True)
    assert reaper._inspect_instance(_payload(tmp_path), now=NOW)['decision'] == 'protected_execution'


def test_live_execution_protects_runtime(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(app_root=tmp_path)
    _patch_idle(
        monkeypatch,
        reaper,
        execution={
            "active": True,
            "active_session_ids": ["exec_7_active"],
            "has_execution_session": True,
            "last_activity_at": "2026-08-29T08:00:00+00:00",
        },
    )

    result = reaper._inspect_instance(_payload(tmp_path), now=NOW)

    assert result["decision"] == "protected_execution"


def test_live_chat_run_protects_runtime(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(app_root=tmp_path)
    _patch_idle(monkeypatch, reaper)
    monkeypatch.setattr(
        service.specialist_chat_run_service,
        "activity_for_specialist",
        lambda *_args, **_kwargs: {
            "active": True,
            "active_run_ids": ["crun_active"],
            "last_activity_at": "2026-08-29T08:00:00+00:00",
        },
    )

    result = reaper._inspect_instance(_payload(tmp_path), now=NOW)

    assert result["decision"] == "protected_chat"


def test_live_agent_turn_protects_runtime(monkeypatch, tmp_path):
    reaper = service.SpecialistRuntimeIdleReaper(app_root=tmp_path)
    _patch_idle(monkeypatch, reaper)
    monkeypatch.setattr(service, "has_live_turn_for_instance", lambda *_args: True)

    result = reaper._inspect_instance(_payload(tmp_path), now=NOW)

    assert result["decision"] == "protected_agent_turn"


def test_warm_execution_session_uses_longer_ttl(monkeypatch, tmp_path):
    payload = _payload(tmp_path)
    payload["updated_at"] = "2026-08-29T10:00:00+00:00"
    reaper = service.SpecialistRuntimeIdleReaper(
        app_root=tmp_path,
        idle_ttl_seconds=1800,
        warm_session_ttl_seconds=14400,
    )
    _patch_idle(
        monkeypatch,
        reaper,
        execution={
            "active": False,
            "has_execution_session": True,
            "last_activity_at": "2026-08-29T10:00:00+00:00",
        },
    )

    result = reaper._inspect_instance(payload, now=NOW)

    assert result["decision"] == "within_ttl"
    assert result["ttl_seconds"] == 14400
    assert result["warm_execution_session"] is True
