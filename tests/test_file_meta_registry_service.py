from __future__ import annotations

from pathlib import Path

from backend.services.biolab.workspace import workspace_paths
from backend.services.files import file_meta_registry_service as registry


def test_save_project_file_index_handles_files_root_without_tmp_rename_error(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(registry, "FILES_DIR", str(tmp_path / "files"))
    monkeypatch.setattr(workspace_paths, "PROJECT_ROOT", str(tmp_path))
    Path(registry.FILES_DIR).mkdir(parents=True, exist_ok=True)

    saved_path = registry.save_project_file_index("/app/files", {"files": []})

    assert saved_path.endswith("root_file_index.json")
    assert Path(saved_path).exists()


def test_upsert_file_record_supports_upload_to_files_root(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(registry, "FILES_DIR", str(tmp_path / "files"))
    monkeypatch.setattr(workspace_paths, "PROJECT_ROOT", str(tmp_path))
    files_root = Path(registry.FILES_DIR)
    files_root.mkdir(parents=True, exist_ok=True)
    uploaded = files_root / "uploaded.csv"
    uploaded.write_text("a,b\n1,2\n", encoding="utf-8")

    record = registry.upsert_file_record(str(uploaded), sha256="hash")

    assert record is not None
    assert record["file_name"] == "uploaded.csv"
    assert Path(tmp_path / "instance" / "biolab_registry" / "root_file_index.json").exists()
