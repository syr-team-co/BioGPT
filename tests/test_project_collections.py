import json
from types import SimpleNamespace

import pytest
from flask import Flask

from backend.routes import file_routes, studio_routes
from backend.services.files import project_collections


@pytest.fixture
def listing(tmp_path, monkeypatch):
    root = tmp_path / "files"
    (root / "样例").mkdir(parents=True)
    (root / "Parent" / "样例").mkdir(parents=True)
    (root / "样例 2").mkdir()
    (root / "notes.txt").touch()
    config = tmp_path / "project_collections.json"
    monkeypatch.setattr(project_collections, "CONFIG_FILE", config)
    monkeypatch.setattr(file_routes, "FILES_DIR", str(root))
    # The same list is reused to detect accidental mutation on cache hits.
    records = [
        {"id": str(i), "name": "样例", "path": str(folder / "样例")}
        for i, folder in enumerate((root, root / "Parent", tmp_path))
    ]
    studio = SimpleNamespace(files_root=root, projects=lambda *, fresh: records)
    monkeypatch.setattr(studio_routes, "studio_files", studio)
    app = Flask(__name__)
    app.register_blueprint(file_routes.files_bp)
    app.register_blueprint(studio_routes.studio_bp)
    return app.test_client(), config, records


def test_exact_project_roots_only_and_no_stale_studio_labels(listing):
    client, config, records = listing
    endpoints = ["/api/files?view=projects", "/api/files/children", "/api/files/children?path=Parent",
                 "/api/files", "/api/studio/projects"]
    old = [client.get(url).get_json() for url in endpoints]
    config.write_text(json.dumps({"collections": {"演示": ["样例", "notes.txt", "absent"]}}), encoding="utf-8-sig")
    results = [client.get(url).get_json() for url in endpoints]
    for response in results[:2]:
        rows = response["data"]["files"]
        assert [r["name"] for r in rows if "collection" in r] == ["样例"]
        assert next(r for r in rows if r["name"] == "样例").pop("collection") == "演示"
    assert results[-1][0].pop("collection") == "演示"
    assert results == old
    assert records == old[-1]
    config.write_text('{"collections":{}}', encoding="utf-8")
    assert client.get("/api/studio/projects?refresh=1").get_json() == old[-1]


@pytest.mark.parametrize("invalid", [
    b"\xff", b"{", b"[]", b'{"collections":null}', b'{"collections":{"A":"Parent"}}',
    b'{"collections":{"A":["Parent",{}]}}', b'{"collections":{"A":["Parent"],"B":["Parent"]}}',
])
def test_bad_config_does_not_change_the_listing(listing, invalid):
    client, config, _ = listing
    url = "/api/files?view=projects"
    initial = client.get(url).get_json()
    config.write_bytes(invalid)
    assert client.get(url).get_json() == initial


def test_config_read_once_per_root_listing(listing, monkeypatch):
    client, _, _ = listing
    calls = []
    monkeypatch.setattr(project_collections, "_labels", lambda: calls.append(True) or {})
    for url in ["/api/files?view=projects", "/api/files/children", "/api/studio/projects",
                "/api/files/children?path=Parent", "/api/files"]:
        assert client.get(url).status_code == 200
    assert len(calls) == 3
