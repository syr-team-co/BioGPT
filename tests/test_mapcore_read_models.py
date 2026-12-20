from pathlib import Path

import pytest
from sqlalchemy import event
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.project_facade import workspace, update_project
from backend.services.mapcore.read_models import task_updates
from backend.services.mapcore.store import MapCoreConflict
from backend.services.mapcore.views import project_flow


def test_canvas_projection_and_unchanged_head_stream(live):
    import gzip
    from flask import Flask
    from backend.routes.project_flow_routes import _plan_json, project_flow_bp
    from backend.routes.mapcore_stream import response
    from test_mapcore_execution import confirm, claim, start, tool

    root, commands = live
    bound = resolve(root)
    runtime = bound.executions()
    run = confirm(runtime, create(commands, "active", inputs=[]))
    claim(runtime, run)
    start(runtime, run)
    full = project_flow(bound)
    hints = task_updates(bound, with_revision=True)
    assert hints["updates"] == task_updates(bound)
    assert task_updates(bound, with_revision=True, since=hints["revision"])["unchanged"]
    assert not task_updates(bound, with_revision=True, since="another:1").get("unchanged")
    compact = project_flow(bound, compact=True)
    node = compact["nodes"][0]
    assert compact["edges"] == full["edges"]
    assert not set(node).intersection(("result_digest", "outputs", "output_files", "current_result_files"))
    assert node["action_status"] == "running"
    assert project_flow(bound, detail_id=node["id"]) == {
        **full["nodes"][0], "card_revision": node["card_revision"]}
    assert project_flow(bound, detail_id="another") is None
    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    canvas_url = "/api/biolab/project-flow/plan?view=canvas"
    tool(runtime, run, "started")
    assert bound.store.project(bound.project_id)["head_seq"] == compact["map_revision"]
    with app.test_request_context(canvas_url, headers={"Accept-Encoding": "gzip"}):
        resp = app.process_response(_plan_json([compact] * 4)[0])
        assert resp.headers["Content-Encoding"] == "gzip"
        assert app.json.loads(gzip.decompress(resp.data))["data"][0] == compact
        stream = response(bound, compact=True, since=compact["map_revision"])
        it = iter(stream.response)
        assert next(it).startswith(": synchronized")
        assert "activity_update" in next(it)
        stream.close()
    with app.test_request_context(canvas_url, headers={"Accept-Encoding": "gzip;q=0"}):
        assert not app.process_response(_plan_json([compact] * 4)[0]).headers.get("Content-Encoding")
        stream = response(bound, compact=True, since=compact["map_revision"] - 1)
        assert "plan_update" in next(iter(stream.response))
        stream.close()


def test_workspace_edit_uses_sql_and_detects_stale_edits(live):
    root, commands = live
    aid = create(commands)["action_id"]
    bound = resolve(root)
    before = workspace(bound)
    assert before["needs_your_decision"][0]["task_id"] == aid
    data = {
        "name": "Research",
        "description": "A project",
        "objective": "Answer the question",
        "expected_metadata_version": before["project"]["metadata_version"],
        "expected_goal_version": before["project"]["goal_version"],
    }
    result = update_project(bound, data)
    assert result["objective"] == "Answer the question"
    assert result["name"] == "Research"
    with pytest.raises(MapCoreConflict):
        update_project(bound, data)
    assert not (Path(root) / ".biolab/project_service/project.json").exists()


def test_workspace_overview_keeps_visible_fields_without_reading_artifacts(live):
    from test_mapcore_execution import confirm, claim, start

    root, commands = live
    bound = resolve(root)
    create(commands, "pending", inputs=[])
    runtime = bound.executions()
    receipt = confirm(runtime, create(commands, "active", inputs=[]))
    claim(runtime, receipt)
    start(runtime, receipt)
    full = workspace(bound)
    statements = []

    def count(_conn, _cursor, statement, params, *_args):
        statements.append((statement, params))

    event.listen(bound.store.engine, "before_cursor_execute", count)
    try:
        overview = workspace(bound, overview=True)
    finally:
        event.remove(bound.store.engine, "before_cursor_execute", count)
    assert overview["project"] == full["project"]
    assert overview["resources"] == full["resources"]
    for area in ("needs_your_decision", "in_progress"):
        assert len(overview[area]) == len(full[area]) == 1
        card = overview[area][0]
        assert {"task_id", "title", "status", "task_version"}.issubset(card)
        assert not {"run_history", "outputs", "input_refs", "activity"}.intersection(card)
        assert card == {k: full[area][0].get(k) for k in card}
    assert not any("artifact" in params or "tool_calls" in sql for sql, params in statements)


