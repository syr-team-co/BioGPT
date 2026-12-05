from types import SimpleNamespace
from backend.services.specialist import runtime_environment_service as environment


def test_verified_inventory_diff_and_tools_preserve_user_facts(tmp_path):
    before = {'packages': [{'package_name':'readr','package_type':'r','version':'2.1.4'}]}
    after = {'packages': [{'package_name':'readr','package_type':'r','version':'2.1.5'}],
             'Rscript':'/opt/conda/bin/Rscript','python':'/usr/bin/python3'}
    changes = environment.changed_packages(before, after)
    assert changes == [{'name':'readr','type':'r','before':'2.1.4','after':'2.1.5'}]
    path = tmp_path / 'TOOLS.md'
    path.write_text('# TOOLS.md\nUser fact: project mount is /workspace/project_data\n')
    environment.update_tools(path, after, changes)
    environment.update_tools(path, after, changes)
    text = path.read_text()
    assert text.count('## Verified current instance environment') == 1
    assert 'User fact: project mount' in text and 'readr = 2.1.5' in text
    assert environment.changed_packages(after, after) == []


def test_no_package_change_does_not_mark_environment_modified():
    ctx = SimpleNamespace(specialist_instance_id='not-resolved', project_path='not-accessed')
    snapshot = {'packages':[]}
    assert environment.record_change(ctx, snapshot, snapshot) == []


def test_container_idle_stop_does_not_delete_package_layer(monkeypatch):
    from backend.services.biolab.worker.container_runtime_service import ContainerManager
    calls = []
    container = SimpleNamespace(stop=lambda: calls.append('stop'), remove=lambda: calls.append('remove'))
    monkeypatch.setattr(ContainerManager, '_get_client', lambda: SimpleNamespace(
        containers=SimpleNamespace(get=lambda _: container)))
    assert ContainerManager.stop_specialist_container('spi_abcdef1234567890')
    assert calls == ['stop']


def test_partial_failed_install_is_recorded_in_tool_effects(monkeypatch):
    from contextlib import nullcontext
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    snapshots = iter([{'packages':[]}, {'packages':[{'package_name':'Seurat', 'package_type':'r', 'version':'5.5.1'}]}])
    changes = []
    monkeypatch.setattr(environment, 'package_lock', lambda ctx: nullcontext())
    monkeypatch.setattr(environment, 'inventory', lambda container: next(snapshots))
    def record(ctx, before, after):
        observed = environment.changed_packages(before, after)
        changes.extend(observed)
        return observed
    monkeypatch.setattr(environment, 'record_change', record)
    monkeypatch.setattr(environment, 'verify_r_changes', lambda *args: [])
    monkeypatch.setattr(loop, '_stream_shell', lambda *args: (1, 'another dependency failed'))
    ctx = loop._ToolContext(container=object(),worker_id=1,pidfile=None,on_output=lambda _:None,
                            specialist_instance_id='spi_abcdef1234567890')
    args = {'command':'install packages', 'environment_effect':'changed'}
    code, _ = loop._tool_run_shell(ctx, args)
    assert code == 1 and changes[0]['name'] == 'Seurat'
    assert loop._tool_effects_for_context(ctx,'run_shell',args,code)['environment_changed']
