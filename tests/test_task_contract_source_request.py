"""Feature tests: verbatim source_request pass-through from chat to execution."""

from __future__ import annotations

import types

import pytest

pytest.importorskip("flask_sqlalchemy")

from backend.routes import worker_routes
from backend.services.biolab.worker import worker_execution_service as service
from backend.services.biolab.worker import worker_execution_session_service as sessions

ORIGINAL_REQUEST_MARKER = (
    "=== ORIGINAL REQUEST (verbatim; authoritative for constraints, "
    "answer options, and output format) ==="
)


def _tool_plan(title: str = "Count cells") -> dict:
    return {
        "title": title,
        "instruction": f"Run {title}.",
        "specialist_plan": [f"Plan {title}."],
        "code_provenance": {"mode": "self_written", "references": []},
        "inputs": [],
        "expected_outputs": ["tables/result.csv"],
        "completion_criteria": ["Result exists."],
        "risk_level": "standard",
    }


def test_propose_execution_action_stores_truncated_source_request(tmp_path):
    proposed = sessions.propose_execution_action(
        str(tmp_path),
        worker_id=42,
        worker_type="Python",
        specialist_instance_id="spi_source",
        action={**_tool_plan(), "execution_mode": "tool_loop", "source_request": "Q" * 9_000},
    )

    action = proposed["current_action"]
    assert len(action["source_request"]) == 8_000
    assert action["source_request"] == "Q" * 8_000


def test_propose_execution_action_without_source_request_stays_compatible(tmp_path):
    proposed = sessions.propose_execution_action(
        str(tmp_path),
        worker_id=42,
        worker_type="Python",
        specialist_instance_id="spi_source",
        action={**_tool_plan("Legacy task"), "execution_mode": "tool_loop"},
    )

    assert proposed["current_action"]["source_request"] is None


def test_submit_worker_plan_stores_source_request_on_saved_action(tmp_path):
    result = worker_routes._submit_worker_plan(
        arguments={"plan": _tool_plan("Inspect inputs")},
        folder=str(tmp_path),
        worker_id=239,
        worker_type="test",
        worker_name="Test",
        roster_entry_id="rw_test",
        specialist_instance_id="spi_test",
        gateway_context={
            "binding_decision": {
                "specialist_instance_id": "spi_test",
                "worker_id": 239,
                "session_id": "gws_test",
                "specialist_profile_id": "sp_test",
            },
            "message_id": "msg_test",
        },
        chat_run_id="run_test",
        source_request="Pick one of: A) 100 B) 200 " + "x" * 9_000,
    )

    assert result["ok"], result
    stored = sessions.list_execution_sessions(str(tmp_path))
    actions = [action for session in stored for action in session.get("actions") or []]
    assert len(actions) == 1
    assert actions[0]["source_request"].startswith("Pick one of: A) 100 B) 200")
    assert len(actions[0]["source_request"]) == 8_000


def test_confirmed_tool_loop_message_includes_source_request_block():
    action = {
        "title": "Count cells",
        "task_no": "T001",
        "instruction": "Count the cells.",
        "specialist_plan": ["Count."],
        "inputs": [],
        "expected_outputs": [],
        "completion_criteria": [],
        "code_provenance": {"mode": "self_written", "references": []},
        "output_dir": "outputs/act_1",
        "source_request": "The answer must be one of: A) 100 B) 200",
    }

    message = worker_routes._confirmed_tool_loop_message(action, "act_1")

    assert ORIGINAL_REQUEST_MARKER in message
    assert "The answer must be one of: A) 100 B) 200" in message
    assert "=== END ORIGINAL REQUEST ===" in message

    without = worker_routes._confirmed_tool_loop_message(
        {**action, "source_request": ""}, "act_1"
    )
    assert ORIGINAL_REQUEST_MARKER not in without


