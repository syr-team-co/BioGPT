from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.specialist import skill_catalog_service as catalog_service
from backend.services.biolab.worker import worker_agent_loop_service as loop


def _catalog(tmp_path, name="manuscript", *, title="Scientific Manuscript Writing", body="Read the evidence before writing.\n"):
    skill = tmp_path / "skills" / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(body, encoding="utf-8")
    return catalog_service.catalog_from_records([{
        "id": name, "display_name": title, "description": "Write papers", "skill_dir": str(skill),
    }], workspace_path=str(tmp_path))


def test_catalog_only_exposes_identity_description_and_tool_readable_location(tmp_path):
    catalog = _catalog(tmp_path)
    prompt = catalog_service.render_skill_catalog(catalog)
    assert "Scientific Manuscript Writing" in prompt
    assert "/workspace/skills/manuscript/SKILL.md" in prompt
    assert "Read the evidence before writing." not in prompt
    assert str(tmp_path) not in prompt
    assert '"_path"' not in prompt


@pytest.mark.parametrize("reference", ["Scientific Manuscript Writing", "manuscript", "/workspace/skills/manuscript/SKILL.md"])
def test_legacy_label_id_and_catalog_path_bind_to_same_system_record(tmp_path, reference):
    planned, warnings = catalog_service.bind_planned_skills([{"skill_id": reference, "display_name": "Model invented label"}], _catalog(tmp_path))
    assert not warnings
    assert planned[0]["skill_id"] == "manuscript"
    assert planned[0]["display_name"] == "Scientific Manuscript Writing"
    assert "_path" not in planned[0]


def test_ambiguous_or_missing_names_do_not_become_verified_skills(tmp_path):
    catalog = _catalog(tmp_path) + _catalog(tmp_path, "another")
    for name in ("Scientific Manuscript Writing", "invented"):
        planned, warnings = catalog_service.bind_planned_skills([name], catalog)
        assert planned == [] and warnings
    assert catalog_service.bind_planned_skills([], catalog) == ([], [])


def test_on_demand_read_paginates_without_silently_truncating_or_running_tools(tmp_path):
    body = "Line of instructions.\n" * 600
    catalog = _catalog(tmp_path, body=body)
    location = catalog[0]["location"]
    content, next_line, reads = "", 1, []
    while next_line:
        page = catalog_service.read_catalog_skill(catalog, location, start_line=next_line)
        content += page["content"]
        reads.append(page["skill_read"])
        next_line = page["next_start_line"]
    assert content == body and len(reads) > 1
    assert not reads[0]["read_complete"]
    assert len({row["content_sha256"] for row in reads}) == 1
    assert catalog_service.read_catalog_skill(catalog, str(tmp_path / "skills/manuscript/SKILL.md")) is None
    assert catalog_service.read_catalog_skill(catalog, "/workspace/skills/../private/SKILL.md") is None


def test_catalog_rejects_external_symlink_and_missing_file(tmp_path):
    catalog = _catalog(tmp_path)
    instruction = Path(catalog[0]["_path"])
    instruction.unlink()
    outside = tmp_path / "private.md"
    outside.write_text("private", encoding="utf-8")
    instruction.symlink_to(outside)
    assert catalog_service.catalog_from_records([{"id": "manuscript", "skill_dir": str(instruction.parent)}], workspace_path=str(tmp_path)) == []
    with pytest.raises(ValueError, match="escapes"):
        catalog_service.read_catalog_skill(catalog, catalog[0]["location"])


def test_builtin_catalog_read_does_not_require_skill_copy_in_container():
    from backend.services.biolab.worker.worker_skill_registry_service import load_worker_skill_records
    catalog = catalog_service.catalog_from_records(load_worker_skill_records())
    entry = next(row for row in catalog if row["skill_id"] == "write_scientific_manuscript")
    result = catalog_service.read_catalog_skill(catalog, entry["location"])
    assert result["ok"] and result["content"]
    assert entry["location"].startswith("/workspace/.specialist/builtin-skills/")
    assert loop._execute_tool(None, "write_file", {"path": entry["location"], "content": "override"})[0] == 1


