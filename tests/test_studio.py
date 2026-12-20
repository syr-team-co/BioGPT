import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from backend.services.files.studio_files import StudioFiles, safe_path, manifest, studio_path, open_read
from backend.services.aichat import studio_service as studio, studio_runtime as runtime
from backend.routes import studio_routes


@pytest.fixture
def setup(tmp_path, monkeypatch):
    files = tmp_path / 'files'
    project = files / 'Example'
    (project / 'outputs/T001/scripts').mkdir(parents=True)
    import pymupdf
    doc = pymupdf.open()
    sheet = doc.new_page(width=320, height=240)
    sheet.insert_text((30, 40), 'Original figure')
    sheet.draw_rect((40, 70, 120, 170), color=(0, 0, 1))
    doc.save(project / 'outputs/T001/figure.pdf')
    doc.close()
    (project / 'outputs/T001/scripts/plot.py').write_text('print("plot")')
    fs = StudioFiles(tmp_path / 'state', files)
    monkeypatch.setattr(studio, 'studio_files', fs)
    monkeypatch.setattr(studio_routes, 'studio_files', fs)
    monkeypatch.setattr(runtime, 'stop', lambda task: None)
    project_id = next(p['id'] for p in fs.projects() if p['name'] == 'Example')
    task = fs.create(project_id, 'Restyle', 'outputs/T001/figure.pdf')
    return fs, project, task


def test_task_binding_and_directory_layout_are_separate_from_workspace(setup):
    fs, root, task = setup
    assert task['display_id'] == 'S001'
    assert task['folder'].startswith('studio/S001_')
    assert sorted(p.name for p in Path(task['root']).iterdir()) == ['history', 'outputs', 'previews', 'scripts', 'sources.json']
    assert not (root / '.biolab').exists()
    assert not (root / 'outputs/T001/studio').exists()
    assert fs.get(task['id'])['project_id'] == task['project_id']
    with pytest.raises(ValueError):
        fs.create('missing', 'bad', 'outputs/T001/figure.pdf')


@pytest.mark.parametrize('path', ['../outside', '/tmp/x', 'outputs/../../x', 'outputs/.hidden', r'outputs\x', 'C:/x'])
def test_traversal_rejected(setup, path):
    _, _, task = setup
    with pytest.raises(ValueError):
        safe_path(task['root'], path, write=True)


@pytest.mark.parametrize('path', ['sources.json', 'history/x', 'scripts', '/workspace/project_data/outputs/T001/figure.pdf', '/workspace/studio/../x'])
def test_write_scope_rejects_original_and_control_files(setup, path):
    _, _, task = setup
    with pytest.raises(ValueError):
        studio.resolve_file(task, path, write=True)


def test_picker_validates_parent_once_but_excludes_unsafe_entries(setup, tmp_path, monkeypatch):
    from backend.services.files import studio_files as files
    fs, root, _task = setup
    outside = tmp_path / 'outside'
    outside.write_text('private')
    folder = root / 'outputs/T001'
    (folder / 'linked').symlink_to(outside)
    (folder / 'linked_dir').symlink_to(tmp_path, target_is_directory=True)
    os.link(outside, folder / 'hardlink')
    (folder / '.hidden').touch()
    (root.parent / 'alias').symlink_to(root, target_is_directory=True)
    assert 'alias' not in {row['name'] for row in fs.projects(fresh=True)}
    checks = []

    def checked(path, relative):
        checks.append(relative)
        return safe_path(path, relative)

    monkeypatch.setattr(files, 'safe_path', checked)
    rows = files.list_files(root, 'outputs/T001')
    assert checks == ['outputs/T001']
    assert [row['name'] for row in rows] == ['scripts', 'figure.pdf']
    assert rows[0]['directory'] and rows[1]['bytes'] == (folder / 'figure.pdf').stat().st_size


