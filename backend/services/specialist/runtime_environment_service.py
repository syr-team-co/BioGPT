"""Verified instance environment facts, not inferred from an LLM's prose.

Package-changing tools alone trigger inventory comparisons. Ordinary reads and
chat do not scan packages. TOOLS.md is a compact human/model view of the same
verified ledger; the image/profile is never promoted automatically.
"""
import json
import shlex
from pathlib import Path
from contextlib import contextmanager
import time
import uuid


@contextmanager
def package_lock(ctx):
    # Different Task Agents share one environment; serialize declared package
    # changes across backend/runner processes without blocking ordinary tools.
    import fcntl
    from backend.services.specialist.specialist_system_service import specialist_system
    instance = specialist_system.instances.get_instance(project_path=ctx.project_path, instance_id=ctx.specialist_instance_id)
    if not instance:
        raise ValueError('Specialist environment is unavailable')
    directory = Path(instance.workspace_path) / '.specialist'
    directory.mkdir(exist_ok=True)
    with (directory / 'environment-operation.lock').open('a') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if ctx.should_stop() or ctx.should_pause():
                    raise InterruptedError('Environment operation interrupted before installation')
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


PREPARE = r'''
import os, shutil, subprocess
from pathlib import Path
for name in ('.learnings', '.cache'):
    (Path('/workspace') / name).mkdir(exist_ok=True)
r = shutil.which('R') or next((p for p in ('/opt/conda/bin/R', '/usr/bin/R') if os.access(p, os.X_OK)), None)
if r:
    target = Path.home() / '.R' / 'Makevars'
    # Respect user-maintained compiler configuration.
    if not target.exists():
        replacements = []
        for key in ('CC', 'CXX', 'CXX11', 'CXX14', 'CXX17', 'CXX20', 'CXX23'):
            check = subprocess.run([r, 'CMD', 'config', key], capture_output=True, text=True, timeout=10)
            parts = check.stdout.strip().split()
            fallback = shutil.which('gcc' if key == 'CC' else 'g++')
            if check.returncode or not parts or shutil.which(parts[0]) or not fallback:
                continue
            flags = [p for p in parts[1:] if p.startswith('-std=')]
            if key == 'CC' and flags == ['-std=gnu23']:
                flags = ['-std=gnu2x']
            valid = subprocess.run([fallback, *flags, '-x', 'c' if key == 'CC' else 'c++',
                '-fsyntax-only', '-'], input='int main(void) { return 0; }', text=True,
                capture_output=True, timeout=10)
            if valid.returncode == 0:
                replacements.append(key + ' = ' + fallback + (' ' + ' '.join(flags) if flags else ''))
        if replacements:
            target.parent.mkdir(exist_ok=True)
            target.write_text('# BioGPT: verified fallback for unavailable image compiler commands.\n'
                              + '\n'.join(replacements) + '\n')
            print('Configured verified R compiler fallback: ' + ', '.join(replacements))
'''


INVENTORY = r'''
import importlib.metadata, json, os, shutil, subprocess
packages = []
for d in importlib.metadata.distributions():
    if d.metadata.get('Name'):
        packages.append({'package_name': d.metadata['Name'], 'package_type': 'python', 'version': d.version})
r = shutil.which('Rscript') or next((p for p in ('/opt/conda/bin/Rscript', '/usr/bin/Rscript') if os.access(p, os.X_OK)), None)
if r:
    result = subprocess.run([r, '--vanilla', '-e',
        'write.table(installed.packages()[,c("Package","Version")],row.names=FALSE,col.names=FALSE,quote=FALSE,sep="\\t")'],
        capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError('R package inventory failed: ' + result.stderr[-1000:])
    for line in result.stdout.splitlines():
        parts = line.split('\t')
        if len(parts) == 2:
            packages.append({'package_name': parts[0], 'package_type': 'r', 'version': parts[1]})
conda = shutil.which('conda') or ('/opt/conda/bin/conda' if os.access('/opt/conda/bin/conda',os.X_OK) else None)
if conda:
    result = subprocess.run([conda,'list','--json'],capture_output=True,text=True,timeout=45)
    if result.returncode:
        raise RuntimeError('Conda package inventory failed: ' + result.stderr[-500:])
    for p in json.loads(result.stdout):
        packages.append({'package_name':'conda:'+p['name'],'package_type':'system',
                         'version':p['version']+' ('+p.get('build_string',p.get('build',''))+')'})
if shutil.which('dpkg-query'):
    result = subprocess.run(['dpkg-query','-W','-f=${binary:Package}\t${Version}\n'],
                            capture_output=True,text=True,timeout=15)
    if result.returncode:
        raise RuntimeError('System package inventory failed')
    for line in result.stdout.splitlines():
        name, version = line.split('\t',1)
        packages.append({'package_name':'dpkg:'+name,'package_type':'system','version':version})
from pathlib import Path
makevars=Path.home()/'.R'/'Makevars'
compiler=makevars.read_text() if makevars.exists() else ''
print(json.dumps({'packages': packages, 'python': shutil.which('python3'), 'Rscript': r,
                 'compiler_preparation':compiler[:800] if compiler.startswith('# BioGPT: verified fallback') else ''}))
'''


def prepare(container):
    result = container.exec_run(['python3', '-c', PREPARE])
    if result.exit_code:
        raise RuntimeError('Specialist environment preparation failed: ' + result.output.decode('utf-8', 'replace')[-1500:])
    return result.output.decode('utf-8', 'replace').strip()