@pytest.mark.parametrize("transport", ["json", "native"])
def test_read_file_returns_server_receipt_in_both_tool_transports(tmp_path, monkeypatch, transport):
    catalog = _catalog(tmp_path)
    monkeypatch.setattr(catalog_service, "load_skill_catalog", lambda **_: catalog)
    monkeypatch.setattr(loop, "_build_messages", lambda *a, **k: [])
    monkeypatch.setattr(loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **k: None)
    calls = 0
    def complete(messages, *, use_tools):
        nonlocal calls
        calls += 1
        if calls == 1:
            args = {"path": catalog[0]["location"]}
            if transport == "native":
                return "Read writing guidance", [SimpleNamespace(id="call_read", function=SimpleNamespace(name="read_file", arguments=json.dumps(args)))]
            return json.dumps({"tool": "read_file", "args": args}), None
        return ("Done", []) if transport == "native" else (json.dumps({"final": "Done"}), None)
    ctx = loop._ToolContext(container=None, worker_id=1, pidfile=None, on_output=lambda *_: None)
    events = []
    result = loop._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message="Read guide", roster_entry_id="", mode="project-execution", project_path=str(tmp_path),
        ctx=ctx, max_steps=3, on_progress=lambda *_: None, should_stop=lambda: False,
        on_tool_event=lambda phase, record: events.append((phase, record)))
    assert result[0] == "Done"
    assert result[1][0]["skill_read"]["skill_id"] == "manuscript"
    assert result[1][0]["skill_read"]["read_complete"] is True
    assert "skill_read" not in events[0][1]
    # Reading a non-Skill cannot inherit the previous read's evidence.
    monkeypatch.setattr(loop, "_exec_quiet", lambda *_: (0, "ordinary file"))
    code, _ = loop._execute_tool(ctx, "read_file", {"path": "/workspace/notes.txt"})
    assert "skill_read" not in loop._tool_effects_for_context(ctx, "read_file", {}, code)


def test_observer_receipt_is_read_only_and_idempotent(tmp_path, monkeypatch):
    from backend.services.observer.observer_engine import observer_engine
    catalog = _catalog(tmp_path)
    receipt = catalog_service.read_catalog_skill(catalog, catalog[0]["location"])["skill_read"]
    records = []
    monkeypatch.setattr(observer_engine, "record", lambda **kw: records.append(kw))
    catalog_service.observe_skill_read(receipt, project_path=str(tmp_path), specialist_instance_id="spi_test", call_id="c1")
    assert records[0]["event_type"] == "specialist.skill.read"
    assert "content" not in records[0]["payload"]
    assert "_path" not in records[0]["payload"]


def test_disabled_skills_and_other_instances_are_not_catalogued(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path)
    assert catalog_service.catalog_from_records([{"id": "disabled", "skill_dir": str(Path(catalog[0]["_path"]).parent), "enabled": False}], workspace_path=str(tmp_path)) == []
    from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
    from backend.services.biolab.worker import worker_skill_registry_service
    monkeypatch.setattr(ProjectSpecialistInstanceRegistry, "get_instance", lambda *a, **k: None)
    monkeypatch.setattr(worker_skill_registry_service, "load_worker_skill_records", lambda **_: pytest.fail("must not fall back to global skills"))
    assert catalog_service.load_skill_catalog(project_path=str(tmp_path), specialist_instance_id="missing", worker_id=1) == []


def test_project_chat_reads_catalog_skill_without_task_card(tmp_path, monkeypatch):
    from backend.routes import worker_routes
    catalog = _catalog(tmp_path, body="Read evidence.\n" * 600)
    monkeypatch.setattr(catalog_service, "load_skill_catalog", lambda **_: catalog)
    observed = []
    monkeypatch.setattr(catalog_service, "observe_skill_read", lambda receipt, **kw: observed.append((receipt, kw)))
    result = worker_routes._execute_worker_tool(tool_name="read_specialist_file",
        tool_args={"path": catalog[0]["location"]}, current_folder=str(tmp_path),
        worker_type="writer", worker_name="Robin", worker_id=1, specialist_instance_id="spi_read", chat_run_id="chat1")
    assert result["ok"] and result["skill_read"]["skill_id"] == "manuscript"
    assert observed[0][1]["context"]["chat_run_id"] == "chat1"
    serialized = worker_routes._serialize_worker_tool_result(result)
    assert len(serialized) > 4000
    assert json.loads(serialized)["content"] == result["content"]
    assert json.loads(serialized)["next_start_line"]
    assert not (tmp_path / ".biolab/sessions/execution").exists()