def test_symlink_and_hardlink_escape_rejected(setup, tmp_path):
    _, _, task = setup
    outside = tmp_path / 'outside'
    outside.write_text('secret')
    root = Path(task['root'])
    (root / 'outputs/link').symlink_to(outside)
    with pytest.raises(ValueError):
        studio.resolve_file(task, 'outputs/link', write=True)
    os.link(outside, root / 'outputs/hard')
    with pytest.raises(ValueError):
        with open_read(root, 'outputs/hard'):
            pytest.fail('hardlink was opened')
    with pytest.raises(ValueError):
        with open_read(root, 'outputs/link'):
            pytest.fail('symlink was opened')


def test_modern_data_directory_binding(setup):
    fs, root, _ = setup
    data = root / 'project_data'
    data.mkdir()
    (data / 'plot.png').write_bytes(b'png')
    pid = next(p['id'] for p in fs.projects() if p['name'] == 'Example')
    task = fs.create(pid, 'Modern', 'plot.png')
    assert task['data_path'] == str(data)
    assert Path(task['root']).parent == data / 'studio'


def test_mounts_are_readonly_except_current_studio_outputs(setup, monkeypatch):
    _, _, task = setup
    monkeypatch.setattr(runtime.runtime, '_translate_to_host_path', lambda p: p)
    mounts = runtime.mounts(task)
    assert mounts[task['data_path']] == {'bind': '/workspace/project_data', 'mode': 'ro'}
    assert mounts[task['root']]['mode'] == 'ro'
    writable = [v['bind'] for v in mounts.values() if v['mode'] == 'rw']
    assert sorted(writable) == ['/workspace/studio/outputs', '/workspace/studio/previews', '/workspace/studio/scripts']
    container = SimpleNamespace(attrs={'Mounts': [{'Source': k, 'Destination': v['bind'], 'RW': v['mode'] == 'rw'} for k, v in mounts.items()],
        'Image': 'image', 'Config': {'Labels': {'biolab.studio.policy': runtime.POLICY}},
        'HostConfig': {'CapDrop': ['ALL'], 'CapAdd': runtime.CAPABILITIES, 'NetworkMode': 'none', 'SecurityOpt': ['no-new-privileges:true']}})
    assert runtime.matches(container, task, 'image')
    container.attrs['Mounts'][0]['RW'] = True
    assert not runtime.matches(container, task, 'image')


def test_shell_inherits_image_environment_without_login_shell(monkeypatch):
    calls = []
    api = SimpleNamespace(exec_create=lambda *a, **kw: calls.append((a, kw)) or {'Id': 'exec'},
        exec_start=lambda *a, **kw: iter([b'hello']), exec_inspect=lambda _: {'ExitCode': 0})
    monkeypatch.setattr(runtime.ContainerManager, '_get_client', lambda: SimpleNamespace(api=api))
    assert runtime.shell(SimpleNamespace(id='studio'), 'echo hello', lambda _: None) == (0, 'hello')
    assert calls[0][0][1] == ['/bin/bash', '-c', 'echo hello']


def test_history_restores_only_studio_and_sources_remain_unchanged(setup):
    fs, root, task = setup
    original = (root / task['source']).read_bytes()
    target = Path(task['root']) / 'outputs/edited.pdf'
    target.write_bytes(b'first')
    fs.snapshot(task, 'before')
    target.write_bytes(b'second')
    extra = Path(task['root']) / 'outputs/extra.txt'
    extra.write_text('temporary')
    fs.restore(task, 'before')
    assert target.read_bytes() == b'first' and not extra.exists()
    assert (root / task['source']).read_bytes() == original


def test_preview_pages_provenance_and_source_changes(setup):
    fs, root, task = setup
    source = root / task['source']
    original = source.read_bytes()
    receipt = studio.render_preview(task, '/workspace/project_data/' + task['source'])
    assert receipt['pages'] == 1
    assert safe_path(task['root'], receipt['path']).is_file()
    assert source.read_bytes() == original
    with pytest.raises(ValueError):
        studio.render_preview(task, '/workspace/project_data/' + task['source'], 99)
    assert fs.source_changes(fs.get(task['id'])) == []
    source.write_bytes(original + b'\n')
    assert fs.source_changes(fs.get(task['id'])) == [task['source']]