@pytest.fixture
def prepared_context_env(monkeypatch, tmp_path):
    worker = types.SimpleNamespace(
        id=7,
        worker_name="Robin",
        worker_type="python_biolab_base",
        docker_image_id="",
    )
    container = types.SimpleNamespace(id="container", status="running")

    class FakeContainerManager:
        @staticmethod
        def start_worker_container(**_kwargs):
            return container

        @staticmethod
        def read_worker_memory_bundle(_container):
            return None

    monkeypatch.setattr(
        service,
        "resolve_openai_route",
        lambda *_args, **_kwargs: {"has_api_key": True, "client": object(), "model": "test",
                                   "provider_type": "", "base_url": ""},
    )
    monkeypatch.setattr(service, "build_package_context_blocks", lambda **_kwargs: ("", ""))
    monkeypatch.setattr(service, "count_worker_local_skills", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(
        service,
        "get_worker_execution_session_settings",
        lambda: {"enabled": False, "default_mode": "classic"},
    )
    monkeypatch.setattr(
        service,
        "get_biolab_memory_settings",
        lambda: {"global_policy": {"enable_memory_system": False}},
    )
    monkeypatch.setattr(
        service,
        "get_worker_repo_skill_defaults_settings",
        lambda: {"include_local_skills_in_execution": False},
    )
    monkeypatch.setattr(service, "read_tool_notes", lambda **_kwargs: "")
    monkeypatch.setattr(
        service,
        "ensure_legacy_worker_project_instance",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("no registry in tests")),
    )
    monkeypatch.setattr(service, "ensure_plan_worker_binding", lambda **_kwargs: None)
    monkeypatch.setattr(service, "_publish_plan_status", lambda **_kwargs: None)
    monkeypatch.setattr(service, "_sync_container_base_packages", lambda **_kwargs: None)

    def prepare(data):
        return service.prepare_worker_context(
            data,
            get_or_create_worker_record=lambda *_args, **_kwargs: (worker, None, "test"),
            fetch_metatext_context=lambda *_args, **_kwargs: "",
            container_manager=FakeContainerManager,
            worker_memory=types.SimpleNamespace(recall=lambda *_args, **_kwargs: ""),
        )

    return prepare, tmp_path


def test_prepare_worker_context_appends_original_request_block(prepared_context_env):
    prepare, tmp_path = prepared_context_env
    source_request = "Select the option closest to the count: A) 100 B) 200"

    ctx, err = prepare(
        {
            "task_id": "act_source",
            "instruction": "Count the cells and report.",
            "worker_type": "python_biolab_base",
            "worker_id": 7,
            "current_folder": str(tmp_path),
            "source_request": source_request,
        }
    )

    assert err is None, err
    assert ctx["source_request"] == source_request
    for prompt in (ctx["base_prompt"], ctx["incremental_base_prompt"]):
        assert ORIGINAL_REQUEST_MARKER in prompt
        assert source_request in prompt
        assert "=== END ORIGINAL REQUEST ===" in prompt


def test_prepare_worker_context_without_source_request_has_no_block(prepared_context_env):
    prepare, tmp_path = prepared_context_env

    ctx, err = prepare(
        {
            "task_id": "act_legacy",
            "instruction": "Count the cells and report.",
            "worker_type": "python_biolab_base",
            "worker_id": 7,
            "current_folder": str(tmp_path),
        }
    )

    assert err is None, err
    assert ctx["source_request"] == ""
    assert ORIGINAL_REQUEST_MARKER not in ctx["base_prompt"]
    assert ORIGINAL_REQUEST_MARKER not in ctx["incremental_base_prompt"]


def test_replay_context_carries_source_request():
    out = service._build_execution_session_replay_context(
        {
            "task_id": "act_replay",
            "instruction": "Do the thing.",
            "source_request": "Original wording.",
            "worker_type": "python",
            "current_folder": "/tmp/project",
        }
    )

    assert out["source_request"] == "Original wording."
