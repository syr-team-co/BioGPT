"""Opt-in smoke test against the running durable worker, using disposable fixtures.

Run inside backend: python scripts/check_file_change_runtime.py
No analysis data, existing task cards, or Specialist containers are modified.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.services.files import project_chat_file_service as files


def wait(project, identity):
    for _ in range(60):
        row = files.operation_receipt(project, 'project', identity)
        if row['status'] not in {'queued', 'running'}:
            assert row['status'] == 'succeeded', files._public(row)
            return row
        time.sleep(0.5)
    raise RuntimeError('Runtime did not finish within 30s; fixture retained for diagnosis')


def main():
    base = Path('/app/tmp')
    base.mkdir(exist_ok=True)
    # Keep fixture on failure, never recursively remove a computed application path.
    root = Path(tempfile.mkdtemp(prefix='file-change-smoke-', dir=base)).resolve()
    assert root.parent == base.resolve() and root.name.startswith('file-change-smoke-')
    for name in ('source', 'destination'):
        folder = root / 'outputs' / name
        folder.mkdir(parents=True)
        (folder / 'report.md').write_text(name)
    project = str(root)
    planned = files.project_files(project, scope_key='project', specialist_instance_id='smoke-test',
        operation='merge', path='outputs/source', destination='outputs/destination')
    approved = files.decide(project, 'project', planned['operation_id'], approve=True)
    assert approved['status'] == 'queued', approved
    done = wait(project, planned['operation_id'])
    assert not (root / 'outputs/source/report.md').exists()
    assert (root / 'outputs/destination/report.md').read_text() == 'destination'
    assert (root / 'outputs/destination/report__from_source_1.md').read_text() == 'source'
    undo = files.project_files(project, scope_key='project', specialist_instance_id='smoke-test',
        operation='undo', operation_id=done['operation_id'])
    files.decide(project, 'project', undo['operation_id'], approve=True)
    restored = wait(project, undo['operation_id'])
    assert (root / 'outputs/source/report.md').read_text() == 'source'
    folder = root / 'outputs/delete-test'
    (folder / 'empty/nested').mkdir(parents=True)
    (folder / 'result.txt').write_text('recover me')
    trash = files.project_files(project, scope_key='project', specialist_instance_id='smoke-test',
        operation='trash', path='outputs/delete-test')
    assert folder.exists() and trash['remove_directory']
    files.decide(project, 'project', trash['operation_id'], approve=True)
    trashed = wait(project, trash['operation_id'])
    assert not folder.exists()
    recover = files.project_files(project, scope_key='project', specialist_instance_id='smoke-test',
        operation='undo', operation_id=trash['operation_id'])
    files.decide(project, 'project', recover['operation_id'], approve=True)
    recovered = wait(project, recover['operation_id'])
    assert (folder / 'result.txt').read_text() == 'recover me' and (folder / 'empty/nested').is_dir()
    print(json.dumps({'ok': True, 'fixture': project, 'merge': done['status'], 'undo': restored['status'],
                      'directory_trash': trashed['status'], 'directory_restore': recovered['status'],
                      'runtime_task_id': done['runtime_task_id'], 'real_project_untouched': True}))


if __name__ == '__main__':
    main()
