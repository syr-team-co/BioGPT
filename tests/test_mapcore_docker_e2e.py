"""Opt-in real Docker + SQL + Agent Tool Call loop; deterministic model replies.

No live provider calls or project data are used. The real run_shell/read_file
handlers, filesystem sandbox, process supervision and SQL evidence are exercised.
"""

import json
import os
import shlex
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_mapcore_live_adapters import live, store, start

from backend.services.biolab.worker import worker_agent_loop_service as agent
from backend.services.mapcore.events import Actor
from backend.services.runtime import mapcore_runner as runner
from backend.services.mapcore.views import project_flow

pytestmark = pytest.mark.skipif(
    os.getenv("MAPCORE_DOCKER_E2E") != "1", reason="opt-in isolated Docker acceptance"
)


@pytest.mark.parametrize("transport", ["json", "native"])
@pytest.mark.parametrize("layout", ["legacy", "task_unit"])
def test_docker_tool_loop_sql_evidence_and_isolated_stop(live, monkeypatch, transport, layout):
    import docker

    if layout == "task_unit":
        from test_task_unit_publication import new_unit
        from test_mapcore_execution import confirm
        from backend.services.mapcore.binding import resolve
        root, tasks = live
        receipt = new_unit(tasks)
        bound = resolve(root)
        unit_root = tasks.current(receipt["action_id"])[0]["root_dir"]
        prior = Path(root) / unit_root / "report.md"
        prior.parent.mkdir(parents=True, exist_ok=True)
        prior.write_text("Prior published report")
        execution = confirm(bound.executions(), receipt)
        aid, rid = receipt["action_id"], execution["execution_run_id"]
    else:
        bound, aid, rid = start(live)
    client = docker.from_env()
    nonce = uuid.uuid4().hex
    root = bound.project_path
    host = root
    container = client.containers.run(
        "biolab-base:latest",
        ["sleep", "600"],
        detach=True,
        name="mapcore-e2e-" + nonce[:12],
        labels={"mapcore.test-owner": nonce},
        volumes={host: {"bind": "/workspace/project_data", "mode": "rw"}},
        network_disabled=True,
        mem_limit="512m",
        nano_cpus=1_000_000_000,
        user="root",
    )
    try:
        monkeypatch.setattr(agent.ContainerManager, "_get_client", lambda: client)
        monkeypatch.setattr(
            agent.ContainerManager, "get_specialist_container_name", lambda _: container.name
        )
        monkeypatch.setattr(
            agent.WorkerRuntime, "apply_env_prefix", lambda worker_id, command, **kw: command
        )

        def quiet(worker_id, command, **kw):
            result = container.exec_run(["bash", "-lc", command], workdir="/workspace/project_data")
            return {"exit_code": result.exit_code, "output": result.output.decode()}

        monkeypatch.setattr(agent.WorkerRuntime, "exec", quiet)
        monkeypatch.setattr(
            agent,
            "_build_messages",
            lambda *a, **kw: [{"role": "user", "content": "Run the confirmed test plan."}],
        )
        from backend.services.specialist import skill_catalog_service

        monkeypatch.setattr(skill_catalog_service, "load_skill_catalog", lambda **kw: [])
        out = (
            "/workspace/project_data/" + bound.store.get_entity(bound.project_id, "execution_contract", aid + ":" + rid)["payload"]["output_dir"] + "/report.md"
        )
        turns = iter(
            [
                ("list_dir", {"path": str(Path(out).parent)}),
                (None, "I checked the folder. If you continue, I will generate the report."),
                (
                    "run_shell",
                    {
                        "command": 'printf "Measured value: 42\\n" > ' + shlex.quote(out),
                        "explanation": "Write the measured result",
                    },
                ),
                ("read_file", {"path": out}),
                ("finish_task", {"status": "completed", "summary": "Measured value is 42",
                                 "outputs": [out], "limitations": []}),
            ]
        )

        def complete(messages, *, use_tools):
            name, args = next(turns)
            if not name:
                return (
                    json.dumps({"final": args})
                    if transport == "json"
                    else args
                ), []
            if transport == "json":
                return json.dumps({"tool": name, "args": args}), []
            return "", [
                SimpleNamespace(
                    id=uuid.uuid4().hex,
                    function=SimpleNamespace(name=name, arguments=json.dumps(args)),
                )
            ]

        def loop(**kw):
            if layout == "task_unit":
                assert "may regenerate same-named deliverables" in kw["user_message"]
            ctx = agent._ToolContext(
                container=container,
                worker_id=1,
                pidfile=kw["pidfile"],
                on_output=lambda _: None,
                workdir="/workspace/project_data",
                project_path=root,
                specialist_instance_id="robin",
            )
            ctx.protect_project = True
            from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
            ctx.task_completion = TaskCompletionControl(kw["completion_verifier"])
            ctx.project_write_roots = [
                str(Path(out).parent)
            ]
            reply, calls, stopped, _ = agent._run_loop(
                completer=complete,
                transport=transport,
                worker_id=1,
                worker=None,
                user_message=kw["user_message"],
                roster_entry_id="e2e",
                mode="project-execution",
                project_path=root,
                ctx=ctx,
                max_steps=8,
                on_progress=lambda _: None,
                on_tool_event=kw["on_tool_event"],
                should_pause=kw["should_pause"],
                should_stop=kw["should_stop"],
                # This fixture's SQL owner is synthetic ("robin"), not an
                # installed project Specialist. Supply its isolated prompt
                # snapshot rather than reading the user's reusable Profile.
                specialist_context={"source": "project_instance", "files": {}},
            )
            return {"success": not stopped and ctx.task_completion.receipt is not None,
                    "reply": reply, "task_completion": ctx.task_completion.receipt}

        def review(bound, aid, rid, contract, paths, ids, summary):
            assert (Path(root) / paths[0]).read_text().strip() == "Measured value: 42"
            return bound.executions().review(
                aid,
                rid,
                actor=Actor("system", "observer-result-review"),
                goal_status="met",
                conclusion=summary,
                artifact_ids=ids,
                request_id="review",
            )

        runner.run_one(root, aid, rid, loop=loop, reviewer=review)
        view = project_flow(bound)["nodes"][0]
        if view["status"] != "success":
            pytest.fail(
                json.dumps(
                    {
                        "summary": bound.tasks().current(aid)[1].get("summary"),
                        "trace": bound.executions().trace(aid, rid),
                    },
                    ensure_ascii=False,
                )
            )
        trace = bound.executions().trace(aid, rid)["calls"]
        assert [call["tool"] for call in trace] == ["list_dir", "run_shell", "read_file", "finish_task"]
        assert view["outputs"] and "42" in view["summary"]
        if layout == "task_unit":
            record = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
            journal = bound.store.get_entity(bound.project_id, "file_operation", record["publication_operation_id"])["payload"]
            assert record["publication_status"] == "published"
            assert (Path(root) / journal["backup"] / "report.md").read_text() == "Prior published report"
            assert (Path(root) / unit_root / "report.md").read_text().strip() == "Measured value: 42"
            assert journal["file_changes"][0]["kind"] == "replaced"
        from backend.services.files import mapcore_filesystem

        probe = (
            Path(mapcore_filesystem.__file__).read_text()
            + """
p=Path('/workspace/project_data/rename_probe'); p.mkdir()
(p/'source').mkdir()
(p/'source'/'a.txt').write_text('preserved')
fs=ProjectFilesystem('/workspace/project_data')
fs.move_no_replace('rename_probe/source', 'rename_probe/destination')
assert (p/'destination'/'a.txt').read_text() == 'preserved'
(p/'other.txt').write_text('other')
fs.move_no_replace('rename_probe/other.txt', 'rename_probe/new.txt')
assert (p/'new.txt').read_text() == 'other'
"""
        )
        checked = container.exec_run(["python3", "-c", probe])
        assert checked.exit_code == 0, checked.output.decode()
        # Stopping one run cannot kill another concurrently executing process.
        command = agent._interruptible("sleep 60", "/tmp/mapcore_parallel.pid")
        container.exec_run(["bash", "-lc", command], detach=True)
        import time

        for _ in range(20):
            if container.exec_run(["test", "-s", "/tmp/mapcore_parallel.pid"]).exit_code == 0:
                break
            time.sleep(0.1)
        assert runner.quiesce("robin", rid)
        assert container.exec_run(["test", "-s", "/tmp/mapcore_parallel.pid"]).exit_code == 0
        assert runner.quiesce("robin", "parallel")
    finally:
        container.reload()
        assert container.labels.get("mapcore.test-owner") == nonce
        container.remove(force=True)
