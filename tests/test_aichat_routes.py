from __future__ import annotations

import json
from types import SimpleNamespace

from flask import Flask

from backend.routes import aichat_routes
from backend.routes.aichat_routes import aichat_bp


class _FakeChatRepository:
    def __init__(self):
        self.working_dirs: dict[int, str] = {}
        self.messages: list[dict] = []
        self.deleted: set[int] = set()
        self.hidden: set[int] = set()

    def update_conversation_working_dir(self, chat_id, working_dir):
        self.working_dirs[int(chat_id)] = str(working_dir)
        return 1

    def get_conversation_working_dir(self, chat_id):
        return self.working_dirs.get(int(chat_id), "")

    def store_message(self, **kwargs):
        self.messages.append(kwargs)
        return len(self.messages)

    def get_recent_messages(self, *args, **kwargs):
        return {"messages": []}

    def delete_conversation(self, chat_id):
        self.deleted.add(int(chat_id))
        return 1

    def hide_messages_by_chat_id(self, chat_id):
        self.hidden.add(int(chat_id))
        return 1


class _FakeUserPathRepository:
    def get_default_file_path(self, _username):
        return "/tmp/default-workspace"


def _create_app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(aichat_bp)
    return app


def _patch_aichat_gateway(monkeypatch):
    calls = []

    def prepare(payload, *, action, actor_id):
        calls.append({"payload": dict(payload), "action": action, "actor_id": actor_id})
        return SimpleNamespace(
            envelope=SimpleNamespace(
                project_id="prj_test",
                message_id=f"msg_{action}",
            ),
            binding=SimpleNamespace(
                session_id="gws_aichat_7",
                decision_id=f"bd_{action}",
                binding_source="persisted_conversation",
                specialist_profile_id="sp_aichat",
                specialist_instance_id="spi_7777777777777777",
                worker_id=int(payload.get("worker_id") or 0),
                worker_name=str(payload.get("worker_name") or ""),
                worker_type=str(payload.get("worker_type") or ""),
            ),
        )

    monkeypatch.setattr(aichat_routes.worker_gateway, "prepare_aichat_command", prepare)
    return calls


def test_aichat_model_binds_default_worker_through_gateway(monkeypatch, tmp_path):
    fake_chat_repo = _FakeChatRepository()
    captured: dict = {}
    gateway_calls = _patch_aichat_gateway(monkeypatch)
    project = tmp_path / "project"
    project.mkdir()

    def fake_process_request_generator(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        yield json.dumps({"type": "result", "data": {"text": "ok"}}) + "\n"

    monkeypatch.setattr(aichat_routes, "_get_chat_repository", lambda: fake_chat_repo)
    monkeypatch.setattr(aichat_routes, "_get_user_path_repository", lambda: _FakeUserPathRepository())
    monkeypatch.setattr(
        aichat_routes,
        "ensure_default_ai_chat_worker",
        lambda: {"worker_id": 42, "worker_name": "AI Chat Assistant", "worker_type": "ai_chat_assistant"},
    )
    monkeypatch.setattr(aichat_routes, "process_request_generator", fake_process_request_generator)

    client = _create_app().test_client()
    resp = client.post(
        "/api/chat/model",
        json={"chatId": 7, "userInput": "hello", "workingDir": str(project)},
    )

    assert resp.status_code == 200
    assert captured["kwargs"]["worker_context"]["worker_name"] == "AI Chat Assistant"
    assert captured["kwargs"]["worker_context"]["worker_id"] == 42
    assert captured["kwargs"]["worker_context"]["specialist_instance_id"] == "spi_7777777777777777"
    assert captured["kwargs"]["worker_context"]["gateway_session_id"] == "gws_aichat_7"
    assert captured["kwargs"]["get_default_file_path_fn"]("user1") == str(project)
    assert fake_chat_repo.working_dirs[7] == str(project)
    assert gateway_calls[0]["action"] == "send"
    assert gateway_calls[0]["payload"]["chat_id"] == 7
    assert gateway_calls[0]["payload"]["current_folder"] == str(project)
    assert resp.headers["X-Gateway-Message-Id"] == "msg_send"
    assert resp.headers["X-Specialist-Instance-Id"] == "spi_7777777777777777"


def test_bound_aichat_context_uses_specialist_environment_version(monkeypatch, tmp_path):
    gateway_calls = _patch_aichat_gateway(monkeypatch)
    prepared = aichat_routes.worker_gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(tmp_path),
            "worker_id": 42,
            "worker_name": "AI Chat Assistant",
            "worker_type": "ai_chat_assistant",
        },
        action="send",
        actor_id="user",
    )
    monkeypatch.setattr(
        aichat_routes.specialist_system,
        "get_instance",
        lambda **_kwargs: SimpleNamespace(
            environment_version_id="biolab_specialist_spi_7777777777777777:v3"
        ),
    )

    context = aichat_routes._bound_aichat_worker_context(
        {"worker_id": 42, "docker_image_id": "legacy-worker:v1"},
        project_path=str(tmp_path),
        prepared=prepared,
    )

    assert gateway_calls[0]["action"] == "send"
    assert context["docker_image_id"] == "biolab_specialist_spi_7777777777777777:v3"
    assert context["environment_version_id"] == "biolab_specialist_spi_7777777777777777:v3"


