"""Task Studio: task access cost, links in writable folders, preview pruning, recovery after a backend
restart, compact polling, turn ownership, deletion and JSON errors.  No Docker and no model provider."""
import io
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from backend.routes import studio_routes
from backend.services.aichat import studio_runtime as runtime, studio_service as studio
from backend.services.files.image_view_service import MAX_RECENT_IMAGES, STUDIO_PREVIEW_PREFIX, append_visual_message
from backend.services.files.studio_files import StudioFiles, manifest


@pytest.fixture
def setup(tmp_path, monkeypatch):
    files = tmp_path / 'files'
    project = files / 'Example'
    (project / 'outputs/T001').mkdir(parents=True)
    import pymupdf
    doc = pymupdf.open()
    doc.new_page(width=320, height=240).insert_text((30, 40), 'Original figure')
    doc.save(project / 'outputs/T001/figure.pdf')
    doc.close()
    fs = StudioFiles(tmp_path / 'state', files)
    monkeypatch.setattr(studio, 'studio_files', fs)
    monkeypatch.setattr(studio_routes, 'studio_files', fs)
    monkeypatch.setattr(runtime, 'stop', lambda task: None)
    project_id = next(p['id'] for p in fs.projects() if p['name'] == 'Example')
    task = fs.create(project_id, 'Restyle', 'outputs/T001/figure.pdf')
    return fs, project, task


def dead_owner(row, status):
    row.update(status=status, owner_pid=2 ** 22 + 12345, owner_started_at=1.0)


# ------------------------------------------------------------------ task access does not list every project
def test_task_access_does_not_enumerate_projects(setup, monkeypatch):
    fs, _, task = setup

    def forbidden(*args, **kwargs):
        raise AssertionError('projects() must not run on task access')
    monkeypatch.setattr(fs, 'projects', forbidden)
    assert fs.get(task['id'])['id'] == task['id']
    assert studio.task_view(task['id'])['status'] == 'idle'
    fs.record_source(task['id'], 'outputs/T001/figure.pdf')
    studio.render_preview(fs.get(task['id']), '/workspace/project_data/outputs/T001/figure.pdf', 1)


def test_task_binding_still_detects_a_moved_project(setup):
    fs, project, task = setup
    project.rename(project.with_name('Renamed'))
    with pytest.raises(ValueError, match='binding changed'):
        fs.get(task['id'])


def test_project_list_is_cached_but_a_new_project_is_found(setup, tmp_path):
    fs, _, _ = setup
    listed = fs.projects()
    (tmp_path / 'files' / 'Second').mkdir()
    assert fs.projects() == listed                       # served from the short cache
    fresh = fs.projects(fresh=True)
    second = next(p for p in fresh if p['name'] == 'Second')
    fs._projects = (time.monotonic(), listed)            # the cache predates the new project
    assert fs.project(second['id'])['name'] == 'Second'   # a miss refreshes once
    with pytest.raises(ValueError):
        fs.project('missing')


# ------------------------------------------------------------------ links and special files in writable folders
def make_symlink(root, outside):
    (root / 'outputs/link.pdf').symlink_to(outside)
    return ['outputs/link.pdf']


def make_dir_symlink(root, outside):
    (root / 'outputs/linked_dir').symlink_to(outside.parent, target_is_directory=True)
    return ['outputs/linked_dir']


def make_hardlink(root, outside):
    (root / 'outputs/a.txt').write_text('x')
    os.link(root / 'outputs/a.txt', root / 'outputs/b.txt')
    return ['outputs/a.txt', 'outputs/b.txt']


def make_fifo(root, outside):
    os.mkfifo(root / 'outputs/pipe')
    return ['outputs/pipe']


