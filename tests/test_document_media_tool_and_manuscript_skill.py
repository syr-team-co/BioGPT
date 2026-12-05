from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from backend.services.biolab.biomanager.biolab_skill_registry_service import (
    load_biolab_skill_records,
)
from backend.services.biolab.worker import worker_agent_loop_service
from backend.services.biolab.worker.worker_skill_registry_service import (
    load_worker_skill_records,
    select_worker_reference_skill_records,
)
from backend.tools.document_media import (
    DocumentMediaError,
    run_document_media_operation,
)


def test_legacy_project_control_tools_are_not_exposed_as_skills():
    records = load_biolab_skill_records()
    ids = {str(item.get("id") or "") for item in records}

    assert not {
        "delete_project_artifact",
        "delete_task_node",
        "get_meta_text",
        "recruit_worker",
    } & ids


def test_document_media_is_a_tool_and_manuscript_writing_is_the_reference_skill():
    records = load_worker_skill_records()
    ids = {str(item.get("id") or "") for item in records}
    record = next(item for item in records if item.get("id") == "write_scientific_manuscript")

    assert not {
        "ingest_repo_as_worker_skill",
        "install_repo_dependency",
        "install_worker_packages",
        "update_worker_persona",
    } & ids
    assert record["type"] == "reference"
    assert record["scope"] == "specialist"
    assert "project_chat" in record["allowed_surfaces"]
    assert "document_media" not in ids
    assert "document_media" in worker_agent_loop_service.TOOL_REGISTRY
    assert "write_scientific_manuscript" in {
        str(item.get("id") or "") for item in select_worker_reference_skill_records()
    }
    assert record["prompt_markdown"].startswith("# Write Scientific Manuscript")
    assert "name: write-scientific-manuscript" not in record["prompt_markdown"]


def test_document_media_rejects_paths_outside_project(tmp_path: Path):
    with pytest.raises(DocumentMediaError, match="inside the current project"):
        run_document_media_operation(
            project_root=str(tmp_path),
            args={
                "operation": "convert_figure",
                "source_figure": "../outside.pdf",
                "output_png": "preview/out.png",
            },
        )


def test_manuscript_writing_skill_manifest_is_valid_json():
    skill_path = (
        Path(__file__).resolve().parents[1]
        / "backend"
        / "skills"
        / "worker"
        / "write-scientific-manuscript"
        / "skill.json"
    )
    payload = json.loads(skill_path.read_text(encoding="utf-8"))

    assert payload["id"] == "write_scientific_manuscript"
    assert "document_media" in payload["recommended_tools"]


@pytest.mark.skipif(
    shutil.which("libreoffice") is None and shutil.which("soffice") is None,
    reason="LibreOffice is required for the document rendering integration test",
)
def test_document_media_builds_renders_and_validates_illustrated_docx(tmp_path: Path):
    pytest.importorskip("docx")
    pytest.importorskip("fitz")
    image_module = pytest.importorskip("PIL.Image")

    figure_path = tmp_path / "figure.png"
    image_module.new("RGB", (640, 360), color=(238, 246, 255)).save(figure_path)
    source_path = tmp_path / "manuscript.md"
    source_path.write_text(
        "# Results\n\nFive samples passed input validation.\n\n"
        "![Figure 1. Input validation overview](figure.png)\n",
        encoding="utf-8",
    )

    result = run_document_media_operation(
        project_root=str(tmp_path),
        args={
            "operation": "build_docx",
            "source_markdown": "manuscript.md",
            "output_docx": "deliverables/manuscript.docx",
            "preview_dir": "deliverables/preview",
            "validation_json": "deliverables/document_validation.json",
            "min_images": 1,
        },
    )

    assert result["valid"] is True
    assert result["embedded_images"] == 1
    assert result["preview_page_count"] >= 1
    assert (tmp_path / result["docx"]).is_file()
    assert (tmp_path / result["pdf"]).is_file()
    assert (tmp_path / result["preview_images"][0]["path"]).is_file()
    validation = json.loads(
        (tmp_path / result["validation_json"]).read_text(encoding="utf-8")
    )
    assert validation["valid"] is True