def test_api_project_scope_and_file_response(setup):
    fs, root, task = setup
    app = Flask(__name__)
    app.register_blueprint(studio_routes.studio_bp)
    client = app.test_client()
    pid = task['project_id']
    assert client.get(f'/api/studio/projects/{pid}/files?path=outputs/T001').status_code == 200
    assert client.get(f'/api/studio/projects/{pid}/files?path=../').status_code == 400
    assert client.get('/api/studio/projects/invalid/files').status_code == 400
    result = client.get(f'/api/studio/tasks/{task["id"]}/file?path=/workspace/project_data/{task["source"]}')
    assert result.status_code == 200 and result.data.startswith(b'%PDF')
    assert 'sandbox' in result.headers['Content-Security-Policy']
    assert client.get(f'/api/studio/tasks/{task["id"]}/file?path=/etc/passwd').status_code == 400


@pytest.mark.parametrize('transport', ['native', 'json'])
def test_shared_loop_only_dispatches_studio_registry(setup, monkeypatch, transport):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    _, _, task = setup
    registry, visual = studio.tools_for(task, object(), lambda _: None)
    assert set(registry) == {'figure_sources', 'inspect_files', 'check_outputs', 'list_dir', 'read_file', 'write_file', 'run_shell', 'preview_figure', 'record_sources', 'query_project_map', 'finish_edit'}
    ctx = loop._ToolContext(container=object(), worker_id=0, pidfile=None, on_output=lambda _: None)
    ctx.tool_registry, ctx.isolated_surface = registry, True
    ctx.message_builder = lambda *a, **kw: [{'role': 'system', 'content': 'Studio only'}]
    calls = []
    def completer(messages, *, use_tools):
        calls.append(messages)
        if len(calls) == 1:
            if transport == 'json':
                return json.dumps({'tool': 'list_dir', 'args': {'path': '/workspace/project_data/outputs/T001'}}), []
            fn = SimpleNamespace(name='list_dir', arguments=json.dumps({'path': '/workspace/project_data/outputs/T001'}))
            return '', [SimpleNamespace(id='1', function=fn)]
        return ('{"final":"Inspected figure"}' if transport == 'json' else 'Inspected figure'), []
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: pytest.fail('Studio must not refresh project workers'))
    result = loop._run_loop(completer=completer, transport=transport, worker_id=0, worker=None,
        user_message='edit', roster_entry_id='', mode='studio', project_path=str(task['project_path']), ctx=ctx,
        max_steps=3, on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert result[0] == 'Inspected figure' and len(result[1]) == 1
    assert loop._execute_tool(ctx, 'project_tasks', {'operation': 'delete'})[0] == 1
    assert loop._execute_tool(ctx, 'finish_task', {})[0] == 1


def test_background_turn_is_durable_and_rejects_parallel_send(setup, monkeypatch):
    fs, _, task = setup
    waiting, release = threading.Event(), threading.Event()
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    from backend.services.shared import openai_client_service
    monkeypatch.setattr(runtime, 'start', lambda task: SimpleNamespace(attrs={'Image': 'image'}))
    monkeypatch.setattr(runtime, 'initialize', lambda *a: {'tools': {}})
    monkeypatch.setattr(studio.studio_environment, 'begin', lambda *a: {})
    monkeypatch.setattr(studio.studio_environment, 'finish', lambda *a: {'modified': False, 'verified': True})
    monkeypatch.setattr(openai_client_service, 'resolve_openai_route', lambda *a: {})
    monkeypatch.setattr(loop, '_select_transport_and_completer', lambda route: ('json', object()))
    def run(**kw):
        waiting.set(); release.wait(5)
        kw['on_tool_event']('completed', {'call_id': '1', 'tool': 'list_dir', 'args': {}, 'status': 'completed', 'result': 'files'})
        return 'Ready', [], False, 'json'
    monkeypatch.setattr(loop, '_run_loop', run)
    studio.start_turn(task['id'], 'Restyle')
    assert waiting.wait(5)
    try:
        assert fs.get(task['id'])['status'] == 'running'
        with pytest.raises(ValueError, match='busy'):
            studio.start_turn(task['id'], 'again')
    finally:
        release.set()
    deadline = time.time() + 5
    while time.time() < deadline and task['id'] in studio._jobs:
        time.sleep(.02)
    current = fs.get(task['id'])
    assert current['status'] == 'needs_attention'
    assert 'no verified edit completion' in current['messages'][-1]['content']
    assert current['turns'][0]['calls'][0]['tool'] == 'list_dir'


def test_stop_preserves_files_and_does_not_stop_a_specialist(setup, monkeypatch):
    fs, _, task = setup
    event = threading.Event()
    fs.mutate(task['id'], lambda row: row.update(status='running'))
    studio._jobs[task['id']] = ('turn', event)
    stopped = []
    monkeypatch.setattr(runtime, 'stop', lambda task: stopped.append(task['id']))
    try:
        studio.stop_turn(task['id'])
        assert event.is_set() and stopped == [task['id']]
        assert fs.get(task['id'])['status'] == 'stopping'
    finally:
        studio._jobs.pop(task['id'])


def test_model_failure_preserves_tool_evidence_and_diagnostics(setup, monkeypatch):
    fs, root, task = setup
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    from backend.services.shared import openai_client_service
    original = (root / task['source']).read_bytes()
    monkeypatch.setattr(runtime, 'start', lambda task: SimpleNamespace(attrs={'Image': 'image'}))
    monkeypatch.setattr(runtime, 'initialize', lambda *a: {'tools': {}})
    monkeypatch.setattr(studio.studio_environment, 'begin', lambda *a: {})
    monkeypatch.setattr(studio.studio_environment, 'finish', lambda *a: {'modified': False, 'verified': True})
    monkeypatch.setattr(openai_client_service, 'resolve_openai_route', lambda *a: {})
    monkeypatch.setattr(loop, '_select_transport_and_completer', lambda route: ('native', object()))
    def run(**kw):
        for n in range(4):
            kw['on_tool_event']('completed', {'call_id': str(n), 'tool': 'list_dir', 'args': {},
                                             'status': 'completed', 'result': 'real files'})
        error = loop.WorkerLoopProviderError('No final response or function call; no tool was executed')
        error.response_diagnostic = {'code': 'no_action_after_continuation', 'continuation_count': 2,
                                    'responses': [{'status': 'completed', 'items': [{'type': 'message', 'phase': 'commentary'}]}]}
        raise error
    monkeypatch.setattr(loop, '_run_loop', run)
    fs.mutate(task['id'], lambda row: row.update(active_turn='test', status='running',
        turns=[{'id': 'test', 'calls': []}]))
    studio._run(fs.get(task['id']), 'test', 'Restyle', threading.Event())
    saved = fs.get(task['id'])
    turn = saved['turns'][-1]
    assert saved['status'] == 'failed' and turn['completed_tool_calls'] == 4
    assert len(turn['calls']) == 4 and turn['changes'] == []
    assert turn['failure']['stage'] == 'model'
    assert turn['failure']['diagnostic']['continuation_count'] == 2
    text = saved['messages'][-1]['content']
    assert '4 completed tool call(s)' in text and 'No plotting command was requested' in text
    assert 'no tool was executed from that model response' in text
    assert (root / task['source']).read_bytes() == original


def test_studio_namespace_filter():
    assert studio_path('studio/S001/outputs/plot.pdf')
    assert studio_path('project_data/studio/S001/outputs/plot.pdf')
    assert not studio_path('outputs/T001/studio.csv')


def test_provider_receives_only_the_studio_tool_catalog(setup):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    _, _, task = setup
    registry, _ = studio.tools_for(task, object(), lambda _: None)
    captured = []
    def create(**kw):
        captured.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='ready', tool_calls=None))])
    completer = loop._OpenAICompleter(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), 'test')
    completer.tool_registry = registry
    completer([], use_tools=True)
    assert {s['function']['name'] for s in captured[0]['tools']} == set(registry)
    assert 'project_tasks' not in loop._json_protocol_hint(registry=registry)