def test_list_chat_image_artifacts_returns_picture_list(monkeypatch):
    monkeypatch.setattr(
        aichat_routes,
        "list_artifacts_for_chat",
        lambda chat_id: [
            {
                "image_id": "img-1",
                "chat_id": int(chat_id),
                "file_path": "/tmp/project/plot.png",
                "public_url": "http://localhost/file/files/project/plot.png",
                "updated_at": "2026-06-29T00:00:00",
            }
        ],
    )

    client = _create_app().test_client()
    resp = client.get("/api/chat/7/image-artifacts")

    assert resp.status_code == 200
    payload = resp.get_json()["data"]
    assert payload["pictureList"][0]["path"] == "http://localhost/file/files/project/plot.png"
    assert payload["pictureList"][0]["imageId"] == "img-1"
    assert payload["pictureList"][0]["artifact"]["chatId"] == 7


def test_delete_conversation_stops_chat_runtime(monkeypatch):
    fake_chat_repo = _FakeChatRepository()
    stopped: list[tuple[str, dict]] = []
    worker_context = {"worker_id": 42, "worker_name": "AI Chat Assistant", "worker_type": "ai_chat_assistant"}
    gateway_calls = _patch_aichat_gateway(monkeypatch)

    monkeypatch.setattr(aichat_routes, "_get_chat_repository", lambda: fake_chat_repo)
    monkeypatch.setattr(aichat_routes, "ensure_default_ai_chat_worker", lambda: worker_context)
    monkeypatch.setattr(
        aichat_routes,
        "stop_session_runtime",
        lambda chat_id, worker_context=None: stopped.append((str(chat_id), dict(worker_context or {}))) or True,
    )

    client = _create_app().test_client()
    resp = client.delete("/api/chat?chatId=7")

    assert resp.status_code == 200
    assert fake_chat_repo.deleted == {7}
    assert stopped[0][0] == "7"
    assert stopped[0][1]["specialist_instance_id"] == "spi_7777777777777777"
    assert gateway_calls[0]["action"] == "delete"
    assert resp.get_json()["data"]["gateway"]["session_id"] == "gws_aichat_7"


def test_hide_messages_stops_chat_runtime(monkeypatch):
    fake_chat_repo = _FakeChatRepository()
    stopped: list[tuple[str, dict]] = []
    worker_context = {"worker_id": 42, "worker_name": "AI Chat Assistant", "worker_type": "ai_chat_assistant"}
    gateway_calls = _patch_aichat_gateway(monkeypatch)

    monkeypatch.setattr(aichat_routes, "_get_chat_repository", lambda: fake_chat_repo)
    monkeypatch.setattr(aichat_routes, "ensure_default_ai_chat_worker", lambda: worker_context)
    monkeypatch.setattr(
        aichat_routes,
        "stop_session_runtime",
        lambda chat_id, worker_context=None: stopped.append((str(chat_id), dict(worker_context or {}))) or True,
    )

    client = _create_app().test_client()
    resp = client.put("/api/chat?chatId=7")

    assert resp.status_code == 200
    assert fake_chat_repo.hidden == {7}
    assert fake_chat_repo.messages[-1]["sender_type"] == "model"
    assert stopped[0][0] == "7"
    assert stopped[0][1]["specialist_instance_id"] == "spi_7777777777777777"
    assert gateway_calls[0]["action"] == "clear"
