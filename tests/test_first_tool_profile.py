"""Cold capability batching is Run-local; it must preserve the reference resolver."""
import os
import shlex
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import pytest

from backend.services.biolab.worker import worker_runtime_service as rt
from backend.services.runtime import first_tool_profile as profile


@pytest.fixture(autouse=True)
def isolated_registry_cache(monkeypatch):
    monkeypatch.setattr(rt, "_RUNTIME_STATE_CACHE", {})


def test_frozen_flags_only_first_shell_measured_and_nested_scopes_reused(monkeypatch):
    events = []
    monkeypatch.setattr(profile, "record_event", lambda event, **kw: events.append((event, kw)))
    opts = {"source_fast_options": ["first_tool_timing", "warm_first_tool"]}
    for contract in ({}, opts, {"execution_profile_version": "source-first-v1"}):
        ctx = NS(execution_contract=contract)
        with profile.shell_scope(ctx):
            assert not profile.batched()
            profile.cache_result(True)
        assert not hasattr(ctx, "_first_shell_measured")
    ctx = NS(execution_contract={**opts, "execution_profile_version": "source-first-v1"})
    with profile.shell_scope(ctx):
        with profile.shell_scope(ctx):
            assert profile.batched()
            profile.count_probe()
        profile.report_probes()
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert not pool.submit(profile.batched).result()
    assert not profile.batched()
    with profile.shell_scope(ctx):
        assert profile.batched()
        profile.cache_result(True)
    assert events == [("first_tool.probe_count", {"attempt":1})]


def shell_fixture(tmp_path, monkeypatch):
    specialized = tmp_path / "specific worker's env"
    discovered = tmp_path / "new root" / "bin"
    alternate = tmp_path / "candidate bin"
    for directory, tools in [(specialized, ["path_tool"]), (alternate, ["path_tool","candidate_tool"]),
                             (discovered, ["discover_tool"])]:
        directory.mkdir(parents=True)
        for tool in tools:
            p = directory / tool
            p.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(tool+" 2.3\t'quoted'") + "\n")
            p.chmod(0o755)
    (alternate / "missing_tool").write_text("not an executable")
    monkeypatch.setattr(rt, "TOOL_CANDIDATES", {
        tool:(tool,str(alternate / tool)) for tool in ["path_tool", "candidate_tool", "discover_tool", "missing_tool"]})
    monkeypatch.setattr(rt, "DISCOVERY_ROOTS", [str(discovered.parent)])
    def run(container, cmd, **kwargs):
        p = subprocess.run(["bash","--noprofile","--norc","-c",cmd], capture_output=True,
                           env={**os.environ, "PATH":str(specialized) + ":/usr/bin:/bin"})
        return p.returncode, (p.stdout+p.stderr).decode()
    monkeypatch.setattr(rt.ContainerManager, "exec_command", run)
    return specialized


@pytest.mark.skipif(os.name=="nt" or not shutil.which("bash"), reason="POSIX tool probes")
def test_batch_matches_reference_path_discovery_versions_and_install_invalidation(tmp_path, monkeypatch):
    specialized = shell_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(rt.worker_registry_service, "PROJECT_ROOT", str(tmp_path))
    c = NS(id="a"*64, name="isolated-test", attrs={"Image":"mock-image", "State":{"StartedAt":"now"}})
    def facts(result):
        return {name:{k:v for k,v in values.items() if k!="checked_at"} for name, values in result["tools"].items()}
    reference = facts(rt.WorkerRuntime.inspect(1, container=c, force=True))
    assert [r["source"] for r in reference.values()] == ["path","candidate","discovery","probe"]
    with profile.profile_scope(optimize=True):
        result = rt.WorkerRuntime.inspect(1, container=c, force=True)
        assert facts(result) == reference
        with rt.WorkerRuntime.environment_mutation(1, container=c):
            new_tool = specialized / "missing_tool"
            new_tool.write_text("#!/bin/sh\necho new-version\n")
            new_tool.chmod(0o755)
            assert not rt.WorkerRuntime.load_state(1, container=c, allow_stale=True)
        assert not rt.WorkerRuntime.load_state(1, container=c, allow_stale=True)
        current = rt.WorkerRuntime.inspect(1, container=c)["tools"]["missing_tool"]
        assert (current["version"],current["path"]) == ("new-version",str(new_tool))


@pytest.mark.parametrize("out",["", "unexpected banner", "biogpt-tools-v1\0R\0path\0/opt/R\0"])
def test_incomplete_frames_rerun_reference_never_publish_partial_state(tmp_path, monkeypatch, out):
    monkeypatch.setattr(rt.worker_registry_service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(rt, "TOOL_CANDIDATES", {"R":("R",)})
    monkeypatch.setattr(rt.ContainerManager, "exec_command", lambda *a, **kw: (0,out))
    calls = []
    def fallback(c, tool):
        calls.append(tool)
        return {"available":True, "path":"/specific/R", "version":"actual", "source":"path"}
    monkeypatch.setattr(rt.WorkerRuntime, "_inspect_tool", fallback)
    c = NS(id="a"*64, name="isolated-test", attrs={"Image":"mock-image"})
    with profile.profile_scope(optimize=True):
        assert rt.WorkerRuntime.inspect(1, container=c)["tools"]["R"]["path"] == "/specific/R"
        assert calls == ["R"]


def test_broken_transport_is_not_a_negative_capability(monkeypatch):
    monkeypatch.setattr(rt.ContainerManager, "exec_command", lambda *a, **kw: (1,"[ContainerExecError]"))
    with pytest.raises(RuntimeError, match="transport failed"):
        rt._batch_inspect_tools(object(), ["R"])
