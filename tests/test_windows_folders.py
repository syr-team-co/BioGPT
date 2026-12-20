"""Windows host picker: all filesystem, authority and UI requests are isolated."""
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from backend.services.files import windows_folders as folders
from backend.services.files.mapcore_content import create_folder, save_stream
from backend.services.mapcore.events import Actor
from scripts import windows_folder_mount as host


@pytest.fixture
def picker(tmp_path, monkeypatch):
    from backend.routes import file_routes
    root = tmp_path / 'files'
    spool = tmp_path / 'queue'
    root.mkdir()
    spool.mkdir()
    (spool / 'ready').touch()
    monkeypatch.setattr(file_routes, 'FILES_DIR', str(root))
    monkeypatch.setattr(folders, '_spool', lambda: spool)
    monkeypatch.setenv('BIOGPT_WINDOWS_FOLDERS', '1')
    app = Flask('test')
    app.config['TESTING'] = True
    app.register_blueprint(file_routes.files_bp)
    return app.test_client(), spool, root


API = '/api/files/windows-folder'
HEADERS = {'Origin': 'http://localhost:3000', 'Sec-Fetch-Site': 'same-origin', 'X-BioGPT-Picker': 'native'}


def test_native_selection_only(picker, monkeypatch):
    client, spool, root = picker
    assert client.get('/api/files?view=projects').json['data']['windows_folder_picker']
    for extra in ({'Origin': 'https://localhost.evil.test'}, {'Sec-Fetch-Site': 'cross-site'}, {'X-BioGPT-Picker': ''}):
        assert client.post(API, headers={**HEADERS, **extra}).status_code == 403
    assert client.post(API, headers=HEADERS, json={'path': 'D:\\data'}).status_code == 403
    assert client.post(API + '?path=/mnt/d', headers=HEADERS).status_code == 403
    assert not (spool / 'pending').exists()
    monkeypatch.delenv('BIOGPT_WINDOWS_FOLDERS')
    assert not client.get('/api/files?view=projects').json['data']['windows_folder_picker']
    assert client.post(API, headers=HEADERS).status_code == 409


def test_cancel_busy_disconnect_and_idempotent_result(picker, monkeypatch):
    client, spool, root = picker
    token = client.post(API, headers=HEADERS).json['data']['id']
    assert (spool / 'pending').read_text() == token
    url = API + '/' + token
    assert client.post(API, headers=HEADERS).status_code == 409
    assert client.get(url).json['data'] == {'status': 'pending'}
    assert client.get(API + '/not-a-token').status_code == 409
    receipt = spool / (token + '.json')
    receipt.write_text(json.dumps({'status': 'cancelled'}))
    assert client.get(url).json['data'] == {'status': 'cancelled'}
    assert not list(root.iterdir())
    name = host._project_name(Path('/mnt/d/研究 数据/样例'))
    receipt.write_text(json.dumps({'status': 'ready', 'name': '../' + name}))
    assert client.get(url).status_code == 409
    receipt.write_text(json.dumps({'status': 'ready', 'name': name}))
    project = root / name
    (project / 'raw').mkdir(parents=True)
    (project / '.windows-input').touch()
    assert client.get(url).status_code == 409
    with pytest.raises(ValueError, match='disconnected'):
        folders.guard_runtime(project)
    monkeypatch.setattr(folders, 'mounted', lambda folder: folder == project)
    folders.guard_runtime(project)
    for _ in range(2):
        assert client.get(url).json['data'] == {'status':'ready', 'name':name, 'path':project.as_posix()}


def test_writes_blocked_before_file_service_or_fallback(picker):
    client, _, files = picker
    project = files / host._project_name(Path('/mnt/d/study'))
    raw = project / 'raw'
    raw.mkdir(parents=True)
    (project / '.windows-input').touch()
    sample = raw / 'data.csv'
    sample.write_bytes(b'untouched')
    for route, payload in [
        ('delete', {'path':str(sample)}), ('delete', {'path':str(project)}),
        ('newFolder', {'path':str(raw), 'newDirName':'unsafe'}),
        ('rename', {'path':str(sample), 'name':'renamed.csv'}),
    ]:
        result = client.post('/api/files/' + route, json=payload)
        assert result.status_code in (403, 409) and 'read-only' in result.json['msg']
    result = client.post('/api/files/upload', data={'path':str(raw), 'file':(BytesIO(b'bad'), 'data.csv')})
    assert result.status_code == 409 and 'read-only' in result.json['msg']
    assert list(raw.iterdir()) == [sample] and sample.read_bytes() == b'untouched'
    folders.guard_write(project, 'outputs/plot.png')
    folders.guard_write(files / 'legacy', 'raw/data.csv')
    with pytest.raises(ValueError, match='read-only'):
        folders.guard_write(project, 'RAW/DATA.CSV')
    dummy = SimpleNamespace(_filesystem=lambda: SimpleNamespace(root=project))
    actor = Actor('human', 'tester')
    with pytest.raises(ValueError, match='read-only'):
        save_stream(dummy, 'raw/data.csv', BytesIO(b'bad'), actor=actor)
    with pytest.raises(ValueError, match='read-only'):
        create_folder(dummy, 'raw/new', actor=actor)


@pytest.mark.parametrize('unsafe', ['C:\\', r'\\server\share', r'D:\..\demo', r'D:\.ssh', r'D:\a:b',
                                    r'C:\Windows\System32', r'C:\Users\name', r'C:\Users\name\AppData\Local',
                                    r'D:\repo', r'D:\repo\files', r'D:\Repo\instance'])
def test_reject_unsafe_sources(unsafe):
    with pytest.raises(ValueError):
        host._validate(host._component_path(unsafe), Path('/mnt/d/repo'))


def test_drive_child_is_allowed_but_never_the_whole_drive():
    workspace = Path('/mnt/d/repo')
    for path in (r'D:\study', r'C:\研究 样本', r'D:\流感课题\茯苓'):
        host._validate(host._component_path(path), workspace)
    for source in ('/mnt/d', '/mnt/c/Users', '/mnt/other/study', '/mnt/d/Windows'):
        with pytest.raises(ValueError):
            host._validate(Path(source), workspace)


def test_file_tree_marks_only_linked_inputs_read_only(picker):
    client, _, files = picker
    project = files / host._project_name(Path('/mnt/d/study'))
    (project / 'raw' / 'sub').mkdir(parents=True)
    (project / 'raw' / 'sub' / 'data.csv').touch()
    (project / 'outputs').mkdir()
    (project / '.windows-input').touch()
    (files / 'legacy' / 'raw').mkdir(parents=True)

    def entries(path):
        response = client.get('/api/files/children', query_string={'path': path})
        assert response.status_code == 200
        return {row['name']: row for row in response.json['data']['files']}

    roots = entries('')
    assert roots[project.name]['windows_link']
    assert not roots['legacy'].get('windows_link')
    rows = entries(project.name)
    assert rows['raw']['read_only'] and rows['.windows-input']['read_only']
    assert not rows['outputs'].get('read_only')
    assert entries(project.name + '/raw')['sub']['read_only']
    assert entries(project.name + '/raw/sub')['data.csv']['read_only']
    assert not entries('legacy')['raw'].get('read_only')


def test_distinct_project_names_do_not_leak_parent_path():
    source = host._component_path(r'D:\private\研究 样本')
    name = host._project_name(source)
    assert 'private' not in name and '研究 样本' in name
    assert host._project_name(host._component_path(r'd:\private\研究 样本')) == name
    assert host._project_name(host._component_path(r'D:\other\研究 样本')) != name
