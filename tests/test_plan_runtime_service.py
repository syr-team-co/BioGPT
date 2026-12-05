from __future__ import annotations

from backend.services.shared.plan_normalization_service import assign_node_to_worker
from backend.services.shared.plan_runtime_service import _compute_plan_status, apply_node_runtime_update


def test_compute_plan_status_preserves_worker_centered_planning_states():
    assert _compute_plan_status([{"status": "proposed"}, {"status": "proposed"}]) == "proposed"
    assert _compute_plan_status([{"status": "accepted"}, {"status": "proposed"}]) == "accepted"
    assert _compute_plan_status([{"status": "done"}, {"status": "success"}]) == "success"
    assert _compute_plan_status([{"status": "blocked"}, {"status": "proposed"}]) == "error"


def test_apply_node_runtime_update_appends_outputs_and_propagates():
    plan_data = {
        "nodes": [
            {
                "id": "node_a",
                "status": "running",
                "outputs": ["a.csv"],
            },
            {
                "id": "node_b",
                "status": "idle",
                "dependencies": ["node_a"],
                "inputs": ["Pending from node_a"],
            },
        ]
    }

    updated, added_outputs = apply_node_runtime_update(
        plan_data,
        "node_a",
        status="success",
        output_files=["a.csv", "b.csv"],
        append_outputs=True,
        propagate_outputs=True,
    )

    assert updated is True
    assert added_outputs == ["b.csv"]
    assert plan_data["nodes"][0]["status"] == "success"
    assert plan_data["nodes"][0]["outputs"] == ["a.csv", "b.csv"]
    assert plan_data["nodes"][1]["inputs"] == ["a.csv", "b.csv"]


def test_apply_node_runtime_update_sets_error_log():
    plan_data = {"nodes": [{"id": "node_x", "status": "running", "error_log": ""}]}

    updated, _ = apply_node_runtime_update(
        plan_data,
        "node_x",
        status="error",
        error_log="something went wrong",
    )

    assert updated is True
    assert plan_data["nodes"][0]["status"] == "error"
    assert "wrong" in plan_data["nodes"][0]["error_log"]


def test_apply_node_runtime_update_node_missing():
    plan_data = {"nodes": [{"id": "node_only"}]}
    updated, added = apply_node_runtime_update(plan_data, "missing_node", status="running")

    assert updated is False
    assert added == []


def test_assign_node_to_explicit_cross_type_worker_id():
    plan_data = {
        "team_roster": [
            {
                "roster_entry_id": "rw_python_placeholder",
                "worker_type": "python_biolab_base",
                "worker_name": "Python Base",
            },
            {
                "roster_entry_id": "rw_r_worker",
                "worker_type": "r_analysis_worker",
                "worker_name": "Jimmy",
                "worker_id": 222,
            },
        ],
        "nodes": [
            {
                "id": "advanced_eda",
                "worker_type": "python_biolab_base",
                "selected_roster_entry_id": "rw_python_placeholder",
                "selected_worker_name": "Python Base",
            }
        ],
    }

    updated = assign_node_to_worker(
        plan_data,
        node_id="advanced_eda",
        worker_id=222,
        lock_binding=True,
    )

    assert updated is True
    node = plan_data["nodes"][0]
    assert node["selected_roster_entry_id"] == "rw_r_worker"
    assert node["selected_worker_id"] == 222
    assert node["selected_worker_name"] == "Jimmy"
    assert node["worker_type"] == "r_analysis_worker"
    assert node["binding_locked"] is True
