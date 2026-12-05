"""Real observation locks must not block validated read-only file previews."""
import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import select
from test_file_result_routes import app_env
from test_mapcore_planning_adapters import live, store
from test_mapcore_file_watch import ready

from backend.routes import file_routes
from backend.services.files import managed_file_gateway as gateway, mapcore_watch as watch
from backend.services.files.mapcore_filesystem import FileLockBusy, ProjectFilesystem
from backend.services.mapcore import binding, schema as db
from backend.services.mapcore.store import MapCoreConflict


def inbox(bound):
    with bound.store.read_snapshot() as conn:
        return list(conn.execute(select(db.session_state).where(
            db.session_state.c.project_id == bound.project_id,
            db.session_state.c.scope == watch.SCOPE)).mappings())


def test_busy_observation_defers_read_but_strict_inspection_stays_strict(live):
    root, _ = live
    bound = binding.resolve(root)
    target = Path(root) / 'raw/input.csv'
    before = target.read_bytes()
    fs = bound.files()._filesystem()
    with fs.runner_lock('file_observation'):
        result = gateway.inspect_for_read(target)
        assert result == {'changes': [], 'deferred': ['raw/input.csv'], 'scanned': 0}
        with pytest.raises(FileLockBusy):
            gateway.inspect(target)
        rows = inbox(bound)
        assert len(rows) == 1 and rows[0]['payload']['paths'] == ['raw/input.csv']
        # The durable event is not acknowledged while the observer still holds its lock.
        with pytest.raises(FileLockBusy):
            ready(bound)
        assert inbox(bound)
    ready(bound)
    assert not inbox(bound)
    assert target.read_bytes() == before


def test_parallel_metadata_original_and_docx_reads_under_watcher_lock(live, app_env, monkeypatch, tmp_path):
    root, _ = live
    app, _ = app_env
    monkeypatch.setattr(file_routes, 'FILES_DIR', str(Path(root).parent))
    service = file_routes.file_result_service
    monkeypatch.setattr(service, 'get_file_bundle_by_path', lambda *a, **k: {})
    monkeypatch.setattr(service, 'ensure_artifact_for_path', lambda *a, **k: None)
    target = Path(root) / '图.png'
    original = b'\x89PNG\r\n\x1a\nsynthetic test image'
    target.write_bytes(original)
    document = Path(root) / 'paper.docx'
    document.write_bytes(b'test-docx')
    pdf = tmp_path / 'preview.pdf'
    pdf.write_bytes(b'%PDF-1.4 test')
    monkeypatch.setattr(service, '_ensure_docx_pdf_preview', lambda _: pdf)
    bound = binding.resolve(root)

    def get(kind):
        with app.test_client() as client:
            if kind == 'original':
                response = client.get('/file/files/project/图.png')
                assert response.data == original
            elif kind == 'docx':
                response = client.get('/api/files/docx-preview', query_string={'path': str(document)})
                assert response.data == pdf.read_bytes()
            else:
                response = client.get('/api/files/preview', query_string={'path': str(target)})
                assert response.json['data']['type'] == 'image', response.json
            assert response.status_code == 200
            response.close()
            return response.status_code

    # An actual separate flock owner, not a mocked permission error.
    with bound.files()._filesystem().runner_lock('file_observation'):
        with ThreadPoolExecutor(max_workers=3) as pool:
            assert list(pool.map(get, ['metadata', 'original', 'docx'] * 3)) == [200] * 9
        assert len(inbox(bound)) == 9
    ready(bound)
    assert not inbox(bound)
    assert target.read_bytes() == original


@pytest.mark.parametrize('relative', ['.biolab/mapcore/binding.json', 'raw/../raw/input.csv',
    'raw/.work/file.txt', 'raw/task_card.json', 'link.csv'])
def test_busy_read_never_bypasses_protected_paths_or_links(live, relative):
    root, _ = live
    bound = binding.resolve(root)
    (Path(root) / 'link.csv').symlink_to(Path(root) / 'raw/input.csv')
    with bound.files()._filesystem().runner_lock('file_observation'):
        with pytest.raises(ValueError):
            gateway.inspect_for_read(str(root) + '/' + relative)
    assert not inbox(bound)


@pytest.mark.parametrize('error', [PermissionError(errno.EACCES, 'Permission denied'),
    OSError(errno.EIO, 'I/O error'), BlockingIOError(errno.EAGAIN, 'Not a lock acquisition'),
    FileLockBusy('other_operation'), MapCoreConflict('Real conflict')])
def test_read_only_defers_typed_observer_acquisition_not_other_errors(live, monkeypatch, error):
    root, _ = live
    def fail(*a, **k):
        raise error
    monkeypatch.setattr(gateway, 'observe', fail)
    with pytest.raises(type(error)):
        gateway.inspect_for_read(Path(root) / 'raw/input.csv')
    assert not inbox(binding.resolve(root))


def test_errors_inside_lock_are_not_misclassified_as_lock_contention(live):
    root, _ = live
    with pytest.raises(BlockingIOError) as exc:
        with ProjectFilesystem(root).runner_lock('file_observation'):
            raise BlockingIOError(errno.EAGAIN, 'Body failed')
    assert not isinstance(exc.value, FileLockBusy)


def test_http_still_rejects_protected_symlink_and_real_conflict(live, app_env, monkeypatch):
    root, _ = live
    app, _ = app_env
    monkeypatch.setattr(file_routes, 'FILES_DIR', str(Path(root).parent))
    (Path(root) / 'link.csv').symlink_to(Path(root) / 'raw/input.csv')
    with app.test_client() as client:
        for path in ['.biolab/mapcore/binding.json', 'link.csv', 'raw/task_card.json']:
            assert client.get('/api/files/preview', query_string={'path': root + '/' + path}).status_code == 409
            assert client.get('/file/files/project/' + path).status_code == 403
        assert client.get('/file/files/project/../../outside.png').status_code == 403
        def fail(*a, **k):
            raise MapCoreConflict('Real conflict')
        monkeypatch.setattr(gateway, 'observe', fail)
        for url, args in [('/api/files/preview', {'path': root + '/raw/input.csv'}),
                          ('/file/files/project/raw/input.csv', {})]:
            response = client.get(url, query_string=args)
            assert response.status_code == 409
            assert b'Real conflict' in response.data
