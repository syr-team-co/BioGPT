import json
import os
import shutil
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_studio import setup
from backend.services.aichat import studio_service as studio, studio_runtime as runtime
from backend.services.aichat import studio_environment as environment, studio_egress as egress
from backend.services.files.studio_files import manifest


@pytest.mark.parametrize('prefix', ['', 'project_data/', '/workspace/project_data/'])
def test_record_sources_accepts_original_relative_and_absolute_paths(setup, prefix):
    fs, root, task = setup
    registry, _ = studio.tools_for(task, object(), lambda _: None)
    code, _ = registry['record_sources']['handler'](None, {'paths': [prefix + 'outputs/T001/scripts/plot.py']})
    assert code == 0
    assert 'outputs/T001/scripts/plot.py' in [s['path'] for s in fs.get(task['id'])['sources']]


@pytest.mark.parametrize('path', ['../x', '/etc/passwd', '/workspace/studio/outputs/a.png', 'studio/S002/outputs/x', 'project_data/../x'])
def test_record_sources_cannot_cross_namespace(setup, path):
    _, _, task = setup
    registry, _ = studio.tools_for(task, object(), lambda _: None)
    with pytest.raises(ValueError):
        registry['record_sources']['handler'](None, {'paths': [path]})


def test_finish_requires_changed_figures_and_current_preview(setup):
    _, root, task = setup
    before, outcome = manifest(task['root']), {}
    registry, _ = studio.tools_for(task, object(), lambda _: None, before=before, outcome=outcome)
    finish = registry['finish_edit']['handler']
    with pytest.raises(ValueError, match='No output'):
        finish(None, {'status': 'completed', 'summary': 'Done'})
    target = Path(task['root']) / 'outputs/edit.pdf'
    shutil.copyfile(root / task['source'], target)
    args = {'status': 'completed', 'summary': 'Restyled', 'outputs': ['outputs/edit.pdf']}
    with pytest.raises(ValueError, match='preview_figure'):
        finish(None, args)
    registry['preview_figure']['handler'](None, {'path': 'outputs/edit.pdf'})
    assert finish(None, args)[0] == 0 and outcome['status'] == 'completed'
    target.write_bytes(target.read_bytes() + b'\n')
    with pytest.raises(ValueError, match='preview_figure'):
        finish(None, args)
    assert finish(None, {'status': 'blocked', 'summary': 'Missing package'})[0] == 0
    assert outcome['status'] == 'blocked' and outcome['outputs'] == []


@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.1', '172.17.0.1', '192.168.1.1', '169.254.169.254', '::1', '::ffff:127.0.0.1', '0.0.0.0', '224.0.0.1'])
def test_package_proxy_denies_private_addresses(monkeypatch, address):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 443))])
    with pytest.raises(ValueError):
        egress.public_address('example.test', 443)


def test_package_proxy_pins_ip_and_rejects_mixed_resolution(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 443))])
    assert egress.public_address('example.test', 443) == '1.1.1.1'
    with pytest.raises(ValueError):
        egress.public_address('example.test', 5000)
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(2, 1, 6, '', ('1.1.1.1', 443)), (2, 1, 6, '', ('127.0.0.1', 443))])
    with pytest.raises(ValueError):
        egress.public_address('example.test', 443)


def test_environment_ledger_detects_add_remove_and_verifies_load(setup, monkeypatch):
    _, _, task = setup
    baseline = {'packages': [{'package_type': 'r', 'package_name': 'old', 'version': '1'}]}
    current = {'packages': [{'package_type': 'r', 'package_name': 'new', 'version': '2'}], 'Rscript': '/own/bin/Rscript'}
    monkeypatch.setattr(runtime, 'inventory', lambda _: baseline)
    environment.begin(task, object(), {'tools': {'Rscript': '/own/bin/Rscript'}})
    monkeypatch.setattr(runtime, 'inventory', lambda _: current)
    seen = []
    monkeypatch.setattr(runtime, 'verify_packages', lambda c, changes, facts: seen.extend(changes) or [])
    report = environment.finish(task, object(), baseline)
    assert report['modified'] and report['verified'] and len(seen) == 2
    assert {p['name'] for p in report['changes']} == {'old', 'new'}


