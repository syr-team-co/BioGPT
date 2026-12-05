from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker import agent_session_service as sessions
from backend.services.biolab.worker import worker_agent_loop_service as loop
from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
from backend.services.specialist.prompt_context_service import (
    CONTEXT_FILES, FILE_CHAR_LIMIT, TOOLS_CHAR_LIMIT, CONTEXT_CHAR_BUDGET,
    OTHER_CONTEXT_CHAR_BUDGET, load_instance_prompt_context, render_context_blocks,
)


@pytest.fixture
def workspaces(tmp_path, monkeypatch):
    from backend.services.mapcore import binding
    from backend.services.specialist import instance_context_service
    monkeypatch.setattr(sessions, "PROJECT_ROOT", str(tmp_path / "library"))
    monkeypatch.setattr(sessions, "load_agent_session_summary", lambda *a, **kw: "")
    monkeypatch.setattr(loop, "load_agent_session_messages", lambda *a, **kw: [])
    monkeypatch.setattr(binding, "resolve", lambda *a, **kw: None)
    monkeypatch.setattr(instance_context_service, "load_worker_skill_records", lambda **kw: [])
    library = tmp_path / "library" / "instance" / "biolab_registry" / "workers" / "239"
    library.mkdir(parents=True)
    for name in CONTEXT_FILES:
        (library / name).write_text(f"LIBRARY {name}", encoding="utf-8")
    instances = []
    for label in ("ALPHA", "BETA"):
        project = tmp_path / label
        project.mkdir()
        instance = ProjectSpecialistInstanceRegistry().create_instance(
            project_path=str(project),
            profile=SpecialistProfile(profile_id="sp_robin", name="Robin", specialist_type="analysis",
                persona_prompt="STALE METADATA PERSONA", legacy_worker_id=239),
            roster_entry_id="roster_robin",
        )
        root = Path(instance.workspace_path)
        for name in CONTEXT_FILES:
            (root / name).write_text(f"{label} {name}", encoding="utf-8")
        skill = root / "skills" / f"{label.lower()}-guide" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {label.lower()}-guide\ndescription: {label} GUIDE\n---\n# Guide\nDo work carefully.", encoding="utf-8")
        instances.append(instance)
    return library, *instances


def task_prompt(instance, **kwargs):
    return sessions.build_agent_session_system_prompt(
        None, worker_id=239, mode="project-execution", project_path=instance.project_path,
        specialist_instance_id=instance.instance_id, **kwargs,
    )


def chat_prompt(instance, monkeypatch):
    from backend.routes import worker_routes
    def library_access(*a, **kw):
        pytest.fail("Project Chat must not inspect or write the library environment")
    monkeypatch.setattr(worker_routes, "_build_worker_runtime_environment_block", library_access)
    monkeypatch.setattr(worker_routes, "_build_worker_tool_notes_block", library_access)
    return worker_routes._build_worker_chat_system_prompt(
        worker_name="Old Robin", worker_type="Old type", worker_id=239,
        persona_prompt="STALE LIBRARY PERSONA", folder=instance.project_path,
        task_text="", script_text="", skill_playbook="STALE LIBRARY SKILLS",
        specialist_instance_id=instance.instance_id,
    )


def test_chat_and_task_use_same_project_files_and_skills_without_library_writes(workspaces, monkeypatch):
    library, alpha, beta = workspaces
    before = {str(p): p.read_bytes() for p in library.rglob("*") if p.is_file()}
    for instance, label, other in ((alpha, "ALPHA", "BETA"), (beta, "BETA", "ALPHA")):
        for prompt in (chat_prompt(instance, monkeypatch), task_prompt(instance)):
            for name in CONTEXT_FILES:
                assert f"{label} {name}" in prompt
            assert f"/workspace/skills/{label.lower()}-guide/SKILL.md" in prompt
            assert f"{other} MEMORY.md" not in prompt
            assert f"/workspace/skills/{other.lower()}-guide/SKILL.md" not in prompt
            assert "LIBRARY" not in prompt and "STALE METADATA PERSONA" not in prompt
    assert before == {str(p): p.read_bytes() for p in library.rglob("*") if p.is_file()}


def test_manage_still_uses_library_even_if_stale_instance_was_supplied(workspaces):
    _, alpha, _ = workspaces
    prompt = sessions.build_agent_session_system_prompt(
        None, worker_id=239, mode="package-manager", project_path=alpha.project_path,
        specialist_instance_id=alpha.instance_id,
        specialist_context=load_instance_prompt_context(project_path=alpha.project_path,
            specialist_instance_id=alpha.instance_id), skill_playbook_override="LIBRARY SKILLS",
    )
    for name in CONTEXT_FILES:
        assert f"LIBRARY {name}" in prompt
        assert f"ALPHA {name}" not in prompt


