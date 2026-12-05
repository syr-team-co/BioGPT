import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.services.runtime import native_session_reaper_service as reaper
from backend.services.shared import native_model_session as sessions

NOW = 2_000_000_000
DAY = 86400


@pytest.fixture
def cache(monkeypatch, tmp_path):
    monkeypatch.setattr(sessions, "ROOT", tmp_path / "cursors")
    monkeypatch.setattr(sessions, "work_root", lambda: tmp_path / "work")
    monkeypatch.setattr(reaper, "_CODEX_DELETE_RETRY_AT", 0)
    return tmp_path


def owned(cache, *, days=40, host=None, provider="claude_code"):
    home = cache / "native-home"
    home.mkdir(exist_ok=True)
    key = [provider, str(home / "auth.json") if provider == "codex" else str(home), "model"]
    context = {"scope": str(uuid4()), "host": host or {"kind": "chat"}}
    with sessions.session_cursor(key, context, [{"role": "user", "content": "hello"}]) as c:
        c.commit({"role": "assistant", "content": "done"})
        path, sid, work = c.path, c.session_id, c.workdir
    state = json.loads(path.read_text())
    state["updated_at"] = state["touched_at"] = NOW - days * DAY
    state["native_sessions"][0]["updated_at"] = NOW - days * DAY
    path.write_text(json.dumps(state))
    os.utime(path, (NOW - days * DAY, NOW - days * DAY))
    transcript = (
        home / "projects" / reaper.re.sub(r"[^a-zA-Z0-9]", "-", str(work)) / (sid + ".jsonl")
    )
    if provider == "claude_code":
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text("private native transcript")
    return SimpleNamespace(
        path=path,
        sid=sid,
        home=home,
        work=work,
        transcript=transcript,
        key=key,
        context=context,
        state=state,
    )


def test_expired_owned_claude_cache_removed_without_touching_auth_or_evidence(cache):
    c = owned(cache)
    auth = c.home / ".credentials.json"
    auth.write_text("must not read or delete")
    other = c.transcript.with_name(str(uuid4()) + ".jsonl")
    other.write_text("unrelated CLI chat")
    results = cache / "project" / "outputs" / "report.md"
    results.parent.mkdir(parents=True)
    results.write_text("published result")
    c.work.mkdir(parents=True)
    (c.work / "system.txt").write_text("transient prompt")
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["native_sessions"] == result["scopes"] == result["workdirs"] == 1
    assert not c.transcript.exists() and not c.path.parent.exists() and not c.work.exists()
    assert auth.read_text() == "must not read or delete"
    assert other.read_text() == "unrelated CLI chat" and results.read_text() == "published result"
    assert reaper.NativeSessionReaper().run_once(now=NOW)["native_sessions"] == 0
    # Cache eviction does not replay a tool or lose the authoritative host input.
    with sessions.session_cursor(
        c.key, c.context, [{"role": "user", "content": "hello"}]
    ) as cursor:
        assert not cursor.resumed and cursor.session_id != c.sid


def test_recent_chat_not_collected_and_empty_cwd_is_recreated_for_resume(cache):
    c = owned(cache, days=2)
    assert not c.work.exists()  # prompt-free native cwd is ephemeral
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["scopes"] == 0 and c.transcript.exists()
    with sessions.session_cursor(
        c.key,
        c.context,
        [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "next"},
        ],
    ) as cursor:
        assert cursor.workdir.is_dir() and cursor.resumed and cursor.session_id == c.sid
    assert not c.work.exists()


def test_active_native_request_lock_prevents_cleanup(cache):
    c = owned(cache)
    with sessions.session_lock(c.path.parent.name):
        result = reaper.NativeSessionReaper().run_once(now=NOW)
        assert result["busy"] == 1 and c.path.exists() and c.transcript.exists()
    assert reaper.NativeSessionReaper().run_once(now=NOW)["scopes"] == 1


@pytest.mark.parametrize("state", ["running", "paused", "interrupted", "queued", "unknown"])
def test_protected_run_is_not_evicted_by_age_or_orphan_scan(cache, monkeypatch, state):
    c = owned(cache, days=400, host={"kind": "run", "run_id": state, "project_path": "project"})
    c.work.mkdir(parents=True)
    (c.work / "system.txt").write_text("prompt")
    os.utime(c.work, (NOW - 400 * DAY, NOW - 400 * DAY))
    monkeypatch.setattr(reaper, "_run_state", lambda host: (True, 0))
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["protected"] == 1 and result["scopes"] == 0
    assert c.path.exists() and c.transcript.exists() and (c.work / "system.txt").exists()