def test_snapshot_backs_up_before_overwrite_and_never_replaces_stale_source(setup, monkeypatch):
    _, _, task = setup
    task.update(image='robin:v2', source_image_id='old-id', environment={'verified': True})
    environment.write(task, {'current': {'packages': []}})
    events = []
    old = SimpleNamespace(id='old-id', attrs={'Config': {'Env': ['PATH=/own/bin'], 'Cmd': ['sleep', 'infinity']}},
                          tag=lambda ref: events.append(('backup', ref)) or True)
    new = SimpleNamespace(id='new-id', tag=lambda ref: events.append(('tag', ref)) or True)
    container = SimpleNamespace(status='exited', attrs={'Config': {'Labels': {'biolab.studio.task': task['id']}}},
        reload=lambda: None, commit=lambda **kw: events.append(('commit', kw)) or new)
    client = SimpleNamespace(images=SimpleNamespace(get=lambda _: old), containers=SimpleNamespace(get=lambda _: container))
    monkeypatch.setattr(runtime.ContainerManager, '_get_client', lambda: client)
    receipt = environment.save(task, 'overwrite', expected_source_id='old-id')
    assert [e[0] for e in events] == ['commit', 'backup', 'tag']
    assert receipt['backup_image'] and receipt['image'] == 'robin:v2'
    assert events[0][1]['conf']['Env'] == ['PATH=/own/bin']
    events.clear()
    with pytest.raises(ValueError, match='source image changed'):
        environment.save(task, 'overwrite', expected_source_id='stale-id')
    assert events == []


def test_legacy_chat_completion_is_not_verified_edit_completion(setup):
    fs, _, task = setup
    fs.mutate(task['id'], lambda row: row.update(status='completed', turns=[{'status': 'completed'}]))
    assert studio.task_view(task['id'])['status'] == 'needs_attention'
    assert studio.task_view(task['id'])['turns'][0]['status'] == 'needs_attention'
    # Presentation compatibility does not rewrite original evidence.
    assert fs.get(task['id'])['status'] == 'completed'
    fs.mutate(task['id'], lambda row: row['turns'][0].update(outcome={'status': 'completed'}))
    assert studio.task_view(task['id'])['status'] == 'completed'


def test_save_has_current_process_ownership_and_restores_status(setup, monkeypatch):
    fs, _, task = setup
    import psutil
    fs.mutate(task['id'], lambda row: row.update(status='needs_attention', owner_pid=-1, owner_started_at=0))
    def save(current, mode, **kwargs):
        assert current['owner_pid'] == os.getpid()
        assert current['owner_started_at'] == psutil.Process().create_time()
        assert studio.task_view(task['id'])['status'] == 'saving_environment'
        return {'image_id': 'new', 'image': 'test:v1'}
    monkeypatch.setattr(environment, 'save', save)
    studio.save_environment(task['id'], 'save_as')
    assert fs.get(task['id'])['status'] == 'needs_attention'


def test_save_endpoint_requires_explicit_overwrite_confirmation(setup, monkeypatch):
    from flask import Flask
    from backend.routes.studio_routes import studio_bp
    app = Flask(__name__)
    app.register_blueprint(studio_bp)
    saved = []
    monkeypatch.setattr(studio, 'save_environment', lambda *args: saved.append(args) or {'image': 'new:v1'})
    with app.test_client() as client:
        url = '/api/studio/tasks/test/environment/save'
        assert client.post(url, json={'mode': 'overwrite'}).status_code == 400
        assert saved == []
        assert client.post(url, json={'mode': 'overwrite', 'confirmed': True, 'expected_source_id': 'old'}).status_code == 200
        assert saved == [('test', 'overwrite', 'old')]