def test_upstream_hint_and_compact_history_do_not_change_map(live):
    root, commands = live
    upstream = create(commands, "upstream")["action_id"]
    consumer = create(commands, "consumer")["action_id"]
    bound = resolve(root)
    with bound.store.transaction("p1") as tx:
        for aid, rid, refs in [
            (upstream, "r1", []),
            (consumer, "r2", [{"producer_action_id": upstream, "producer_execution_run_id": "r1"}]),
            (upstream, "r3", []),
        ]:
            tx.put(
                "execution_run",
                aid + ":" + rid,
                {
                    "action_id": aid,
                    "execution_run_id": rid,
                    "status": "completed",
                    "input_refs": refs,
                    "output_dir": "outputs/" + rid,
                    "tool_calls": [{"result": "large trace" * 10000}],
                },
                expected_revision=0,
                actor=Actor("system", "test"),
                event_type="entity.imported",
                idempotency_key="run:" + rid,
            )
            tx.put(
                "artifact",
                rid,
                {
                    "path": "outputs/" + rid + "/report.md",
                    "availability": "available",
                    "producer_action_id": aid,
                    "producer_execution_run_id": rid,
                },
                expected_revision=0,
                actor=Actor("system", "test"),
                event_type="entity.imported",
                idempotency_key="artifact:" + rid,
            )
    head = bound.store.project("p1")["head_seq"]
    assert task_updates(bound)[consumer]["candidates"][0]["execution_run_id"] == "r3"
    assert "large trace" not in str(project_flow(bound))
    assert bound.store.project("p1")["head_seq"] == head