def test_terminal_run_uses_shorter_ttl_and_final_host_activity(cache, monkeypatch):
    c = owned(cache, days=10, host={"kind": "run", "run_id": "r1", "project_path": "project"})
    monkeypatch.setattr(reaper, "_run_state", lambda host: (False, NOW - DAY))
    assert reaper.NativeSessionReaper().run_once(now=NOW)["scopes"] == 0
    monkeypatch.setattr(reaper, "_run_state", lambda host: (False, NOW - 8 * DAY))
    assert reaper.NativeSessionReaper().run_once(now=NOW)["scopes"] == 1
    assert not c.transcript.exists()


def test_sql_outage_protects_cache_and_does_not_abort_other_scopes(cache, monkeypatch):
    c = owned(cache, host={"kind": "run", "run_id": "r1", "project_path": "project"})
    chat = owned(cache)
    real = reaper._run_state

    def status(host):
        if host["kind"] == "run":
            raise ConnectionError("SQL offline")
        return real(host)

    monkeypatch.setattr(reaper, "_run_state", status)
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["errors"] == 1 and c.path.exists() and c.transcript.exists()
    assert not chat.path.exists()


def test_retired_native_ids_are_tracked_and_collected_without_dropping_current_chat(cache):
    c = owned(cache, days=40)
    # A context edit forces a rebuild within the same host scope.
    with sessions.session_cursor(
        c.key, c.context, [{"role": "user", "content": "edited"}]
    ) as cursor:
        cursor.commit({"role": "assistant", "content": "new"})
        sid = cursor.session_id
    state = json.loads(c.path.read_text())
    assert {s["id"] for s in state["native_sessions"]} == {c.sid, sid}
    state["updated_at"] = state["touched_at"] = NOW - DAY
    state["native_sessions"][-1]["updated_at"] = NOW - DAY
    c.path.write_text(json.dumps(state))
    os.utime(c.path, (NOW - DAY, NOW - DAY))
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["native_sessions"] == 1 and result["scopes"] == 0
    assert not c.transcript.exists()
    assert [s["id"] for s in json.loads(c.path.read_text())["native_sessions"]] == [sid]


def test_orphan_workdir_cleanup_is_bounded_nonrecursive_and_ignores_unknown_names(cache):
    work = sessions.work_root() / ("a" * 64)
    work.mkdir(parents=True)
    (work / "system.txt").write_text("stale transient prompt")
    os.utime(work, (NOW - 2 * DAY, NOW - 2 * DAY))
    unknown = work.with_name("human-folder")
    unknown.mkdir()
    (unknown / "keep").write_text("keep")
    occupied = work.with_name("b" * 64)
    occupied.mkdir()
    (occupied / "unknown.txt").write_text("keep")
    os.utime(occupied, (NOW - 2 * DAY, NOW - 2 * DAY))
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["workdirs"] == 1 and not work.exists()
    assert (unknown / "keep").exists() and (occupied / "unknown.txt").exists()


@pytest.mark.parametrize("target", ["transcript", "workdir", "cursor"])
def test_symlink_escape_is_not_followed(cache, target):
    c = owned(cache)
    external = cache / "external"
    if target == "transcript":
        external.write_text("unrelated transcript")
        c.transcript.unlink()
        c.transcript.symlink_to(external)
    elif target == "workdir":
        external.mkdir()
        (external / "system.txt").write_text("unrelated prompt")
        c.work.parent.mkdir(exist_ok=True)
        c.work.symlink_to(external, target_is_directory=True)
    else:
        external.write_text(c.path.read_text())
        c.path.unlink()
        c.path.symlink_to(external)
    result = reaper.NativeSessionReaper().run_once(now=NOW)
    assert result["errors"] > 0 and result["native_sessions"] == 0
    assert external.exists() and c.path.exists()


def test_unowned_legacy_cursor_is_not_guessed_or_deleted(cache):
    c = owned(cache)
    c.state.pop("ownership")
    c.path.write_text(json.dumps(c.state))
    assert reaper.NativeSessionReaper().run_once(now=NOW)["protected"] == 1
    assert c.transcript.exists()


