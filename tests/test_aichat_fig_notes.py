from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from backend.services.aichat import aichat_worker_service, image_artifact_service


def test_register_image_artifacts_records_fig_notes(tmp_path, monkeypatch):
    store_path = tmp_path / "aichat_image_artifacts.json"
    files_root = tmp_path / "files"
    image_path = files_root / "project" / "plot.png"
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(b"png")

    monkeypatch.setattr(image_artifact_service, "_STORE_PATH", store_path)
    monkeypatch.setattr(image_artifact_service, "_FILES_ROOT", files_root)
    monkeypatch.setattr(image_artifact_service, "_PROJECT_ROOT", tmp_path)

    rows = image_artifact_service.register_image_artifacts(
        chat_id=3,
        image_paths=[str(image_path)],
        prompt="draw a UMAP",
        generated_code="DimPlot(obj)",
        figure_summary="UMAP colored by cluster.",
        expression="Cluster separation is visible.",
    )

    assert len(rows) == 1
    artifact = image_artifact_service.public_artifact_payload(rows[0])
    assert artifact
    assert artifact["figNotes"]["input"] == "draw a UMAP"
    assert artifact["figNotes"]["code"] == "DimPlot(obj)"
    assert "UMAP colored by cluster" in artifact["figNotesMarkdown"]
    assert "Cluster separation" in artifact["figNotesMarkdown"]


def test_list_artifacts_for_chat_keeps_chat_results_separate(tmp_path, monkeypatch):
    store_path = tmp_path / "aichat_image_artifacts.json"
    files_root = tmp_path / "files"
    first_image = files_root / "project" / "first.png"
    second_image = files_root / "other" / "second.png"
    first_image.parent.mkdir(parents=True)
    second_image.parent.mkdir(parents=True)
    first_image.write_bytes(b"png")
    second_image.write_bytes(b"png")

    monkeypatch.setattr(image_artifact_service, "_STORE_PATH", store_path)
    monkeypatch.setattr(image_artifact_service, "_FILES_ROOT", files_root)
    monkeypatch.setattr(image_artifact_service, "_PROJECT_ROOT", tmp_path)

    image_artifact_service.register_image_artifacts(chat_id=3, image_paths=[str(first_image)])
    image_artifact_service.register_image_artifacts(chat_id=4, image_paths=[str(second_image)])

    rows = image_artifact_service.list_artifacts_for_chat(3)

    assert len(rows) == 1
    assert rows[0]["chat_id"] == 3
    assert rows[0]["file_path"].endswith("first.png")


def test_file_manager_can_update_fig_notes_for_image(tmp_path, monkeypatch):
    store_path = tmp_path / "aichat_image_artifacts.json"
    files_root = tmp_path / "files"
    image_path = files_root / "project" / "plot.png"
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(b"png")

    monkeypatch.setattr(image_artifact_service, "_STORE_PATH", store_path)
    monkeypatch.setattr(image_artifact_service, "_FILES_ROOT", files_root)
    monkeypatch.setattr(image_artifact_service, "_PROJECT_ROOT", tmp_path)

    row = image_artifact_service.save_fig_notes_for_path(
        str(image_path),
        fig_notes_markdown="# Fig Notes\n\nManual file-manager note.",
        working_dir=str(image_path.parent),
    )

    artifact = image_artifact_service.public_artifact_payload(row)
    assert artifact
    assert artifact["figNotesMarkdown"].endswith("Manual file-manager note.")
    assert artifact["figNotes"]["updated_from"] == "file_manager"


def test_infer_fig_notes_falls_back_to_path_when_vlm_unavailable(tmp_path, monkeypatch):
    store_path = tmp_path / "aichat_image_artifacts.json"
    files_root = tmp_path / "files"
    image_path = files_root / "project" / "plot.png"
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(b"png")

    monkeypatch.setattr(image_artifact_service, "_STORE_PATH", store_path)
    monkeypatch.setattr(image_artifact_service, "_FILES_ROOT", files_root)
    monkeypatch.setattr(image_artifact_service, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(image_artifact_service, "_image_data_url_for_vlm", lambda path: "")

    row = image_artifact_service.register_image_artifacts(
        chat_id=3,
        image_paths=[str(image_path)],
        prompt="",
        generated_code="",
        working_dir=str(image_path.parent),
    )[0]

    inferred = image_artifact_service.infer_fig_notes_for_artifact(str(row["image_id"]), user_hint="unknown heatmap")
    artifact = image_artifact_service.public_artifact_payload(inferred)

    assert artifact
    assert "image vision was unavailable" in artifact["figNotesMarkdown"]
    assert artifact["figNotes"]["updated_from"] == "vlm_path_inference"


def test_default_ai_chat_worker_installs_figure_skills(monkeypatch):
    saved: list[dict] = []

    monkeypatch.setattr(
        aichat_worker_service.worker_registry_service,
        "find_worker_by_name",
        lambda *args, **kwargs: SimpleNamespace(
            id=42,
            worker_name=aichat_worker_service.AI_CHAT_DEFAULT_WORKER_NAME,
            worker_type=aichat_worker_service.AI_CHAT_DEFAULT_WORKER_TYPE,
            persona_prompt=aichat_worker_service.AI_CHAT_DEFAULT_PERSONA,
            docker_image_id="",
        ),
    )
    monkeypatch.setattr(aichat_worker_service, "list_worker_local_skills", lambda worker_id: [])
    monkeypatch.setattr(
        aichat_worker_service,
        "save_worker_local_skill",
        lambda **kwargs: saved.append(kwargs) or kwargs,
    )

    worker = aichat_worker_service.ensure_default_ai_chat_worker()

    assert worker["worker_id"] == 42
    saved_ids = {item["skill_id"] for item in saved}
    assert "bioinformatics-figure-generator" in saved_ids
    assert "bioinformatics-figure-editor" in saved_ids
    assert any("Fig Notes" in item["prompt_markdown"] for item in saved)


def test_default_ai_chat_worker_refreshes_builtin_figure_editor_skill(monkeypatch):
    saved: list[dict] = []

    monkeypatch.setattr(
        aichat_worker_service.worker_registry_service,
        "find_worker_by_name",
        lambda *args, **kwargs: SimpleNamespace(
            id=42,
            worker_name=aichat_worker_service.AI_CHAT_DEFAULT_WORKER_NAME,
            worker_type=aichat_worker_service.AI_CHAT_DEFAULT_WORKER_TYPE,
            persona_prompt=aichat_worker_service.AI_CHAT_DEFAULT_PERSONA,
            docker_image_id="",
        ),
    )
    monkeypatch.setattr(
        aichat_worker_service,
        "list_worker_local_skills",
        lambda worker_id: [
            {
                "id": "bioinformatics-figure-editor",
                "source": {"kind": "ai_chat_default_skill", "version": "2026-06-28"},
            }
        ],
    )
    monkeypatch.setattr(
        aichat_worker_service,
        "save_worker_local_skill",
        lambda **kwargs: saved.append(kwargs) or kwargs,
    )

    aichat_worker_service.ensure_default_ai_chat_worker()

    editor = next(item for item in saved if item["skill_id"] == "bioinformatics-figure-editor")
    assert "worker VLM" in editor["prompt_markdown"]
    assert "nearby scripts/logs" in editor["prompt_markdown"]
    assert editor["source_payload"]["version"] == aichat_worker_service._AI_CHAT_DEFAULT_SKILL_VERSION