@pytest.mark.skipif(not os.getenv('STUDIO_R_IMAGE'), reason='Opt-in real Specialist R image')
def test_real_robin_environment_install_draw_snapshot_isolation(setup, monkeypatch):
    fs, root, task = setup
    client = runtime.ContainerManager._get_client()
    real_ref = os.environ['STUDIO_R_IMAGE']
    source_image = client.images.get(real_ref)
    source_id = source_image.id
    task['image'] = 'biolab_studio_test_source_' + task['id'] + ':base'
    source_image.tag(task['image'])
    before = (root / task['source']).read_bytes()
    container, images = None, [task['image']]
    try:
        container = runtime.start(task)
        facts = runtime.initialize(task, container)
        assert facts['tools']['Rscript'].endswith('/Rscript')
        baseline = environment.begin(task, container, facts)
        command = '''set -eu
command -v Rscript
Rscript --vanilla -e 'library(Seurat); library(ggplot2); cat(as.character(packageVersion("Seurat")), "\\n")'
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libfontconfig1-dev libfreetype-dev libpng-dev pkg-config
for target in /workspace/project_data/outputs/T001/figure.pdf /workspace/project_data/new.txt /workspace/studio/sources.json; do
  if (printf forbidden > "$target") 2>/dev/null; then exit 91; fi
done
python3 - <<'PY'
import urllib.request, urllib.error
for url in ('http://127.0.0.1:5000/api/healthz', 'http://169.254.169.254/latest/meta-data/'):
    try: urllib.request.urlopen(url, timeout=10); raise AssertionError('Private destination was allowed')
    except urllib.error.HTTPError as exc: assert exc.code == 403
PY
Rscript --vanilla - <<'RS'
if (!requireNamespace("ggforce", quietly=TRUE)) install.packages("ggforce", repos="https://cloud.r-project.org", Ncpus=2)
stopifnot(requireNamespace("ggforce", quietly=TRUE))
library(ggplot2)
p <- ggplot(mtcars, aes(wt, mpg, colour=factor(cyl))) + geom_point() + ggforce::geom_mark_hull(aes(fill=factor(cyl)), alpha=.1) + theme_void()
ggsave('/workspace/studio/outputs/r-environment-test.pdf', p, width=6, height=4)
RS
'''
        code, out = runtime.shell(container, command, lambda s: print(s, end='', flush=True))
        assert code == 0, out
        report = environment.finish(task, container, baseline)
        task['environment'] = report
        assert report['verified']
        outcome = {}
        registry, _ = studio.tools_for(task, container, lambda _: None, before={}, outcome=outcome)
        registry['preview_figure']['handler'](None, {'path': 'outputs/r-environment-test.pdf'})
        registry['finish_edit']['handler'](None, {'status': 'completed', 'summary': 'Synthetic plotting test', 'outputs': ['outputs/r-environment-test.pdf']})
        assert outcome['status'] == 'completed'
        container.stop(timeout=2)
        receipt = environment.save(task, 'save_as')
        images.append(receipt['image'])
        assert client.images.get(task['image']).id == source_id
        assert (root / task['source']).read_bytes() == before
        assert not (root / 'new.txt').exists()
        image = client.images.get(receipt['image'])
        assert not any('18743' in entry for entry in image.attrs['Config']['Env'])
        result = client.containers.run(image.id, ['--vanilla', '-e', 'stopifnot(requireNamespace("ggforce",quietly=TRUE)); cat("snapshot-package-ok")'],
            entrypoint=facts['tools']['Rscript'], network_mode='none', remove=True)
        assert b'snapshot-package-ok' in result
        overwrite = environment.save(task, 'overwrite', expected_source_id=source_id)
        images += [overwrite['snapshot_image'], overwrite['backup_image']]
        assert client.images.get(task['image']).id == overwrite['image_id']
        assert client.images.get(overwrite['backup_image']).id == source_id
        assert client.images.get(real_ref).id == source_id
        result = client.containers.run(overwrite['image_id'], ['-c',
            'test ! -e /workspace/studio/outputs/r-environment-test.pdf && test ! -e /workspace/project_data/outputs/T001/figure.pdf'],
            entrypoint='/bin/sh', network_mode='none', remove=True)
    finally:
        server = runtime._egress.pop(task['id'], None)
        if server:
            server.shutdown(); server.server_close()
        if container:
            container.remove(force=True)
        for image in images:
            client.images.remove(image)