@pytest.mark.parametrize('make', [make_symlink, make_dir_symlink, make_hardlink, make_fifo])
def test_links_and_special_files_do_not_break_the_task(setup, tmp_path, make):
    fs, _, task = setup
    root = Path(task['root'])
    outside = tmp_path / 'outside.txt'
    outside.write_text('secret')
    (root / 'outputs/kept.pdf').write_bytes(b'figure')
    fs.snapshot(task, 'clean')
    unsupported = make(root, outside)

    view = studio.task_view(task['id'])                       # used to raise ValueError (HTTP 400)
    assert sorted(view['unsupported_files']) == sorted(unsupported)
    assert [f['path'] for f in view['files']] == ['outputs/kept.pdf']

    entries = fs.snapshot(fs.get(task['id']), 'with_links')   # the start of every turn
    assert list(entries) == ['outputs/kept.pdf']
    assert sorted(p.name for p in (root / 'history/with_links/outputs').iterdir()) == ['kept.pdf']

    fs.restore(fs.get(task['id']), 'clean')                   # restore removes them, never their target
    assert sorted(p.name for p in (root / 'outputs').iterdir()) == ['kept.pdf']
    assert outside.read_text() == 'secret'
    assert studio.task_view(task['id'])['unsupported_files'] == []


def test_link_cannot_be_delivered_as_an_output(setup, tmp_path):
    fs, _, task = setup
    root = Path(task['root'])
    (root / 'outputs/link.pdf').symlink_to(tmp_path / 'elsewhere.pdf')
    registry, _ = studio.tools_for(task, None, None, before={}, outcome={})
    with pytest.raises(ValueError, match='Symbolic links'):
        registry['finish_edit']['handler'](None, {'status': 'completed', 'summary': 'x', 'outputs': ['outputs/link.pdf']})


# ------------------------------------------------------------------ previews in the model context
def test_studio_previews_are_bounded_like_workspace_previews(setup):
    _, _, task = setup
    registry, take_visual = studio.tools_for(task, None, None)
    registry['preview_figure']['handler'](None, {'path': '/workspace/project_data/outputs/T001/figure.pdf'})
    visual = take_visual()
    assert visual['content'][0]['text'].startswith(STUDIO_PREVIEW_PREFIX)
    assert visual['content'][1]['type'] == 'image_url'

    messages = [{'role': 'user', 'content': [{'type': 'text', 'text': 'my own upload'},
                                             {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}}]}]
    for _ in range(8):
        append_visual_message(messages, json.loads(json.dumps(visual)))
    with_image = [m for m in messages[1:] if any(p.get('type') == 'image_url' for p in m['content'])]
    assert len(with_image) == MAX_RECENT_IMAGES
    assert 'preview_figure again' in messages[1]['content'][-1]['text']
    assert any(p.get('type') == 'image_url' for p in messages[0]['content'])   # user attachments are untouched


def test_preview_rejects_a_non_image_and_a_bad_page(setup):
    fs, project, task = setup
    (project / 'outputs/T001/notes.txt').write_text('not a figure')
    with pytest.raises(ValueError, match='Preview supports'):
        studio.render_preview(fs.get(task['id']), '/workspace/project_data/outputs/T001/notes.txt', 1)
    with pytest.raises(ValueError, match='whole number'):
        studio.render_preview(fs.get(task['id']), '/workspace/project_data/outputs/T001/figure.pdf', None)


# ------------------------------------------------------------------ recovery after a backend restart
def test_restore_interrupted_by_a_restart_is_not_stuck(setup):
    fs, _, task = setup
    root = Path(task['root'])
    (root / 'outputs/edited.pdf').write_bytes(b'first')
    fs.snapshot(task, 'turn1')
    fs.mutate(task['id'], lambda row: (row['turns'].append({'id': 'turn1', 'status': 'completed', 'calls': [],
              'started_at': 1, 'snapshot': 'turn1', 'outcome': {'status': 'completed'}}), dead_owner(row, 'restoring')))
    view = studio.task_view(task['id'])
    assert view['status'] == 'interrupted' and 'restore the same turn again' in view['activity']
    assert view['turns'][-1]['status'] == 'completed'          # finished work is not relabelled
    (root / 'outputs/edited.pdf').write_bytes(b'second')
    assert studio.restore_turn(task['id'], 'turn1')['status'] == 'idle'
    assert (root / 'outputs/edited.pdf').read_bytes() == b'first'


def test_restore_in_this_process_is_left_alone(setup):
    fs, _, task = setup
    import psutil
    fs.mutate(task['id'], lambda row: row.update(status='restoring', owner_pid=os.getpid(),
                                                 owner_started_at=psutil.Process().create_time()))
    assert studio.task_view(task['id'])['status'] == 'restoring'