def inventory(container):
    result = _protected_command(container, 'python3 -c ' + shlex.quote(INVENTORY))
    if result.exit_code:
        raise RuntimeError('Cannot verify Specialist packages: ' + result.output.decode('utf-8', 'replace')[-1500:])
    return json.loads(result.output)


def _protected_command(container, command):
    # Inventory plugins and a new R package's .onLoad code are not granted an
    # unsandboxed route to the project simply because we are validating them.
    from backend.services.runtime.project_write_boundary import command_wrapper
    return container.exec_run(['bash', '-lc', command_wrapper(command, [])])


def changed_packages(before, after):
    previous = {(p['package_type'], p['package_name'].lower()): p['version'] for p in before['packages']}
    current = {(p['package_type'], p['package_name'].lower()): p['version'] for p in after['packages']}
    names = {(p['package_type'], p['package_name'].lower()): p['package_name']
             for p in before['packages'] + after['packages']}
    return [{'name': names[(kind, name)], 'type': kind, 'before': previous.get((kind, name)), 'after': current.get((kind, name))}
            for kind, name in sorted(set(previous) | set(current))
            if previous.get((kind, name)) != current.get((kind, name))]


def record_change(ctx, before, after):
    changes = changed_packages(before, after)
    if not changes or not ctx.specialist_instance_id:
        return changes
    from backend.services.specialist.specialist_system_service import specialist_system
    instance = specialist_system.instances.get_instance(project_path=ctx.project_path, instance_id=ctx.specialist_instance_id)
    if instance is None:
        raise ValueError('Cannot record environment for an unavailable Specialist instance')
    from backend.services.specialist.instance_context_service import specialist_instance_context
    # Keep manually verified OS records that aren't covered by Conda/dpkg.
    retained = [p.to_dict() for p in specialist_instance_context.list_packages(instance)
                if p.package_type not in {'python', 'r'}
                and not p.package_name.startswith(('conda:', 'dpkg:'))]
    specialist_instance_context.replace_packages(instance, packages=retained + after['packages'], source='verified_tool_runtime')
    specialist_system.mark_project_environment_modified(project_path=ctx.project_path,
        instance_id=ctx.specialist_instance_id, changes=[{'tool': 'run_shell', 'summary':
            p['type'] + ':' + p['name'] + ' ' + str(p['before'] or 'absent') + ' -> ' + str(p['after'] or 'removed')}
            for p in changes], source='verified_tool_runtime')
    update_tools(Path(instance.workspace_path) / 'TOOLS.md', after, changes)
    return changes


def record_preparation(project_path, instance_id, preparation, container):
    from backend.services.specialist.specialist_system_service import specialist_system
    instance = specialist_system.instances.get_instance(project_path=project_path, instance_id=instance_id)
    specialist_system.mark_project_environment_modified(project_path=project_path,
        instance_id=instance_id, changes=[{'tool':'runtime_prepare','summary':preparation}],
        source='verified_runtime_preparation')
    facts = inventory(container)
    facts['compiler_preparation'] = preparation
    from backend.services.specialist.instance_context_service import specialist_instance_context
    retained = [p.to_dict() for p in specialist_instance_context.list_packages(instance)
                if p.package_type == 'system' and not p.package_name.startswith(('conda:', 'dpkg:'))]
    specialist_instance_context.replace_packages(instance, packages=retained + facts['packages'], source='verified_runtime_preparation')
    update_tools(Path(instance.workspace_path) / 'TOOLS.md', facts, [])


def verify_r_changes(container, changes, environment):
    names = [p['name'] for p in changes if p['type'] == 'r' and p['after']]
    if not names or not environment.get('Rscript'):
        return []
    # Do not require an optional JSON R package to validate installed packages.
    code = 'for (p in c(' + ','.join(json.dumps(p) for p in names) + ')) cat(p,requireNamespace(p,quietly=TRUE),"\\n")'
    result = _protected_command(container, shlex.quote(environment['Rscript']) + ' --vanilla -e ' + shlex.quote(code))
    if result.exit_code:
        raise RuntimeError('Installed R packages could not be load-checked')
    return [line.rsplit(' ', 1)[0] for line in result.output.decode('utf-8', 'replace').strip().splitlines()
            if line.rstrip().endswith(' FALSE')]


def mark_verification_pending(ctx, reason):
    from backend.services.specialist.specialist_system_service import specialist_system
    specialist_system.mark_project_environment_modified(project_path=ctx.project_path,
        instance_id=ctx.specialist_instance_id, changes=[{'tool': 'run_shell',
        'summary': 'Package command ran; verification needs attention: ' + str(reason)[:500]}],
        source='runtime_verification_pending')


def update_tools(path, environment, changes):
    start, end = '<!-- verified-runtime-environment -->', '<!-- /verified-runtime-environment -->'
    old = path.read_text(encoding='utf-8') if path.exists() else '# TOOLS.md\n'
    if start in old and end in old.split(start, 1)[1]:
        prefix, rest = old.split(start, 1)
        _, suffix = rest.split(end, 1)
        old = (prefix + suffix).strip() + '\n'
    lines = [start, '## Verified current instance environment',
             '- Python: ' + str(environment.get('python') or 'unavailable'),
             '- Rscript: ' + str(environment.get('Rscript') or 'unavailable'),
             '- Full verified package inventory: /workspace/.specialist/runtime_packages.json',
             '- Latest verified package changes:']
    if environment.get('compiler_preparation'):
        lines.insert(-1, '- R compiler configuration: ' + ' '.join(environment['compiler_preparation'].splitlines()))
    lines += ['  - ' + p['type'] + ':' + p['name'] + ' = ' + str(p['after'] or 'removed') for p in changes[:25]]
    lines += [end, '', old]
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text('\n'.join(lines), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