def test_canvas_read_count_does_not_scale_with_card_count(live):
    root, commands = live
    bound = resolve(root)
    statements = []

    def count(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    def read():
        statements.clear()
        event.listen(bound.store.engine, "before_cursor_execute", count)
        try:
            nodes = project_flow(bound)["nodes"]
        finally:
            event.remove(bound.store.engine, "before_cursor_execute", count)
        return {node["id"]: node["title"] for node in nodes}, len(statements)

    expected = {}
    for i in range(12):
        title = f"Chart {i}"
        expected[create(commands, f"new-{i}", title=title, inputs=[])["action_id"]] = title
        if not i:
            _, single = read()
    content, multiple = read()
    assert content == expected
    assert multiple == single


def test_batch_reads_only_requested_frozen_revisions(live):
    from backend.services.mapcore.read_models import pinned_payloads

    root, commands = live
    bound = resolve(root)
    for title in ("One", "Two"):
        create(commands, title, title=title, inputs=[])
    rows = bound.store.list_entities("p1", entity_type="task")["items"]
    with bound.store.read_snapshot() as conn:
        ref = rows[0]["payload"]["plan_ref"]
        other = rows[1]["payload"]["plan_ref"]
        missing = {**other, "revision": other["revision"] + 1}
        plans = pinned_payloads(conn, "p1", "task_plan", [ref, ref, missing])
        assert set(plans) == {(ref["entity_id"], ref["revision"])}
        assert pinned_payloads(conn, "other", "task_plan", [ref]) == {}


def test_canvas_activity_is_current_bounded_and_read_only(live):
    from test_mapcore_execution import confirm, claim, start, tool
    root, commands = live
    task = create(commands, inputs=[])
    bound = resolve(root)
    runtime = bound.executions()
    receipt = confirm(runtime, task)
    claim(runtime, receipt)
    start(runtime, receipt)
    tool(runtime, receipt, "started", call_id="read", decision_summary="Read score table")
    tool(runtime, receipt, "completed", call_id="read", result="large trace" * 1000, exit_code=0)
    tool(runtime, receipt, "started", call_id="bad", decision_summary="Check plot")
    tool(runtime, receipt, "completed", call_id="bad", exit_code=1)
    tool(runtime, receipt, "started", call_id="plot", decision_summary="Plot threshold response " * 100)
    head = bound.store.project("p1")["head_seq"]
    node = project_flow(bound)["nodes"][0]
    assert "tool_calls" not in node and "large trace" not in str(node)
    preview = node["activity"]
    assert preview["run_id"] == receipt["execution_run_id"]
    assert preview["latest_call"]["call_id"] == "plot"
    assert preview["last_completed_call"]["call_id"] == "read"
    assert len(preview["latest_call"]["description"]) <= 240
    assert "args" not in preview["latest_call"] and "result" not in preview["latest_call"]
    assert bound.store.project("p1")["head_seq"] == head


def test_canvas_stream_sends_call_progress_without_a_map_revision(live, monkeypatch):
    import json
    from flask import Flask
    from backend.routes import mapcore_stream
    from test_mapcore_execution import confirm, claim, start, tool
    root, commands = live
    task = create(commands, inputs=[])
    bound = resolve(root)
    runtime = bound.executions()
    receipt = confirm(runtime, task)
    claim(runtime, receipt)
    start(runtime, receipt)
    head = bound.store.project("p1")["head_seq"]
    monkeypatch.setattr(mapcore_stream.time, "sleep", lambda _: None)
    with Flask(__name__).test_request_context():
        response = mapcore_stream.response(bound)
        stream = iter(response.response)
        first = json.loads(next(stream).removeprefix("data: "))
        assert first["type"] == "plan_update"
        tool(runtime, receipt, "started", decision_summary="Draw current plot")
        progress = json.loads(next(stream).removeprefix("data: "))
        assert progress["type"] == "activity_update" and "plan" not in progress
        assert progress["activity"][receipt["execution_run_id"]]["latest_call"]["status"] == "running"
        tool(runtime, receipt, "completed", result="Large evidence stays in details", exit_code=0)
        completed = json.loads(next(stream).removeprefix("data: "))
        assert completed["activity"][receipt["execution_run_id"]]["last_completed_call"]["call_id"] == "call1"
        assert "Large evidence" not in str(completed)
        assert bound.store.project("p1")["head_seq"] == head
        response.close()


def test_native_output_browser_uses_mapcore_not_fenced_bundle_files(live, monkeypatch):
    from backend.services.files.output_bundle_service import build_output_bundle
    from backend.services.files import task_bundle_service as legacy
    root, commands = live
    receipt = create(commands, inputs=[])
    bound = resolve(root)
    state, action = bound.tasks().current(receipt['action_id'])
    output = Path(root) / state['root_dir']
    (output / 'plots').mkdir(parents=True)
    (output / 'plots' / 'figure.svg').write_text('<svg/>')
    (output / '.work').mkdir()
    (output / '.work' / 'not-published.txt').write_text('working')
    def fenced(*args, **kwargs):
        raise AssertionError('Native output browsing must not read legacy task JSON')
    monkeypatch.setattr(legacy, 'states', fenced)
    head = bound.store.project('p1')['head_seq']
    result = build_output_bundle(project_path=root, root_path=state['root_dir'], action_id=receipt['action_id'])
    assert [f['name'] for f in result['files']] == ['figure.svg']
    assert result['files'][0]['previewable'] is True
    with pytest.raises(ValueError, match='does not belong'):
        build_output_bundle(project_path=root, root_path='outputs/another', action_id=receipt['action_id'])
    assert bound.store.project('p1')['head_seq'] == head


def test_actual_references_require_successful_reads_not_plan_mentions(live):
    from test_mapcore_execution import confirm, claim, start, tool
    from test_mapcore_task_commands import plan, SPECIALIST
    root, tasks = live
    resource = {"mode": "referenced", "references": [
        {"source_type": "file", "location": "docs/guide.md", "summary": "Guide"},
        {"source_type": "file", "location": "docs/unread.md", "summary": "Unread"}]}
    skill = {'location': '/workspace/skills/guide/SKILL.md', 'reason': 'Analysis guide'}
    receipt = tasks.create(plan=plan(inputs=[], code_provenance=resource, planned_skills=[skill,
        {'location': '/workspace/skills/unread/SKILL.md', 'reason': 'Unused guide'}]), actor=SPECIALIST,
                           worker_id=1, worker_type="analysis", request_id="refs")
    runtime = resolve(root).executions()
    run = confirm(runtime, receipt)
    claim(runtime, run)
    start(runtime, run)
    for call_id, path, code in [("used", "/workspace/project_data/docs/guide.md", 0),
                                ("error", "docs/unread.md", 1),
                                ("data", "raw/input.csv", 0),
                                ("extra", "scripts/other.R", 0),
                                ('skill', skill['location'], 0),
                                ('unplanned_skill', '/workspace/skills/other/SKILL.md', 0)]:
        tool(runtime, run, "started", call_id=call_id, args={"path": path})
        tool(runtime, run, "completed", call_id=call_id, exit_code=code)
    head = tasks.store.project("p1")["head_seq"]
    unit = tasks.unit_view(receipt["action_id"], run_id=run["execution_run_id"])
    assert [r["call_id"] for r in unit["run"]["references"]] == ["used"]
    assert [s['call_id'] for s in unit['run']['skills']] == ['skill']
    assert unit['run']['skills'][0]['title'] == 'guide'
    assert unit["run"]["plan"]["code_provenance"] == resource
    assert tasks.store.project("p1")["head_seq"] == head
    with pytest.raises(ValueError, match="not found"):
        tasks.unit_view(receipt["action_id"], run_id="another-task-run")