def test_failed_vendor_delete_keeps_cursor_for_retry(cache, monkeypatch):
    c = owned(cache, provider="codex")
    calls = []

    def fail(*args):
        calls.append(args)
        raise RuntimeError("Vendor API unavailable")

    monkeypatch.setattr(reaper, "_delete_codex", fail)
    assert reaper.NativeSessionReaper().run_once(now=NOW)["errors"] == 1
    assert c.path.exists() and calls[0] == (c.home, c.sid, c.work)
    monkeypatch.setattr(reaper, "_delete_codex", lambda *args: None)
    assert reaper.NativeSessionReaper().run_once(now=NOW)["scopes"] == 1


@pytest.mark.parametrize("wrong_owner", [True, False])
def test_codex_cleanup_verifies_cwd_and_uses_delete_without_model_turn(
    cache, monkeypatch, wrong_owner
):
    from backend.services.shared import claude_code_service, codex_resume_service

    c = owned(cache, provider="codex")
    requests = []

    class Rpc:
        def __init__(self, *args):
            pass

        def request(self, method, params):
            requests.append(method)
            if method == "thread/read":
                return {"thread": {"id": c.sid, "cwd": "wrong" if wrong_owner else str(c.work)}}
            return {}

    monkeypatch.setattr(codex_resume_service, "Rpc", Rpc)
    monkeypatch.setattr(codex_resume_service, "_spawn", lambda *a: object())
    monkeypatch.setattr(claude_code_service, "_write", lambda *a: None)
    monkeypatch.setattr(claude_code_service, "_terminate", lambda *a: None)
    if wrong_owner:
        with pytest.raises(ValueError, match="owner"):
            reaper._delete_codex(c.home, c.sid, c.work)
        assert requests == ["initialize", "thread/read"]
    else:
        reaper._delete_codex(c.home, c.sid, c.work)
        assert requests == ["initialize", "thread/read", "thread/delete"]


def test_startup_disable_switch_and_defaults(monkeypatch):
    monkeypatch.setenv("NATIVE_SESSION_REAPER_ENABLED", "0")
    assert reaper.start_native_session_reaper() is None
    r = reaper.NativeSessionReaper()
    assert (r.run_ttl, r.chat_ttl, r.orphan_ttl) == (7 * DAY, 30 * DAY, DAY)


def test_older_codex_cli_without_delete_retains_cache_and_retries_later(cache, monkeypatch):
    from backend.services.shared import claude_code_service, codex_resume_service

    c = owned(cache, provider="codex")
    calls = []

    class Rpc:
        def __init__(self, *args):
            pass

        def request(self, method, params):
            calls.append(method)
            if method == "thread/read":
                return {"thread": {"id": c.sid, "cwd": str(c.work)}}
            if method == "thread/delete":
                raise RuntimeError("Invalid request: unknown variant `thread/delete`")
            return {}

    monkeypatch.setattr(codex_resume_service, "Rpc", Rpc)
    monkeypatch.setattr(codex_resume_service, "_spawn", lambda *a: object())
    monkeypatch.setattr(claude_code_service, "_write", lambda *a: None)
    monkeypatch.setattr(claude_code_service, "_terminate", lambda *a: None)
    r = reaper.NativeSessionReaper()
    assert r.run_once(now=NOW)["protected"] == 1 and c.path.exists()
    calls.clear()
    assert r.run_once(now=NOW)["protected"] == 1 and calls == []


def test_run_state_checks_authoritative_sql_status_and_runtime_activity(cache, monkeypatch):
    from contextlib import contextmanager

    from backend.services.mapcore import binding

    rows = [
        {
            "status": "paused",
            "payload": {"runtime_active": False},
            "updated_at": "2026-11-01T01:00:00+00:00",
        }
    ]

    class Store:
        @contextmanager
        def read_snapshot(self):
            yield self

        def execute(self, stmt):
            # Assert the lookup is scoped to both project and exact Run ID.
            sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
            assert "execution_run" in sql and "run-1" in sql and "project-1" in sql
            return self

        def mappings(self):
            return self

        def first(self):
            return rows[0]

    monkeypatch.setattr(
        binding, "resolve", lambda _: SimpleNamespace(store=Store(), project_id="project-1")
    )
    host = {"kind": "run", "project_path": "project", "run_id": "run-1"}
    for status in ("paused", "interrupted", "queued", "running", "reviewing"):
        rows[0]["status"] = status
        assert reaper._run_state(host)[0]
    for status in ("completed", "failed", "needs_attention", "cancelled"):
        rows[0]["status"] = status
        assert reaper._run_state(host)[0] is False
        rows[0]["payload"]["runtime_active"] = True
        assert reaper._run_state(host)[0]
        rows[0]["payload"]["runtime_active"] = False
    rows[0] = None
    assert reaper._run_state(host)[0]