def test_next_turn_reads_edits_but_captured_context_is_immutable(workspaces, monkeypatch):
    library, alpha, beta = workspaces
    from backend.services.specialist.project_workspace_tool_service import write_project_specialist_file
    snapshot = load_instance_prompt_context(project_path=alpha.project_path,
        specialist_instance_id=alpha.instance_id, worker_id=239)
    old_task, old_chat = task_prompt(alpha, specialist_context=snapshot), chat_prompt(alpha, monkeypatch)
    write_project_specialist_file(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id,
        path="/workspace/MEMORY.md", content="ALPHA UPDATED MEMORY")
    assert "ALPHA UPDATED MEMORY" in task_prompt(alpha)
    assert "ALPHA UPDATED MEMORY" in chat_prompt(alpha, monkeypatch)
    assert "ALPHA UPDATED MEMORY" not in old_task + old_chat
    assert "ALPHA UPDATED MEMORY" not in task_prompt(alpha, specialist_context=snapshot)
    assert "ALPHA UPDATED MEMORY" not in task_prompt(beta)
    assert (library / "MEMORY.md").read_text() == "LIBRARY MEMORY.md"


def test_missing_instance_file_never_falls_back_to_library(workspaces, monkeypatch):
    _, alpha, _ = workspaces
    (Path(alpha.workspace_path) / "MEMORY.md").unlink()
    for prompt in (chat_prompt(alpha, monkeypatch), task_prompt(alpha)):
        assert "LIBRARY MEMORY.md" not in prompt and "ALPHA MEMORY.md" not in prompt
    status = sessions.agent_session_context_status(239, project_path=alpha.project_path,
        mode="project-execution", specialist_instance_id=alpha.instance_id)
    assert not status["has_worker_memory"] and status["has_worker_tools"]
    assert status["configuration_source"] == "project_instance"


@pytest.mark.parametrize("invalid", ["other_project", "other_worker", "missing_instance"])
def test_invalid_binding_fails_closed(workspaces, invalid):
    _, alpha, beta = workspaces
    args = dict(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id, worker_id=239)
    if invalid == "other_project":
        args["project_path"] = beta.project_path
    elif invalid == "other_worker":
        args["worker_id"] = 240
    else:
        args["specialist_instance_id"] = "spi_" + "0" * 16
    with pytest.raises(ValueError):
        load_instance_prompt_context(**args)


def test_invalid_status_does_not_mask_loop_failure_or_read_library(workspaces):
    _, alpha, beta = workspaces
    status = sessions.agent_session_context_status(239, project_path=beta.project_path,
        mode="project-execution", specialist_instance_id=alpha.instance_id)
    assert status["configuration_source"] == "project_instance"
    assert status["configuration_error"] and not status["has_worker_memory"]


def test_linked_context_file_rejected_and_reads_are_bounded(workspaces):
    library, alpha, _ = workspaces
    memory = Path(alpha.workspace_path) / "MEMORY.md"
    memory.write_text("a" * (FILE_CHAR_LIMIT + 10000))
    snapshot = load_instance_prompt_context(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id)
    assert len(snapshot["files"]["MEMORY.md"]) < FILE_CHAR_LIMIT + 100
    assert "truncated" in snapshot["files"]["MEMORY.md"]
    memory.unlink()
    memory.symlink_to(library / "MEMORY.md")
    with pytest.raises(ValueError, match="inside their workspace"):
        load_instance_prompt_context(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id)


def test_long_tools_are_kept_in_chat_and_task_without_expanding_other_files(workspaces, monkeypatch):
    _, alpha, _ = workspaces
    root = Path(alpha.workspace_path)
    for name in CONTEXT_FILES:
        (root / name).write_text('x' * (FILE_CHAR_LIMIT + 400), encoding='utf-8')
    notes = '- Python: /usr/local/bin/python3\n' + ('environment notes\n' * 410) + '- pandas: 2.2.2'
    assert FILE_CHAR_LIMIT < len(notes) < TOOLS_CHAR_LIMIT
    (root / 'TOOLS.md').write_text(notes, encoding='utf-8')
    snapshot = load_instance_prompt_context(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id)
    assert snapshot['files']['TOOLS.md'] == notes
    assert len(snapshot['files']['MEMORY.md']) <= FILE_CHAR_LIMIT
    for prompt in (chat_prompt(alpha, monkeypatch), task_prompt(alpha)):
        assert notes in prompt
        assert prompt.count(notes) == 1