def test_save_interrupted_by_a_restart_keeps_the_finished_turn(setup):
    fs, _, task = setup

    def state(row):
        row['turns'].append({'id': 't1', 'status': 'completed', 'calls': [], 'started_at': 1,
                             'outcome': {'status': 'completed'}})
        dead_owner(row, 'saving_environment')
        row['status_before_save'] = 'completed'
    fs.mutate(task['id'], state)
    view = studio.task_view(task['id'])
    assert view['status'] == 'completed' and 'save did not complete' in view['activity']
    assert view['turns'][-1]['status'] == 'completed'
    assert 'status_before_save' not in fs.get(task['id'])


def test_running_turn_interrupted_by_a_restart_is_marked(setup):
    fs, _, task = setup
    fs.mutate(task['id'], lambda row: (row['turns'].append({'id': 't1', 'status': 'running', 'calls': [],
                                                           'started_at': 1}), dead_owner(row, 'running')))
    view = studio.task_view(task['id'])
    assert view['status'] == 'interrupted' and view['turns'][-1]['status'] == 'interrupted'


# ------------------------------------------------------------------ compact polling
def test_compact_view_trims_only_older_turns(setup):
    fs, _, task = setup

    def turns(row):
        for n in range(4):
            row['turns'].append({'id': f't{n}', 'status': 'answered', 'started_at': n, 'log': 'L' * 500,
                                 'outcome': {'status': 'answered'},
                                 'calls': [{'call_id': f'c{n}', 'tool': 'run_shell', 'args': {}, 'status': 'completed',
                                            'result': 'R' * 500}]})
    fs.mutate(task['id'], turns)
    compact = studio.task_view(task['id'], compact=True)['turns']
    assert [t.get('trimmed', False) for t in compact] == [True, True, False, False]
    assert 'log' not in compact[0] and 'result' not in compact[0]['calls'][0]
    assert compact[0]['calls'][0]['tool'] == 'run_shell'
    assert compact[-1]['log'] and compact[-1]['calls'][0]['result']
    full = studio.task_view(task['id'])['turns']
    assert all(t['log'] and t['calls'][0]['result'] for t in full)


# ------------------------------------------------------------------ a turn only finalises itself
def patch_loop(monkeypatch, run):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    from backend.services.shared import openai_client_service
    monkeypatch.setattr(runtime, 'start', lambda task: SimpleNamespace(attrs={'Image': 'image'}))
    monkeypatch.setattr(runtime, 'initialize', lambda *a: {'tools': {}})
    monkeypatch.setattr(studio.studio_environment, 'begin', lambda *a: {})
    monkeypatch.setattr(studio.studio_environment, 'finish', lambda *a: {'modified': False, 'verified': True})
    monkeypatch.setattr(openai_client_service, 'resolve_openai_route', lambda *a: {})
    monkeypatch.setattr(loop, '_select_transport_and_completer', lambda route: ('json', object()))
    monkeypatch.setattr(loop, '_run_loop', run)


def wait_idle(task_id):
    deadline = time.time() + 5
    while time.time() < deadline and task_id in studio._jobs:
        time.sleep(.02)
    assert task_id not in studio._jobs


def test_turn_changes_leave_out_previews(setup, monkeypatch):
    fs, _, task = setup
    root = Path(task['root'])

    def run(**kw):
        (root / 'outputs/edited.pdf').write_bytes(b'new figure')
        (root / 'previews/abc.png').write_bytes(b'png')
        return 'Done', [], False, 'json'
    patch_loop(monkeypatch, run)
    studio.start_turn(task['id'], 'Restyle')
    wait_idle(task['id'])
    assert fs.get(task['id'])['turns'][0]['changes'] == [{'path': 'outputs/edited.pdf', 'change': 'added'}]


