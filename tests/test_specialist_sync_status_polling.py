"""Polls of the Specialist sync status share one recent result and one computation.

The comparison hashes two workspaces and takes seconds on a slow project disk. Overlapping polls filled the
browser's per-host connections and delayed Run/Stop by minutes (2026-12-05)."""
import threading
import time

import pytest

from backend.routes import worker_routes as routes


@pytest.fixture
def computed(monkeypatch):
    calls = []
    release = threading.Event()
    release.set()

    def compute(project, instance):
        calls.append((project, instance))
        release.wait(5)
        return {"instance_id": instance, "n": len(calls), "nested": {"paths": []}}
    monkeypatch.setattr(routes, "_compute_project_specialist_sync_status", compute)
    monkeypatch.setattr(routes, "_sync_status_cache", {})
    monkeypatch.setattr(routes, "_sync_status_locks", {})
    return calls, release


def test_polls_reuse_a_recent_result_per_specialist(computed):
    calls, _ = computed
    first = routes._polled_project_specialist_sync_status("/p", "a")
    second = routes._polled_project_specialist_sync_status("/p", "a")
    other = routes._polled_project_specialist_sync_status("/p", "b")
    assert first == second and first["n"] == 1 and other["instance_id"] == "b"
    assert calls == [("/p", "a"), ("/p", "b")]
    second["nested"]["paths"].append("x")                    # callers cannot corrupt the shared result
    assert routes._polled_project_specialist_sync_status("/p", "a")["nested"]["paths"] == []


def test_result_expires_and_fresh_bypasses(computed, monkeypatch):
    calls, _ = computed
    routes._polled_project_specialist_sync_status("/p", "a")
    assert routes._polled_project_specialist_sync_status("/p", "a", fresh=True)["n"] == 2
    assert routes._polled_project_specialist_sync_status("/p", "a")["n"] == 2   # the fresh result is shared
    monkeypatch.setattr(routes, "_SYNC_STATUS_TTL_SECONDS", 0.0)
    assert routes._polled_project_specialist_sync_status("/p", "a")["n"] == 3
    assert len(calls) == 3


def test_mutating_flows_refresh_the_shared_result(computed):
    calls, _ = computed
    routes._polled_project_specialist_sync_status("/p", "a")
    after_mutation = routes._serialize_project_specialist_sync_status("/p", "a")   # always computes
    assert after_mutation["n"] == 2
    assert routes._polled_project_specialist_sync_status("/p", "a")["n"] == 2
    assert len(calls) == 2


def test_concurrent_polls_compute_once(computed):
    calls, release = computed
    release.clear()
    results = []
    threads = [threading.Thread(target=lambda: results.append(routes._polled_project_specialist_sync_status("/p", "a")))
               for _ in range(6)]
    for thread in threads:
        thread.start()
    deadline = time.time() + 2
    while not calls and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)
    assert len(calls) == 1                                    # the others wait instead of starting their own
    release.set()
    for thread in threads:
        thread.join(5)
    assert len(results) == 6 and {r["n"] for r in results} == {1} and len(calls) == 1


def test_failed_computation_is_not_cached(computed, monkeypatch):
    calls, _ = computed

    def broken(project, instance):
        raise KeyError("Specialist instance not found")
    monkeypatch.setattr(routes, "_compute_project_specialist_sync_status", broken)
    with pytest.raises(KeyError):
        routes._polled_project_specialist_sync_status("/p", "gone")
    assert ("/p", "gone") not in routes._sync_status_cache
