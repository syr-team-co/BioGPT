"""Multi-card workflows with local SQLite and real staged/published files.

The worker is deterministic: it computes an integer from its pinned inputs.
No Docker, model, shared project, network or external database is required.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import update
from test_mapcore_execution import (
    HUMAN, OWNER, REVIEWER, TOKEN, checkpoint, claim, confirm, control, finish, start, tool,
)
from test_mapcore_task_commands import SPECIALIST, commands as command_fixture, plan

from backend.services.files.task_unit_publication import publish
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import MapBinding
from backend.services.mapcore.store import HiResStore, MapCoreConflict, make_engine
from backend.services.mapcore.views import project_flow
from backend.services.runtime.task_run_cancel_service import finalize


commands = command_fixture


@pytest.fixture
def store(tmp_path):
    sql = HiResStore(make_engine("sqlite:///" + str(tmp_path / "workflow.db")))
    try:
        sql.initialize()
        sql.create_project("p1", name="Isolated")
        yield sql
    finally:
        sql.engine.dispose()


@pytest.fixture
def project(commands):
    return MapBinding(commands.store, "p1", commands.store.project("p1")["source_path"])


def queue(project, key, paths=(), *, output="tables/value.txt"):
    compact = plan(title=f"Stage {key}", inputs=list(paths), expected_outputs=[output])
    compact.pop("instruction")  # Current task-unit layout, not the legacy output layout.
    card = project.tasks().create(
        plan=compact, actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id=f"new:{key}",
    )
    return confirm(project.executions(), card, request=f"confirm:{key}")


def launch(project, run, *, already_claimed=False):
    runtime = project.executions()
    aid, rid = run["action_id"], run["execution_run_id"]
    if not already_claimed:
        assert claim(runtime, run, request=f"claim:{rid}")["claimed"]
    start(runtime, run, request=f"start:{rid}")
    return runtime.contract(aid, rid, owner=OWNER, token=TOKEN)


def deliver(project, run, contract):
    root = Path(project.project_path)
    value = 1 + sum(int((root / ref["path"]).read_text()) for ref in contract["input_refs"])
    return publish_value(project, run, contract, "tables/value.txt", str(value))


def publish_value(project, run, contract, output, content):
    runtime, files = project.executions(), project.files()
    aid, rid = run["action_id"], run["execution_run_id"]
    root = Path(project.project_path)
    path = contract["output_dir"] + "/" + output
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(content, encoding="utf-8")
    value = content if len(content) < 100 else f"{output}, {len(content)} characters"
    tool(runtime, run, "started", rid)
    tool(runtime, run, "completed", rid, result=str(value), exit_code=0)
    assert finish(runtime, run, outputs=[path], request=f"finish:{rid}")["status"] == "reviewing"
    artifacts = files.publish_outputs(aid, rid, paths=[path], request_id=f"register:{rid}")["artifact_ids"]
    review = dict(actor=REVIEWER, goal_status="met", conclusion=f"Result {value}", artifact_ids=artifacts)
    assert runtime.review(aid, rid, request_id=f"review:{rid}", **review)["status"] == "reviewing"
    destination = contract["result_output_dir"] + "/" + output
    assert not (root / destination).exists()
    assert publish(files, aid, rid)["status"] == "completed"
    assert runtime.review(aid, rid, request_id=f"final:{rid}", **review)["status"] == "completed"
    return destination


@pytest.mark.parametrize("parents", [
    [()] + [(i,) for i in range(9)],
    [(), (0,), (0,), (0,), (1, 2, 3), (4,)],
    [(), (), (0, 1), (0,), (1,), (2, 3), (2, 4), (5, 6)],
], ids=["long-chain", "fork-join", "two-sources-shared-inputs"])
def test_publication_and_pinned_lineage(project, parents):
    paths, runs, expected, edges = [], [], [], set()
    for index, upstream in enumerate(parents):
        run = queue(project, index, [paths[i] for i in upstream])
        contract = launch(project, run)
        assert {r["producer_execution_run_id"] for r in contract["input_refs"]} == {
            runs[i]["execution_run_id"] for i in upstream
        }
        paths.append(deliver(project, run, contract))
        expected.append(1 + sum(expected[i] for i in upstream))
        edges.update((runs[i]["action_id"], run["action_id"]) for i in upstream)
        runs.append(run)

    assert [int((Path(project.project_path) / path).read_text()) for path in paths] == expected
    head = project.store.project(project.project_id)["head_seq"]
    canvas = project_flow(project)
    assert {(e["source"], e["target"]) for e in canvas["edges"]} == edges
    assert len(canvas["nodes"]) == len(parents)
    assert all(row["action_status"] == "completed" for row in canvas["nodes"])
    assert project.store.project(project.project_id)["head_seq"] == head


def test_parallel_capacity_pause_cancel_and_retry_are_per_card(project):
    runtime = project.executions()
    runs = [queue(project, i) for i in range(4)]

    def take(run):
        return claim(runtime, run, capacity=2, request="race:" + run["execution_run_id"])["claimed"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        claimed = list(pool.map(take, runs))
    assert sum(claimed) == 2
    paused, cancelled = [run for run, held in zip(runs, claimed) if held]
    waiting, withdrawn = [run for run, held in zip(runs, claimed) if not held]
    pause_contract = launch(project, paused, already_claimed=True)
    cancel_contract = launch(project, cancelled, already_claimed=True)
    root = Path(project.project_path)
    partial = root / cancel_contract["output_dir"] / "partial.txt"
    partial.parent.mkdir(parents=True)
    partial.write_text("only the cancelled run")
    pa, pr = paused["action_id"], paused["execution_run_id"]
    ca, cr = cancelled["action_id"], cancelled["execution_run_id"]
    p = control(runtime, paused, "pause", request="pause")
    runtime.acknowledge_pause(pa, pr, owner=OWNER, token=TOKEN, pause_token=p["pause_token"], request_id="ack")
    control(runtime, cancelled, "cancel-run", request="cancel-running")
    assert finalize(project, ca, cr)["status"] == "stopping"
    assert partial.exists()
    assert not claim(runtime, waiting, request="still-full")["claimed"]
    control(runtime, withdrawn, "cancel-run", request="cancel-queued")
    assert finalize(project, withdrawn["action_id"], withdrawn["execution_run_id"])["status"] == "awaiting_confirmation"
    finish(runtime, cancelled, outcome="interrupted", request="exit")
    assert finalize(project, ca, cr)["status"] == "awaiting_confirmation"
    assert not partial.exists()
    assert project.tasks().read_control(pa)["status"] == "paused"
    assert claim(runtime, waiting, request="take-released")["claimed"]
    waiting_contract = launch(project, waiting, already_claimed=True)
    assert control(runtime, paused, "resume", version=1, request="continue")["execution_run_id"] == pr
    outputs = [deliver(project, paused, pause_contract), deliver(project, waiting, waiting_contract)]
    # Duplicate cancellation after another card publishes cannot remove its result.
    assert finalize(project, ca, cr)["status"] == "awaiting_confirmation"
    assert all((root / output).read_text() == "1" for output in outputs)
    assert sorted(n["action_status"] for n in project_flow(project)["nodes"]) == [
        "awaiting_confirmation", "awaiting_confirmation", "completed", "completed",
    ]


def test_resume_keeps_parent_and_sibling_outputs_and_rejects_late_exit(project):
    runtime = project.executions()
    parent = queue(project, "parent")
    source = deliver(project, parent, launch(project, parent))
    first = queue(project, "interrupted", [source])
    sibling = queue(project, "sibling", [source])
    old = launch(project, first)
    live = launch(project, sibling)
    aid = first["action_id"]
    cp = checkpoint(runtime, first)
    finish(runtime, first, outcome="failed", request="failed")
    sibling_result = deliver(project, sibling, live)
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=1, mode="resume", request_id="resume")
    second = confirm(runtime, first, request="confirm-resume")
    resumed = launch(project, second)
    assert resumed["input_refs"] == old["input_refs"]
    assert resumed["base_execution_run_id"] == first["execution_run_id"]
    assert resumed["checkpoint_ref"] == cp["checkpoint_ref"]
    assert resumed["output_dir"] != old["output_dir"]
    with pytest.raises(MapCoreConflict, match="Stale"):
        finish(runtime, first, outcome="failed", request="delayed-exit")
    resumed_result = deliver(project, second, resumed)
    report = queue(project, "join", [sibling_result, resumed_result])
    result = deliver(project, report, launch(project, report))
    assert [(Path(project.project_path) / path).read_text()
            for path in [source, sibling_result, resumed_result, result]] == ["1", "2", "2", "5"]


def test_same_specialist_and_request_ids_do_not_cross_projects(project, tmp_path):
    # One database, same card numbers, same relative output paths and request IDs.
    other_root = tmp_path / "second"
    other_root.mkdir()
    project.store.create_project("p2", name="Isolated", source_path=str(other_root))
    with project.store.engine.begin() as conn:
        conn.execute(update(db.projects).where(db.projects.c.project_id == "p2").values(authority="mapcore"))
    other = MapBinding(project.store, "p2", str(other_root))
    a, b = queue(project, "source"), queue(other, "source")
    left = deliver(project, a, launch(project, a))
    right = deliver(other, b, launch(other, b))
    assert left == right
    assert a["action_id"] != b["action_id"]
    left_child, right_child = queue(project, "consumer", [left]), queue(other, "consumer", [right])
    lc = launch(project, left_child)
    rc = launch(other, right_child)
    assert [r["producer_action_id"] for r in lc["input_refs"]] == [a["action_id"]]
    assert [r["producer_action_id"] for r in rc["input_refs"]] == [b["action_id"]]
    assert deliver(project, left_child, lc) == deliver(other, right_child, rc)
    for bound, parent, child in [(project, a, left_child), (other, b, right_child)]:
        assert project_flow(bound)["edges"] == [{"source": parent["action_id"], "target": child["action_id"]}]