def test_finishing_turn_does_not_overwrite_a_newer_turn(setup, monkeypatch):
    fs, _, task = setup
    waiting, release = threading.Event(), threading.Event()

    def run(**kw):
        waiting.set()
        release.wait(5)
        kw['on_tool_event']('completed', {'call_id': '1', 'tool': 'list_dir', 'args': {}, 'status': 'completed', 'result': 'x'})
        return 'Ready', [], False, 'json'
    patch_loop(monkeypatch, run)
    studio.start_turn(task['id'], 'first')
    assert waiting.wait(5)

    def newer(row):   # as after a recovery followed by a new message
        row['turns'].append({'id': 'newer', 'status': 'running', 'calls': [], 'started_at': time.time()})
        row.update(status='running', active_turn='newer')
    fs.mutate(task['id'], newer)
    release.set()
    wait_idle(task['id'])
    current = fs.get(task['id'])
    old, new = current['turns']
    assert new == {'id': 'newer', 'status': 'running', 'calls': [], 'started_at': new['started_at']}
    assert old['status'] == 'needs_attention' and old['calls'][0]['tool'] == 'list_dir'
    assert current['status'] == 'running' and current['active_turn'] == 'newer'


# ------------------------------------------------------------------ deletion
def test_delete_frees_runtime_keeps_files_and_never_reuses_a_number(setup, monkeypatch):
    fs, _, task = setup
    freed = []
    monkeypatch.setattr(runtime, 'discard', lambda t: freed.append(t['id']) or {'container_removed': True,
                                                                                'private_snapshots_removed': 2})
    second = fs.create(task['project_id'], 'Second', 'outputs/T001/figure.pdf')
    assert second['display_id'] == 'S002'
    (Path(second['root']) / 'outputs/edited.pdf').write_bytes(b'figure')
    result = studio.delete_task(second['id'])
    assert result['files_kept'] and result['container_removed'] and freed == [second['id']]
    assert (Path(second['root']) / 'outputs/edited.pdf').exists()
    with pytest.raises(KeyError):
        fs.get(second['id'])
    assert fs.create(task['project_id'], 'Third', 'outputs/T001/figure.pdf')['display_id'] == 'S003'


def test_delete_refuses_a_busy_task(setup, monkeypatch):
    fs, _, task = setup
    import psutil
    monkeypatch.setattr(runtime, 'discard', lambda t: pytest.fail('a busy task must not be discarded'))
    fs.mutate(task['id'], lambda row: row.update(status='saving_environment', owner_pid=os.getpid(),
                                                 owner_started_at=psutil.Process().create_time()))
    with pytest.raises(ValueError, match='Stop this Studio task'):
        studio.delete_task(task['id'])


# ------------------------------------------------------------------ API
def test_api_delete_compact_and_json_errors(setup, monkeypatch):
    fs, _, task = setup
    monkeypatch.setattr(runtime, 'discard', lambda t: {'container_removed': False, 'private_snapshots_removed': 0})
    app = Flask(__name__)
    app.register_blueprint(studio_routes.studio_bp)
    client = app.test_client()
    assert client.get(f'/api/studio/tasks/{task["id"]}?compact=1').get_json()['unsupported_files'] == []
    bad = client.post(f'/api/studio/tasks/{task["id"]}/preview', json={'path': '/workspace/project_data/outputs/T001/figure.pdf', 'page': 'x'})
    assert bad.status_code == 400 and 'whole number' in bad.get_json()['error']

    def boom(*args, **kwargs):
        raise TypeError('unexpected')
    monkeypatch.setattr(studio_routes.studio_service, 'stop_turn', boom)
    crashed = client.post(f'/api/studio/tasks/{task["id"]}/stop', json={})
    assert crashed.status_code == 500 and crashed.get_json()['error'].startswith('Studio request failed: TypeError')
    assert client.get('/api/studio/no-such-route').status_code == 404

    deleted = client.delete(f'/api/studio/tasks/{task["id"]}')
    assert deleted.status_code == 200 and deleted.get_json()['files_kept'] is True
    assert client.get(f'/api/studio/tasks/{task["id"]}').status_code == 404


def test_manifest_still_reports_ordinary_files(setup):
    _, _, task = setup
    root = Path(task['root'])
    (root / 'scripts/plot.py').write_text('print(1)')
    skipped = []
    assert list(manifest(root, skipped=skipped)) == ['scripts/plot.py'] and skipped == []
