from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from werkzeug.datastructures import FileStorage

from backend.services.files import chat_attachment_service as service


def _upload(name: str, content: bytes, mime_type: str = "application/octet-stream") -> FileStorage:
    return FileStorage(stream=io.BytesIO(content), filename=name, content_type=mime_type)


def _docx_bytes(text: str) -> bytes:
    target = io.BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>'
    )
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return target.getvalue()


def test_project_attachment_is_saved_under_media_and_hydrated(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(service, "resolve_project_data_dir", lambda value: (value, value))
    saved = service.save_project_attachment(
        project_path=str(tmp_path),
        file_storage=_upload("患者信息.docx", _docx_bytes("TC means tumor center")),
    )

    assert saved["path"].startswith("media/documents/")
    assert saved["mounted_path"].startswith("/workspace/project_data/media/documents/")
    normalized = service.normalize_project_attachments(
        project_path=str(tmp_path),
        attachments=[{"path": saved["path"], "mounted_path": "/tampered"}],
    )
    assert normalized[0]["mounted_path"] == saved["mounted_path"]

    content = service.build_model_user_content(
        text="Please inspect the document.",
        attachments=normalized,
        project_path=str(tmp_path),
    )
    assert isinstance(content, str)
    assert "TC means tumor center" in content


def test_project_attachment_rejects_path_outside_media(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(service, "resolve_project_data_dir", lambda value: (value, value))
    outside = tmp_path / "outside.txt"
    outside.write_text("no", encoding="utf-8")
    with pytest.raises(ValueError, match="project_data/media"):
        service.normalize_project_attachments(
            project_path=str(tmp_path),
            attachments=[{"path": "outside.txt"}],
        )


def test_image_attachment_becomes_vision_content(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(service, "resolve_project_data_dir", lambda value: (value, value))
    png = b"\x89PNG\r\n\x1a\n" + b"test-image"
    saved = service.save_project_attachment(
        project_path=str(tmp_path),
        file_storage=_upload("plot.png", png, "image/png"),
    )
    content = service.build_model_user_content(
        text="What does this show?",
        attachments=[saved],
        project_path=str(tmp_path),
    )
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
