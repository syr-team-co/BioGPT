"""One Run's model selection survives settings changes without storing keys."""
from copy import deepcopy

import pytest
from test_mapcore_planning_adapters import live, store
from test_mapcore_live_adapters import start

from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime import mapcore_runner as runner
from backend.services.shared import openai_client_service as clients
from backend.services.session.mapcore_session_store import SessionStore


BINDING = {"binding_version": 1, "role_id": "worker", "provider_id": "fixture-provider",
           "model": "fixture-model", "provider": {"provider_type": "anthropic", "api_key_source": "secret"}}


def test_model_binding_is_immutable_and_excludes_credentials(live):
    bound, aid, rid = start(live)
    executions = bound.executions()
    executions.claim(aid, rid, owner="runner", token="x" * 32, capacity=1, request_id="claim")
    executions.bind_model(aid, rid, owner="runner", token="x" * 32, binding=BINDING, request_id="binding")
    record = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert record["model_binding"] == BINDING
    assert bound.tasks().current(aid)[1]["version"] == 1
    changed = {**BINDING, "model": "other-model"}
    with pytest.raises(MapCoreConflict, match="cannot change"):
        executions.bind_model(aid, rid, owner="runner", token="x" * 32, binding=changed, request_id="changed")
    with pytest.raises(ValueError, match="non-secret"):
        executions.bind_model(aid, rid, owner="runner", token="x" * 32,
            binding={**BINDING, "provider": {**BINDING["provider"], "api_key": "fixture-secret"}}, request_id="secret")


def test_launch_and_recovery_keep_original_model(live, monkeypatch):
    bound, aid, rid = start(live)
    monkeypatch.setattr(clients, "snapshot_model_route", lambda role: deepcopy(BINDING))
    def loop(**kwargs):
        assert kwargs["gateway_context"]["_model_binding"] == BINDING
        assert SessionStore(bound).read("runtime:" + rid, "transport")["model_binding"] == BINDING
        return {"success": False, "reply": "Interrupted fixture"}
    runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True)
    record = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert record["model_binding"] == BINDING and not record["runtime_active"]


def test_disabled_route_does_not_leave_a_run_stuck(live, monkeypatch):
    bound, aid, rid = start(live)
    def disabled(*args):
        raise ValueError("Model route disabled: worker")
    monkeypatch.setattr(clients, "snapshot_model_route", disabled)
    runner.run_one(bound.project_path, aid, rid, stop_process=lambda *a: True,
                   loop=lambda **kw: pytest.fail("Task Agent must not start"))
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "failed" and not action["runtime_active"]
    assert "Model selection stopped execution" in action["summary"]
