from __future__ import annotations

import importlib

user_repo_module = importlib.import_module("backend.repositories.user_path_repository")


def test_get_default_file_path(monkeypatch, tmp_path):
    monkeypatch.setattr(user_repo_module, "PROJECT_ROOT", str(tmp_path))
    user_repo_module.user_path_repository.update_default_file_path("user1", "./files/demo")

    value = user_repo_module.user_path_repository.get_default_file_path("user1")

    assert value == "./files/demo"


def test_update_default_file_path_persists_json(monkeypatch, tmp_path):
    monkeypatch.setattr(user_repo_module, "PROJECT_ROOT", str(tmp_path))

    affected = user_repo_module.user_path_repository.update_default_file_path("user1", "./files/new")

    assert affected == 1
    assert user_repo_module.user_path_repository.get_default_file_path("user1") == "./files/new"


def test_empty_username_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setattr(user_repo_module, "PROJECT_ROOT", str(tmp_path))

    assert user_repo_module.user_path_repository.update_default_file_path("", "./files/new") == 0
    assert user_repo_module.user_path_repository.get_default_file_path("") is None
