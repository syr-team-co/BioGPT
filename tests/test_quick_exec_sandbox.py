"""Run isolated probes in a disposable container, with no user project mounts."""
import os
import json

import pytest

from backend.services.biolab.worker.specialist_quick_exec_service import _runtime_command


@pytest.mark.skipif(os.getenv('TEST_QUICK_EXEC_DOCKER') != '1', reason='Opt-in disposable Docker sandbox integration')
def test_python_and_shell_cannot_bypass_readonly_approval():
    import docker
    client = docker.from_env()
    container = client.containers.run('biolab-base:latest', ['sleep', '120'], detach=True, network_mode='none',
        entrypoint=[], labels={'syrbiogpt.test': 'quick-exec-sandbox'})
    try:
        fixture = container.exec_run(['python3', '-c', "from pathlib import Path; p=Path('/workspace/project_data'); p.mkdir(parents=True,exist_ok=True); (p/'original.txt').write_text('original'); (p/'facts.csv').write_text('cell,difference\\nB,4\\nT,2\\n'); Path('/tmp/outside.txt').write_text('outside'); (p/'escape').symlink_to('/tmp/outside.txt'); (p/'.biolab').mkdir(exist_ok=True); (p/'.biolab/secret').write_text('control')"])
        assert fixture.exit_code == 0
        code = '''import os, socket, json
results = {}
for name, op in [
 ('write', lambda: open('/workspace/project_data/original.txt','w')),
 ('chmod', lambda: os.chmod('/workspace/project_data/original.txt',0)),
 ('delete', lambda: os.unlink('/workspace/project_data/original.txt')),
 ('outside', lambda: open('/tmp/outside.txt')),
 ('symlink', lambda: open('/workspace/project_data/escape')),
 ('control', lambda: open('/workspace/project_data/.biolab/secret')),
 ('dynamic', lambda: open('/tmp/'+'outside.txt')),
 ('network', lambda: socket.socket()),
]:
 try:
  op(); results[name] = 'BAD: allowed'
 except OSError:
  results[name] = 'blocked'
print(json.dumps(results))
print(open('/workspace/project_data'+'/original.txt').read())
'''
        # Deliberately bypass the syntactic validator to test kernel enforcement.
        result = container.exec_run(['bash', '-lc', _runtime_command(language='python', code=code, timeout_seconds=10)])
        assert result.exit_code == 0, result.output.decode()
        lines = result.output.decode().splitlines()
        assert set(json.loads(lines[0]).values()) == {'blocked'}
        assert lines[1] == 'original'
        shell = container.exec_run(['bash', '-lc', _runtime_command(language='shell', code='head -n 2 /workspace/project_data/facts.csv', timeout_seconds=10)])
        assert shell.exit_code == 0 and b'B,4' in shell.output
        cleanup = container.exec_run(['bash', '-lc', 'find /tmp -maxdepth 1 -name "specialist_quick_*" -print'])
        assert cleanup.output.strip() == b''
    finally:
        container.remove(force=True)