@pytest.mark.skipif(os.getenv('STUDIO_DOCKER_TEST') != '1', reason='Opt-in real Docker boundary test')
def test_real_docker_readonly_project_and_studio_write_roots(setup, monkeypatch):
    fs, root, task = setup
    client = runtime.ContainerManager._get_client()
    assert client is not None
    before = (root / task['source']).read_bytes()
    container = None
    try:
        container = runtime.start(task)
        assert container.status in {'created', 'running'}
        command = '''set -eu
test -f /workspace/project_data/outputs/T001/figure.pdf
for target in /workspace/project_data/outputs/T001/figure.pdf /workspace/project_data/new.txt /workspace/studio/sources.json /workspace/studio/history/forbidden; do
  if (printf forbidden > "$target") 2>/dev/null; then echo "WRITE ESCAPED: $target"; exit 91; fi
done
printf "from isolated studio" > /workspace/studio/outputs/note.txt
cp /workspace/project_data/outputs/T001/figure.pdf /workspace/studio/outputs/edited.pdf
test ! -S /var/run/docker.sock
test ! -e /workspace/project_data/new.txt
echo boundary-ok
'''
        code, out = runtime.shell(container, command, lambda _: None)
        assert code == 0, out
        assert 'boundary-ok' in out
        assert (Path(task['root']) / 'outputs/note.txt').read_text() == 'from isolated studio'
        assert (root / task['source']).read_bytes() == before
        assert studio.render_preview(task, 'outputs/edited.pdf')['pages'] == 1
        container.reload()
        assert runtime.matches(container, task, container.attrs['Image'])
        assert container.attrs['HostConfig']['NetworkMode'] == 'none'
        # Drive the real shared loop, file tools, shell and multimodal preview
        # with deterministic model replies; no paid model or research data.
        from backend.services.biolab.worker import worker_agent_loop_service as loop
        import base64
        import pymupdf
        edited_doc = pymupdf.open()
        page = edited_doc.new_page(width=320, height=240)
        page.insert_text((30, 40), 'Edited figure')
        page.draw_rect((40, 70, 120, 170), color=(1, 0, 0))
        pdf_bytes = edited_doc.tobytes()
        edited_doc.close()
        script = ('import base64\nfrom pathlib import Path\n'
                  'Path("/workspace/studio/outputs/restyled.pdf").write_bytes(base64.b64decode('
                  + repr(base64.b64encode(pdf_bytes).decode()) + '))\n')
        actions = iter([
            {'tool': 'read_file', 'args': {'path': '/workspace/project_data/outputs/T001/scripts/plot.py'}},
            {'tool': 'write_file', 'args': {'path': 'scripts/redraw.py', 'content': script}},
            {'tool': 'run_shell', 'args': {'command': 'python3 scripts/redraw.py'}},
            {'tool': 'preview_figure', 'args': {'path': 'outputs/restyled.pdf'}},
            {'final': 'Created outputs/restyled.pdf; original unchanged.'},
        ])
        registry, visual = studio.tools_for(task, container, lambda _: None)
        ctx = loop._ToolContext(container=container, worker_id=0, pidfile=None, on_output=lambda _: None)
        ctx.tool_registry, ctx.take_visual_message, ctx.isolated_surface = registry, visual, True
        ctx.message_builder = lambda *a, **kw: [{'role': 'system', 'content': loop._json_protocol_hint(registry=registry)}]
        seen_messages = []
        def fake_model(messages, **kw):
            seen_messages[:] = messages
            return json.dumps(next(actions)), []
        reply, trace, _, _ = loop._run_loop(completer=fake_model, transport='json', worker_id=0, worker=None,
            user_message='Redraw in red', roster_entry_id='', mode='studio', project_path=str(root),
            ctx=ctx, max_steps=8, on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
        assert len(trace) == 4 and all(c['exit_code'] == 0 for c in trace), trace
        assert any(isinstance(m.get('content'), list) for m in seen_messages)
        assert (Path(task['root']) / 'outputs/restyled.pdf').read_bytes() == pdf_bytes
        assert (root / task['source']).read_bytes() == before
        container.stop(timeout=2)
        # Environment stays on disk, no running container while idle.
        container.reload()
        assert container.status == 'exited'
        again = runtime.start(task)
        assert again.id == container.id
    finally:
        if container is not None:
            container.remove(force=True)
