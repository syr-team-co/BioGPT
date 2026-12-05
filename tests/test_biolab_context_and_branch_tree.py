from __future__ import annotations

from types import SimpleNamespace

from backend.services.biolab.bioflow.bioflow_file_runtime_service import (
    create_run_from_payload,
    get_latest_run_by_project,
)
from backend.services.shared.context_budget_service import (
    enforce_final_context_budget,
    estimate_message_tokens,
)
from backend.services.biolab.biomanager.biomanager_context_compaction_service import (
    summarize_for_compaction,
)
from backend.services.biolab.workspace import workflow_branch_tree_service as branch_tree
from backend.services.biolab.workspace import workflow_run_bundle_service as run_bundle


class _FakeCompletions:
    def create(self, *args, **kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="compact summary"))])


class _FakeClient:
    chat = SimpleNamespace(completions=_FakeCompletions())


def test_summarize_for_compaction_accepts_input_budget():
    summary = summarize_for_compaction(
        client=_FakeClient(),
        model="fake-model",
        previous_summary="",
        older_messages=[{"id": "m1", "role": "boss", "content": "hello"}],
        max_input_tokens=1000,
    )

    assert summary == "compact summary"


def test_final_context_budget_trims_combined_prompt():
    messages = [
        {"role": "system", "content": "s" * 20000},
        {"role": "user", "content": "old" * 3000},
        {"role": "user", "content": "latest question"},
    ]

    trimmed = enforce_final_context_budget(messages, 1200)

    assert estimate_message_tokens(trimmed) <= 1300
    assert trimmed[-1]["content"] == "latest question"
    assert "truncated by final context budget" in trimmed[0]["content"]


def test_workflow_run_branch_tree_tracks_parent_lineage(tmp_path, monkeypatch):
    registry_root = tmp_path / "registry-root"
    project_path = tmp_path / "project-a"
    project_path.mkdir(parents=True)
    monkeypatch.setattr(run_bundle, "PROJECT_ROOT", str(registry_root))

    plan = {
        "plan_name": "demo",
        "team_roster": [],
        "nodes": [{"id": "n1", "label": "Step 1", "worker_type": "Python", "dependencies": []}],
    }

    first = create_run_from_payload(None, {"project_path": str(project_path), "plan": plan, "branch_name": "main"})
    assert first.ok
    first_id = int(first.data["run_id"])

    second = create_run_from_payload(None, {"project_path": str(project_path), "plan": plan, "branch_name": "main"})
    assert second.ok
    second_id = int(second.data["run_id"])
    assert second.data["parent_run_id"] == first_id

    created_branch = branch_tree.create_branch(
        str(project_path),
        branch_name="experiment/qc-v2",
        from_run_id=first_id,
        from_branch="main",
    )
    assert created_branch["latest_run_id"] == first_id

    branched = create_run_from_payload(
        None,
        {"project_path": str(project_path), "plan": plan, "branch_name": "experiment/qc-v2"},
    )
    assert branched.ok
    branched_id = int(branched.data["run_id"])
    assert branched.data["parent_run_id"] == first_id

    latest_main = get_latest_run_by_project(None, str(project_path), branch_name="main")
    latest_exp = get_latest_run_by_project(None, str(project_path), branch_name="experiment/qc-v2")
    assert latest_main.data["run_id"] == second_id
    assert latest_exp.data["run_id"] == branched_id

    tree = branch_tree.list_branch_tree(str(project_path))
    branch_names = {item["name"] for item in tree["branches"]}
    assert {"main", "experiment/qc-v2"}.issubset(branch_names)
    parent_by_run = {int(item["run_id"]): item.get("parent_run_id") for item in tree["runs"]}
    assert parent_by_run[second_id] == first_id
    assert parent_by_run[branched_id] == first_id