def test_oversized_tools_stay_bounded_and_point_to_full_file(workspaces):
    _, alpha, _ = workspaces
    (Path(alpha.workspace_path) / 'TOOLS.md').write_text('x' * (TOOLS_CHAR_LIMIT + 10000))
    snapshot = load_instance_prompt_context(project_path=alpha.project_path, specialist_instance_id=alpha.instance_id)
    notes = snapshot['files']['TOOLS.md']
    assert len(notes) <= TOOLS_CHAR_LIMIT
    assert notes.endswith('[truncated; read /workspace/TOOLS.md for more]')
    text = render_context_blocks(snapshot['files'], extra_blocks=['extra' * 10000])
    assert notes in text and len(text) <= CONTEXT_CHAR_BUDGET
    assert text.count('[truncated; read /workspace/TOOLS.md for more]') == 1


def test_short_tools_do_not_expand_unrelated_context_budget():
    text = render_context_blocks({'TOOLS.md': 'Python environment'}, extra_blocks=['x' * 20000])
    assert len(text) <= len('[Worker TOOLS.md]\nPython environment\n\n') + OTHER_CONTEXT_CHAR_BUDGET
    assert len(render_context_blocks({'TOOLS.md': 'x' * 9000}, max_chars=1000)) <= 1000


def test_manage_tools_uses_same_larger_limit(workspaces):
    library, _, _ = workspaces
    notes = 'x' * 7000 + '\npandas: 2.2.2'
    (library / 'TOOLS.md').write_text(notes, encoding='utf-8')
    prompt = sessions.build_agent_session_system_prompt(None, worker_id=239, mode='package-manager',
        skill_playbook_override='')
    assert notes in prompt


def test_legacy_chat_tools_uses_same_larger_limit(monkeypatch):
    from backend.routes import worker_routes
    notes = 'x' * 7000 + '\npandas: 2.2.2'
    monkeypatch.setattr(worker_routes, 'read_tool_notes', lambda **kw: notes)
    assert notes in worker_routes._build_worker_tool_notes_block(239)


def test_provider_fallback_keeps_initial_task_snapshot(workspaces, monkeypatch):
    _, alpha, _ = workspaces
    from backend.services.biolab import project_task_context_service
    monkeypatch.setattr(project_task_context_service, "render_project_task_context", lambda *a, **kw: "")
    seen = []
    def complete(messages, *, use_tools):
        seen.append(messages[0]["content"])
        if use_tools:
            (Path(alpha.workspace_path) / "MEMORY.md").write_text("EDIT WHILE RUNNING")
            # Use an explicit provider tool-capability rejection, not a generic
            # transport failure (which correctly must not trigger fallback).
            raise RuntimeError("tools are not supported by this model")
        return '{"final":"Done"}', None
    reply, trace, stopped, transport = loop._run_loop(
        completer=complete, transport="native", worker_id=239, worker=None, user_message="Check approved plan",
        roster_entry_id="mapcore--test", mode="project-execution", project_path=alpha.project_path,
        ctx=SimpleNamespace(specialist_instance_id=alpha.instance_id), max_steps=2,
        on_progress=lambda _: None, on_tool_event=lambda *a: pytest.fail("No tool expected"), should_stop=lambda: False,
        skill_playbook_override="INSTANCE SKILL INVENTORY",
    )
    assert reply == "Done" and transport == "json" and not stopped and trace == []
    assert len(seen) == 2
    assert all("ALPHA MEMORY.md" in p and "EDIT WHILE RUNNING" not in p for p in seen)
    assert "EDIT WHILE RUNNING" in task_prompt(alpha)


def test_manage_public_turn_clears_stale_instance_for_container_and_skills(workspaces, monkeypatch):
    from test_worker_agent_loop_service import _mock_public_turn
    from backend.services.specialist import skill_catalog_service
    _, alpha, _ = workspaces
    _mock_public_turn(monkeypatch, lambda *a, **kw: ('{"final":"done"}', None))
    container_args, catalog_args = [], []
    monkeypatch.setattr(loop.WorkerRuntime, "start_container", lambda *a, **kw: container_args.append(kw) or object())
    monkeypatch.setattr(skill_catalog_service, "load_skill_catalog", lambda **kw: catalog_args.append(kw) or [])
    result = loop.run_worker_agent_turn(worker_id=239, worker=None, user_message="hi", mode="package-manager",
        specialist_instance_id=alpha.instance_id, project_path=alpha.project_path)
    assert result["success"] and result["specialist_instance_id"] is None
    assert container_args[0]["specialist_instance_id"] == catalog_args[0]["specialist_instance_id"] == ""
