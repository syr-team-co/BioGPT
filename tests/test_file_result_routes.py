from __future__ import annotations

import io
import json
from datetime import datetime

import pytest
from flask import Flask

pytest.importorskip("flask_sqlalchemy")

from backend.extensions import db
from backend.models import FileModel
from backend.routes import file_routes


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    files_root = tmp_path / "files"
    logs_root = tmp_path / "logs"
    files_root.mkdir(parents=True, exist_ok=True)
    logs_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(file_routes, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(file_routes, "FILES_DIR", str(files_root))
    monkeypatch.setattr(file_routes, "LOGS_DIR", str(logs_root))
    monkeypatch.setattr(file_routes, "FILE_URL_PREFIX", "http://127.0.0.1:5000/file/files/")

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SQLALCHEMY_EXPIRE_ON_COMMIT"] = False
    db.init_app(app)
    app.register_blueprint(file_routes.files_bp)

    with app.app_context():
        db.create_all()

    yield app, files_root

    with app.app_context():
        db.session.remove()
        db.drop_all()


def test_versioned_thumbnail_cache_and_figure_scope(app_env, monkeypatch):
    from PIL import Image
    from backend.services.files import file_result_service as service

    app, root = app_env
    folder = root / "demo" / "outputs"
    folder.mkdir(parents=True)
    photo = folder / "plot.png"
    (folder / "redraw.R").write_text('ggsave("plot.png", width=6)')
    (folder / "points.csv").write_text("x,y")
    (folder / ".private.R").write_text("not visible")
    (folder / "alias.R").symlink_to(folder / "redraw.R")
    client = app.test_client()
    monkeypatch.setattr(service, "ensure_artifact_for_path", lambda *_a, **_k: None)
    monkeypatch.setattr(service, "public_artifact_payload", lambda _p: None)
    urls = []
    for color in ("red", "blue"):
        Image.new("RGB", (1280, 800), color).save(photo)
        original = photo.read_bytes()
        data = client.get("/api/files/preview", query_string={"path": str(photo)}).get_json()["data"]
        url = data["thumbnailUrl"]
        urls.append(url)
        thumb = client.get(url)
        assert thumb.status_code == 200
        assert Image.open(io.BytesIO(thumb.data)).size == (640, 400)
        assert client.get(url, headers={"If-None-Match": thumb.headers["ETag"]}).status_code == 304
        assert client.get(data["downloadUrl"]).data == original
    assert urls[0] != urls[1]

    def index(path):
        return client.get("/api/files/figure-index", query_string={"project_path": str(root / "demo"), "path": path})

    data = index("outputs/plot.png").get_json()["data"]
    assert not data["publication"]
    assert len(data["scripts"]) == 1 and data["scripts"][0]["figure_lines"] == [1]
    assert data["scripts"][0]["association"] == "same_directory"
    assert data["data"][0]["path"] == "outputs/points.csv"
    assert index("../demo/outputs/plot.png").status_code == 404
    assert index("outputs/.private.R").status_code == 404


def test_workspace_search_scopes_paths_and_is_read_only(app_env):
    app, root = app_env
    project = root / "demo"
    (project / "raw").mkdir(parents=True, exist_ok=True)
    (project / "raw" / "Cells_α.csv").write_text("input")
    (project / "raw" / "cells_plot.png").write_text("plot")
    (project / ".private").mkdir()
    (project / ".private" / "cells.png").write_text("hidden")
    (project / "alias").symlink_to(project / ".private", target_is_directory=True)
    (project / "cells.png").symlink_to(project / ".private" / "cells.png")
    (root / "other").mkdir()
    (root / "other" / "cells.csv").write_text("another")
    before = sorted(project.rglob("*"))
    def search(q, path=project):
        return app.test_client().get("/api/files/workspace-search",
                                     query_string={"project_path": str(path), "q": q})

    result = search("CELLS_")
    assert result.status_code == 200
    assert "no-store" in result.headers["Cache-Control"]
    assert {item["path"]: item["kind"] for item in result.get_json()["data"]["items"]} == {
        "raw/Cells_α.csv": "File", "raw/cells_plot.png": "Figure"}
    assert not search("cells.png").get_json()["data"]["items"]
    assert search("cells", project / ".private").status_code == 400
    assert search("cells", project / "alias").status_code == 400
    assert search("cells", root).status_code == 400
    assert search("x").status_code == search("x" * 161).status_code == 400
    assert sorted(project.rglob("*")) == before


def test_project_picker_never_descends_into_results(app_env, monkeypatch):
    app, root = app_env
    for name in ["z", "Alpha", ".biolab", "__tmp", "数据"]:
        (root / name / "outputs").mkdir(parents=True)
    (root / "z" / "outputs" / "report.md").write_text("private result")
    (root / "loose.txt").touch()
    client = app.test_client()
    tree = client.get("/api/files").get_json()["data"]["files"]
    assert next(r for r in tree if r["name"] == "z")["dirList"][0]["dirList"][0]["name"] == "report.md"

    real_scan = file_routes.os.scandir
    def top_only(path):
        assert str(path) == str(root), "Picker scanned a nested directory"
        return real_scan(path)

    with monkeypatch.context() as patch:
        patch.setattr(file_routes.os, "scandir", top_only)
        response = client.get("/api/files?view=projects")
    assert response.get_json()["data"]["files"] == [
        {"name": name, "path": (root / name).as_posix(), "isFile": False}
        for name in ("Alpha", "z", "数据")
    ]


def test_file_browser_reads_only_requested_level(app_env, monkeypatch):
    app, root = app_env
    folder = root / "数据"
    (folder / ".cache" / "child").mkdir(parents=True)
    (folder / "one.csv").touch()
    (root / "report.md").touch()
    client = app.test_client()
    scans = []
    scan = file_routes.os.scandir

    def record(path):
        scans.append(str(path))
        return scan(path)

    with monkeypatch.context() as patch:
        patch.setattr(file_routes.os, "scandir", record)
        top = client.get("/api/files/children").get_json()["data"]
        assert scans == [str(root)]
        assert top["workDir"] == root.as_posix()
        assert [row["name"] for row in top["files"]] == ["数据", "report.md"]
        assert all(row["dirList"] == [] for row in top["files"])
        sub = client.get("/api/files/children", query_string={"path": top["files"][0]["path"]})
        assert [row["name"] for row in sub.get_json()["data"]["files"]] == [".cache", "one.csv"]
        assert scans == [str(root), str(folder)]

    for path in ["..", root.parent.as_posix(), "数据/../数据", "bad\x00path"]:
        assert client.get("/api/files/children", query_string={"path": path}).status_code == 400
    for path in ["missing", "report.md"]:
        assert client.get("/api/files/children", query_string={"path": path}).status_code == 404


def test_file_browser_does_not_follow_links(app_env):
    app, root = app_env
    (root / "real" / "sub").mkdir(parents=True)
    (root / "link").symlink_to(root / "real", target_is_directory=True)
    (root / "outside").symlink_to(root.parent, target_is_directory=True)
    client = app.test_client()
    assert [r["name"] for r in client.get("/api/files/children").get_json()["data"]["files"]] == ["real"]
    for path in ["link", "link/sub", "outside/logs"]:
        assert client.get("/api/files/children", query_string={"path": path}).status_code == 400


def test_files_preview_requires_path(app_env):
    app, _files_root = app_env
    client = app.test_client()

    resp = client.get("/api/files/preview")
    payload = resp.get_json()

    assert resp.status_code == 400
    assert payload["code"] == 400
    assert payload["msg"] == "Path required"


def test_project_tree_lists_only_one_visible_project_level(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    output_dir = project_dir / "outputs"
    output_dir.mkdir(parents=True)
    (project_dir / ".biolab").mkdir()
    (project_dir / "report.md").write_text("done", encoding="utf-8")
    (output_dir / "result.csv").write_text("x\n1\n", encoding="utf-8")

    client = app.test_client()
    resp = client.get(
        "/api/files/project-tree",
        query_string={"project_path": str(project_dir)},
    )
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["code"] == 200
    assert [entry["name"] for entry in payload["data"]["entries"]] == ["outputs", "report.md"]
    assert payload["data"]["entries"][0]["has_children"] is True

    nested_resp = client.get(
        "/api/files/project-tree",
        query_string={"project_path": str(project_dir), "relative_path": "outputs"},
    )
    nested = nested_resp.get_json()["data"]["entries"]
    assert [entry["relative_path"] for entry in nested] == ["outputs/result.csv"]


@pytest.mark.parametrize("name,count,entry", [("one", 0, "0"), ("多项目", 501, "1"), ("long", 1002, "0")])
def test_compact_tree_lists_all_entries_without_probing_subdirectories(app_env, monkeypatch, name, count, entry):
    app, root = app_env
    project = root / name
    directory = project / "outputs"
    directory.mkdir(parents=True)
    for index in range(count):
        (directory / f"T{index:04d}").mkdir()
    (directory / "result.csv").write_text("value")
    scans = []
    scan = file_routes.os.scandir

    def one_level(path):
        scans.append(path)
        return scan(path)

    with monkeypatch.context() as patch:
        patch.setattr(file_routes.os, "scandir", one_level)
        data = app.test_client().get("/api/files/project-tree", query_string={
            "project_path": str(project), "relative_path": "outputs", "entry": entry, "compact": 1,
        }).get_json()["data"]
    assert scans == [directory]
    assert data["truncated"] is False
    assert [row["name"] for row in data["entries"]] == [f"T{i:04d}" for i in range(count)] + ["result.csv"]
    assert data["entries"][-1]["relative_path"] == "outputs/result.csv"
    assert all("modified_at" not in row for row in data["entries"])
    normal = app.test_client().get("/api/files/project-tree", query_string={
        "project_path": str(project), "relative_path": "outputs",
    }).get_json()["data"]
    assert len(normal["entries"]) == count + 1
    assert normal["entries"][-1]["size_bytes"] == 5


def test_compact_tree_keeps_hidden_and_linked_subtrees_unavailable(app_env):
    app, root = app_env
    project = root / "analysis"
    (project / "inputs" / "nested").mkdir(parents=True)
    (project / ".biolab" / "hidden").mkdir(parents=True)
    (project / "shortcut").symlink_to(project / "inputs", target_is_directory=True)
    client = app.test_client()
    for entry in [0, 1]:
        query = {"project_path": str(project), "compact": 1, "entry": entry}
        data = client.get("/api/files/project-tree", query_string=query).get_json()["data"]
        assert [row["name"] for row in data["entries"]] == ["inputs"]
        for path in [".biolab/hidden", "shortcut/nested", "../"]:
            assert client.get("/api/files/project-tree", query_string={
                **query, "relative_path": path,
            }).status_code == 400
        assert client.get("/api/files/project-tree", query_string={
            **query, "project_path": str(project / ".biolab"),
        }).status_code == 400


def test_project_tree_rejects_paths_outside_files_workspace(app_env, tmp_path):
    app, _files_root = app_env
    outside = tmp_path / "outside"
    outside.mkdir()

    client = app.test_client()
    resp = client.get(
        "/api/files/project-tree",
        query_string={"project_path": str(outside)},
    )

    assert resp.status_code == 400
    assert "inside the files workspace" in resp.get_json()["msg"]


def test_project_tree_rejects_relative_path_escape(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir()

    client = app.test_client()
    resp = client.get(
        "/api/files/project-tree",
        query_string={"project_path": str(project_dir), "relative_path": "../"},
    )

    assert resp.status_code == 400
    assert resp.get_json()["msg"] == "Invalid relative_path"


def test_input_entry_browses_real_type_not_filename_suffix(app_env):
    app, files_root = app_env
    project = files_root / 'demo'
    folder = project / 'sample.TenX.matrix'
    folder.mkdir(parents=True)
    (folder / 'README').write_text('input without extension')
    (folder / 'with space.csv').write_text('x\n1')
    client = app.test_client()
    def get(path):
        return client.get('/api/files/project-tree', query_string={
            'project_path': str(project), 'relative_path': path, 'entry': '1'})
    assert get('sample.TenX.matrix').get_json()['data']['is_file'] is False
    data = get('sample.TenX.matrix/README').get_json()['data']
    assert data['is_file'] is True and data['relative_path'] == 'sample.TenX.matrix/README'
    assert get('sample.TenX.matrix/with space.csv').status_code == 200
    assert get('../secret').status_code == 400
    assert get('missing').status_code == 404
    (project / '.biolab').mkdir()
    (project / '.biolab' / 'control.json').write_text('{}')
    assert get('.biolab/control.json').status_code == 400
    (project / 'link').symlink_to(folder, target_is_directory=True)
    assert get('link').status_code == 400


def test_project_chat_attachment_uploads_to_project_data_media_and_can_be_served(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    (project_dir / "project_data").mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\n" + b"test-image"

    client = app.test_client()
    upload = client.post(
        "/api/files/project-attachments",
        data={
            "project_path": str(project_dir),
            "file": (io.BytesIO(png), "plot.png"),
        },
        content_type="multipart/form-data",
    )
    payload = upload.get_json()

    assert upload.status_code == 200
    attachment = payload["data"]["attachment"]
    assert attachment["path"] == "media/images/plot.png"
    assert attachment["mounted_path"] == "/workspace/project_data/media/images/plot.png"

    served = client.get(
        "/api/files/project-attachments/content",
        query_string={
            "project_path": str(project_dir),
            "path": attachment["path"],
        },
    )
    assert served.status_code == 200
    assert served.data == png


def test_files_preview_supports_relative_path(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    file_path = project_dir / "notes.txt"
    file_path.write_text("hello", encoding="utf-8")

    with app.app_context():
        db.session.add(
            FileModel(
                file_name="notes.txt",
                extension=".txt",
                size_bytes=file_path.stat().st_size,
                sha256="hash",
                mime_type="text/plain",
                storage_path=str(file_path),
                modified_time=datetime.utcnow(),
            )
        )
        db.session.commit()

    client = app.test_client()
    resp = client.get("/api/files/preview", query_string={"path": "./files/demo/notes.txt"})
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["code"] == 200
    assert payload["data"]["type"] == "txt"
    assert payload["data"]["downloadUrl"].endswith("/demo/notes.txt")


def test_files_preview_renders_docx_as_cached_pdf(app_env, monkeypatch, tmp_path):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    docx_path = project_dir / "manuscript_v1.docx"
    docx_path.write_bytes(b"test-docx")
    preview_pdf = tmp_path / "preview.pdf"
    preview_pdf.write_bytes(b"%PDF-1.4\npreview")

    monkeypatch.setattr(
        file_routes.file_result_service,
        "_ensure_docx_pdf_preview",
        lambda _path: preview_pdf,
    )

    client = app.test_client()
    preview_response = client.get(
        "/api/files/preview",
        query_string={"path": str(docx_path)},
    )
    preview_payload = preview_response.get_json()["data"]

    assert preview_response.status_code == 200
    assert preview_payload["type"] == "docx"
    assert preview_payload["previewUrl"].startswith("/api/files/docx-preview?path=")
    assert preview_payload["downloadUrl"].endswith("/demo/manuscript_v1.docx")

    rendered_response = client.get(
        "/api/files/docx-preview",
        query_string={"path": str(docx_path)},
    )
    assert rendered_response.status_code == 200
    assert rendered_response.mimetype == "application/pdf"
    assert rendered_response.data.startswith(b"%PDF-1.4")
    assert rendered_response.headers["Content-Disposition"].startswith("inline;")
    assert rendered_response.headers["Cache-Control"].startswith("private,")


def test_docx_preview_rejects_files_outside_project_workspace(app_env, tmp_path):
    app, _files_root = app_env
    outside_docx = tmp_path / "outside.docx"
    outside_docx.write_bytes(b"outside")

    response = app.test_client().get(
        "/api/files/docx-preview",
        query_string={"path": str(outside_docx)},
    )

    assert response.status_code == 403


def test_files_preview_renders_notebook_as_safe_structured_data(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    file_path = project_dir / "analysis.ipynb"
    file_path.write_text(
        json.dumps(
            {
                "nbformat": 4,
                "nbformat_minor": 5,
                "metadata": {
                    "kernelspec": {"name": "python3", "display_name": "Python 3"},
                    "language_info": {"name": "python"},
                },
                "cells": [
                    {
                        "cell_type": "markdown",
                        "metadata": {},
                        "source": ["# Safe notebook\n", "This is **saved** content."],
                    },
                    {
                        "cell_type": "code",
                        "metadata": {},
                        "execution_count": 7,
                        "source": ["print('hello')"],
                        "outputs": [
                            {"output_type": "stream", "name": "stdout", "text": ["hello\n"]},
                            {
                                "output_type": "display_data",
                                "metadata": {},
                                "data": {"text/html": "<script>window.evil = true</script><b>report</b>"},
                            },
                            {
                                "output_type": "display_data",
                                "metadata": {},
                                "data": {"image/png": "aGVsbG8="},
                            },
                            {
                                "output_type": "error",
                                "ename": "ValueError",
                                "evalue": "bad input",
                                "traceback": ["ValueError: bad input"],
                            },
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    client = app.test_client()
    resp = client.get("/api/files/preview", query_string={"path": str(file_path)})
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["code"] == 200
    preview = payload["data"]
    assert preview["type"] == "notebook"
    notebook = preview["notebookResult"]
    assert notebook["safeMode"] is True
    assert notebook["cellCount"] == 2
    assert notebook["kernelName"] == "Python 3"
    assert notebook["language"] == "python"
    assert notebook["cells"][1]["executionCount"] == 7
    assert notebook["cells"][1]["outputs"][0]["text"] == "hello\n"
    html_output = notebook["cells"][1]["outputs"][1]
    assert html_output["format"] == "html-source"
    assert html_output["safeMode"] is True
    assert html_output["text"].startswith("<script>")
    assert "htmlResult" not in html_output
    image_output = notebook["cells"][1]["outputs"][2]
    assert image_output["format"] == "image"
    assert image_output["imageDataUrl"] == "data:image/png;base64,aGVsbG8="
    error_output = notebook["cells"][1]["outputs"][3]
    assert error_output["format"] == "error"
    assert error_output["errorName"] == "ValueError"


def test_files_preview_reports_malformed_notebook_without_executing_it(app_env):
    app, files_root = app_env
    file_path = files_root / "broken.ipynb"
    file_path.write_text("{not valid json", encoding="utf-8")

    client = app.test_client()
    resp = client.get("/api/files/preview", query_string={"path": str(file_path)})
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["data"]["type"] == "notebook"
    notebook = payload["data"]["notebookResult"]
    assert notebook["safeMode"] is True
    assert notebook["cells"] == []
    assert notebook["error"].startswith("Failed to parse notebook:")


def test_output_bundle_lists_only_task_output_files(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    output_dir = project_dir / "outputs" / "act_123"
    nested_dir = output_dir / "tables"
    nested_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (nested_dir / "summary.csv").write_text("cell_type,score\nB,4.2\n", encoding="utf-8")
    (project_dir / "raw.csv").write_text("do,not,expose\n", encoding="utf-8")

    client = app.test_client()
    resp = client.get(
        "/api/files/output-bundle",
        query_string={
            "project_path": str(project_dir),
            "root_path": "outputs/act_123",
        },
    )
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["data"]["root_path"] == "outputs/act_123"
    assert payload["data"]["file_count"] == 2
    assert [item["path"] for item in payload["data"]["files"]] == [
        "outputs/act_123/plot.png",
        "outputs/act_123/tables/summary.csv",
    ]
    assert payload["data"]["files"][1]["previewable"] is True


def test_output_bundle_rejects_paths_outside_outputs(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)

    client = app.test_client()
    resp = client.get(
        "/api/files/output-bundle",
        query_string={
            "project_path": str(project_dir),
            "root_path": "../demo",
        },
    )

    assert resp.status_code == 400
    assert "project-relative" in resp.get_json()["msg"]


def test_output_bundle_rejects_symlink_in_requested_root(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    real_output_dir = project_dir / "outputs" / "real"
    real_output_dir.mkdir(parents=True, exist_ok=True)
    (real_output_dir / "result.csv").write_text("value\n1\n", encoding="utf-8")
    alias = project_dir / "outputs" / "alias"
    try:
        alias.symlink_to(real_output_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symbolic links are unavailable: {exc}")

    client = app.test_client()
    resp = client.get(
        "/api/files/output-bundle",
        query_string={
            "project_path": str(project_dir),
            "root_path": "outputs/alias",
        },
    )

    assert resp.status_code == 400
    assert "symbolic links" in resp.get_json()["msg"]


def test_output_bundle_rejects_symlinked_outputs_directory(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    real_outputs = project_dir / "real_outputs" / "act_123"
    real_outputs.mkdir(parents=True, exist_ok=True)
    try:
        (project_dir / "outputs").symlink_to(
            project_dir / "real_outputs",
            target_is_directory=True,
        )
    except OSError as exc:
        pytest.skip(f"symbolic links are unavailable: {exc}")

    client = app.test_client()
    resp = client.get(
        "/api/files/output-bundle",
        query_string={
            "project_path": str(project_dir),
            "root_path": "outputs/act_123",
        },
    )

    assert resp.status_code == 400
    assert "symbolic links" in resp.get_json()["msg"]


def test_output_bundle_ignores_symlinked_files_and_directories(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    output_dir = project_dir / "outputs" / "act_123"
    external_dir = project_dir / "outputs" / "external"
    output_dir.mkdir(parents=True, exist_ok=True)
    external_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "real.csv").write_text("value\n1\n", encoding="utf-8")
    external_file = external_dir / "hidden.csv"
    external_file.write_text("secret\n2\n", encoding="utf-8")
    try:
        (output_dir / "linked.csv").symlink_to(external_file)
        (output_dir / "linked_dir").symlink_to(external_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symbolic links are unavailable: {exc}")

    client = app.test_client()
    resp = client.get(
        "/api/files/output-bundle",
        query_string={
            "project_path": str(project_dir),
            "root_path": "outputs/act_123",
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()["data"]
    assert [item["relative_path"] for item in payload["files"]] == ["real.csv"]
    assert payload["directories"] == []


def test_public_html_artifact_has_strict_sandbox_headers(app_env):
    app, files_root = app_env
    html_path = files_root / "demo" / "outputs" / "act_123" / "report.html"
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(
        "<script>fetch('/api/healthz')</script><h1>report</h1>",
        encoding="utf-8",
    )

    client = app.test_client()
    resp = client.get("/file/files/demo/outputs/act_123/report.html")

    assert resp.status_code == 200
    policy = resp.headers["Content-Security-Policy"]
    assert "sandbox" in policy
    assert "default-src 'none'" in policy
    assert "script-src 'none'" in policy
    assert "connect-src 'none'" in policy
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_new_folder_route_creates_directory(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)

    client = app.test_client()
    resp = client.post("/api/files/newFolder", json={"path": str(project_dir), "newDirName": "results"})
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["code"] == 200
    assert (project_dir / "results").is_dir()


def test_new_folder_route_rejects_path_traversal_name(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)

    client = app.test_client()
    resp = client.post("/api/files/newFolder", json={"path": str(project_dir), "newDirName": "../escape"})
    payload = resp.get_json()

    assert resp.status_code == 400
    assert payload["code"] == 400
    assert not (files_root / "escape").exists()


def test_delete_route_rejects_biolab_state_directory(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    biolab_dir = project_dir / ".biolab"
    biolab_dir.mkdir(parents=True, exist_ok=True)
    plan_path = biolab_dir / "plan.json"
    plan_path.write_text('{"nodes": []}', encoding="utf-8")

    client = app.test_client()
    resp = client.post("/api/files/delete", json={"path": str(biolab_dir)})
    payload = resp.get_json()

    assert resp.status_code == 403
    assert payload["code"] == 403
    assert biolab_dir.exists()
    assert plan_path.exists()


def test_delete_route_rejects_biolab_state_children(app_env):
    app, files_root = app_env
    project_dir = files_root / "demo"
    biolab_dir = project_dir / ".biolab"
    biolab_dir.mkdir(parents=True, exist_ok=True)
    plan_path = biolab_dir / "plan.json"
    plan_path.write_text('{"nodes": []}', encoding="utf-8")

    client = app.test_client()
    resp = client.post("/api/files/delete", json={"path": str(plan_path)})
    payload = resp.get_json()

    assert resp.status_code == 403
    assert payload["code"] == 403
    assert plan_path.exists()
