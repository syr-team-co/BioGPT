from collections import Counter
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('deployment_bootstrap', ROOT / 'scripts/deployment_bootstrap.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


@pytest.fixture
def empty_install(tmp_path):
    (tmp_path / '.env.example').write_text('APP_ENV=docker\nOPENAI_API_KEY=\n')
    return tmp_path


def test_fresh_configuration_is_private_unique_and_repeatable(empty_install, capsys):
    bootstrap.configure(empty_install)
    first = (empty_install / bootstrap.PRIVATE_ENV).read_bytes()
    values = bootstrap.read_env(empty_install / bootstrap.PRIVATE_ENV)
    assert len(values['MAPCORE_POSTGRES_PASSWORD']) == 64
    assert values['MAPCORE_POSTGRES_PASSWORD'] in values['MAPCORE_DATABASE_URL']
    bootstrap.configure(empty_install)
    assert (empty_install / bootstrap.PRIVATE_ENV).read_bytes() == first
    assert values['MAPCORE_POSTGRES_PASSWORD'] not in capsys.readouterr().out
    if os.name != 'nt':
        assert (empty_install / bootstrap.PRIVATE_ENV).stat().st_mode & 0o777 == 0o600


def test_configuration_never_changes_user_files_or_existing_environment(empty_install):
    (empty_install / '.env').write_text('OPENAI_API_KEY=user-private-key\n')
    for name in ['files/p/outputs/results.csv', 'instance/app_settings.json', 'instance/specialist.json']:
        path = empty_install / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('keep-exactly')
    before = {p: p.read_bytes() for p in empty_install.rglob('*') if p.is_file()}
    bootstrap.configure(empty_install)
    assert all(p.read_bytes() == content for p, content in before.items())


@pytest.mark.parametrize('content', [
    'MAPCORE_DATABASE_URL=postgresql+psycopg://bad:secret@mapcore-db/mapcore\n',
    'MAPCORE_DATABASE_URL=postgresql+psycopg://mapcore:wrong@mapcore-db/mapcore\nMAPCORE_POSTGRES_PASSWORD=secret\n',
    'MAPCORE_DATABASE_URL=sqlite:///test\nMAPCORE_POSTGRES_PASSWORD=secret\n',
])
def test_bad_existing_configuration_is_not_regenerated(empty_install, content):
    target = empty_install / bootstrap.PRIVATE_ENV
    target.parent.mkdir(parents=True)
    target.write_text(content)
    with pytest.raises(bootstrap.DeploymentError) as error:
        bootstrap.configure(empty_install)
    assert target.read_text() == content
    assert 'secret' not in str(error.value)


def test_external_database_and_literal_special_password_are_preserved(empty_install):
    # Single-quoted dotenv literals must not interpolate '$' in passwords.
    (empty_install / '.env').write_text("MAPCORE_DATABASE_URL='postgresql+psycopg://u:a%24b@external/db'\nMAPCORE_POSTGRES_PASSWORD='a$b'\n")
    bootstrap.configure(empty_install)
    values = bootstrap.read_env(empty_install / bootstrap.PRIVATE_ENV)
    assert values['MAPCORE_POSTGRES_PASSWORD'] == 'a$b'
    assert values['MAPCORE_DATABASE_URL'].endswith('@external/db')


def test_activity_read_is_read_only_and_does_not_treat_runner_heartbeat_as_a_task(empty_install, monkeypatch):
    monkeypatch.delenv('BIOLAB_TASK_DB_PATH', raising=False)
    monkeypatch.delenv('MAPCORE_DATABASE_URL', raising=False)
    registry = empty_install / 'instance/biolab_task_runs.sqlite3'
    registry.parent.mkdir()
    with sqlite3.connect(registry) as conn:
        conn.execute('CREATE TABLE task_runner_instances (status TEXT)')
        conn.execute("INSERT INTO task_runner_instances VALUES ('running')")
        conn.execute('CREATE TABLE task_runs (state TEXT)')
        conn.execute("INSERT INTO task_runs VALUES ('SUCCESS')")
    before = registry.read_bytes()
    bootstrap.assert_idle(empty_install)
    assert registry.read_bytes() == before
    with sqlite3.connect(registry) as conn:
        conn.execute("INSERT INTO task_runs VALUES ('STARTED')")
    with pytest.raises(bootstrap.DeploymentError, match='no task was stopped'):
        bootstrap.assert_idle(empty_install)


@pytest.mark.parametrize('project', ['files/project', '.specialist_management/worker', 'project-outside-files'])
def test_active_chat_blocks_deployment_in_each_supported_location(empty_install, monkeypatch, project):
    monkeypatch.delenv('BIOLAB_TASK_DB_PATH', raising=False)
    monkeypatch.delenv('MAPCORE_DATABASE_URL', raising=False)
    path = empty_install / project / '.biolab/session_engine/chat_runs/run.json'
    path.parent.mkdir(parents=True)
    path.write_text('{"status":"running"}')
    with pytest.raises(bootstrap.DeploymentError):
        bootstrap.assert_idle(empty_install)


def test_corrupt_activity_or_database_failure_fails_closed_and_hides_credentials(monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, 'file_activity', lambda _: Counter())
    monkeypatch.setenv('MAPCORE_DATABASE_URL', 'postgresql+psycopg://secret@unreachable/db')
    def fail():
        raise RuntimeError('Connection failed: private-password')
    monkeypatch.setattr(bootstrap, 'database_activity', fail)
    assert bootstrap.main(['idle']) == 1
    assert 'private-password' not in capsys.readouterr().err


def test_compose_json_image_lookup_does_not_emit_secrets_or_dependency_images(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'services':{
        'backend':{'image':'custom-app:local','environment':{'API_KEY':'private'}},
        'redis':{'image':'redis:7-alpine'}}})))
    assert bootstrap.main(['image','backend']) == 0
    assert capsys.readouterr().out == 'custom-app:local\n'


@pytest.fixture
def fake_launch(empty_install):
    (empty_install / 'scripts').mkdir()
    for name in ['start.sh','deploy.sh','scripts/deployment_bootstrap.py']:
        shutil.copy2(ROOT / name, empty_install / name)
    bin_dir = empty_install / 'bin'
    bin_dir.mkdir()
    target = bin_dir / 'docker'
    shutil.copy2(ROOT / 'tests/fixtures/deployment_docker_stub.py', target)
    target.chmod(0o755)
    environment = {**os.environ, 'PATH':str(bin_dir) + os.pathsep + os.environ['PATH'],
        'DEPLOY_TEST_LOG':str(empty_install / 'calls.jsonl')}
    environment.pop('WSL_INTEROP', None)
    def run(*args, **env):
        result = subprocess.run(['bash',str(empty_install / 'start.sh'),*args], env={**environment, **env}, capture_output=True,text=True)
        calls = [json.loads(line) for line in (empty_install / 'calls.jsonl').read_text().splitlines()]
        return result,calls
    return run


@pytest.mark.skipif(not shutil.which('bash'), reason='Bash required')
@pytest.mark.parametrize('missing', ['0','1'])
def test_one_click_start_orders_database_initialization_before_app_health(fake_launch, missing):
    result,calls = fake_launch(DEPLOY_TEST_MISSING_IMAGES=missing)
    assert result.returncode == 0, result.stderr
    initial = next(i for i,c in enumerate(calls) if 'initialize' in c)
    app = next(i for i,c in enumerate(calls) if 'up' in c and 'frontend' in c)
    assert initial < app
    assert '--wait' in calls[app]
    assert '--force-recreate' not in calls[app]
    assert any('build' in c and 'backend' in c for c in calls) == (missing == '1')
    assert 'BioGPT is healthy' in result.stdout
    assert not any('down' in c or '--remove-orphans' in c or 'prune' in c for c in calls)


@pytest.mark.skipif(not shutil.which('bash'), reason='Bash required')
def test_upgrade_rebuilds_requested_app_and_worker_images_without_removing_data(fake_launch):
    result,calls = fake_launch('--build')
    assert result.returncode == 0, result.stderr
    assert any('--build-arg' in c and 'BACKEND_IMAGE=fixture-app:local' in c for c in calls)
    assert any('up' in c and '--force-recreate' in c and 'frontend' in c for c in calls)
    assert not any('down' in c or '-v' in c and 'compose' in c for c in calls)


@pytest.mark.skipif(not shutil.which('bash'), reason='Bash required')
@pytest.mark.parametrize('failure', ['DEPLOY_TEST_BUSY', 'DEPLOY_TEST_INIT_FAIL', 'DEPLOY_TEST_HEALTH_FAIL', 'DEPLOY_TEST_PS_FAIL'])
def test_failure_never_reports_success_or_continues_to_next_stage(fake_launch, failure):
    result,calls = fake_launch(DEPLOY_TEST_RUNNING='1', **{failure:'1'})
    assert result.returncode != 0
    assert 'BioGPT is healthy' not in result.stdout
    if failure in {'DEPLOY_TEST_BUSY', 'DEPLOY_TEST_PS_FAIL'}:
        assert not any('build' in c or 'up' in c and '--help' not in c for c in calls)
    if failure == 'DEPLOY_TEST_INIT_FAIL':
        assert not any('up' in c and 'frontend' in c for c in calls)


@pytest.mark.skipif(not shutil.which('powershell.exe'), reason='Windows PowerShell required')
@pytest.mark.parametrize('scenario', ['start','build','busy','initialize','health'])
def test_windows_startup_flow_without_touching_real_docker(scenario):
    script = str(ROOT / 'tests/fixtures/deployment_powershell_checks.ps1')
    if os.name != 'nt':
        script = subprocess.check_output(['wslpath','-w',script],text=True).strip()
    result = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',script,
                             '-Scenario',scenario],capture_output=True,text=True,errors='replace',timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_schema_initialization_preserves_existing_projects_and_rejects_unknown_versions(monkeypatch):
    from sqlalchemy import update
    from backend.services.mapcore import schema as db, store as stores
    store = stores.HiResStore(stores.make_engine('sqlite://'))
    monkeypatch.setattr(stores, 'configured_store', lambda: store)
    bootstrap.initialize_database()
    store.create_project('prj_deploy_test', name='existing project')
    bootstrap.initialize_database()
    with store.engine.begin() as conn:
        assert conn.execute(db.projects.select()).mappings().first()['name'] == 'existing project'
        conn.execute(update(db.schema_version).values(version=db.SCHEMA_VERSION + 1))
    with pytest.raises(bootstrap.DeploymentError, match='explicit migration'):
        bootstrap.initialize_database()
    store.engine.dispose()


def test_worker_base_build_uses_configured_backend_not_checkout_name(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.services.biolab.worker import container_runtime_service as runtime
    (tmp_path / 'Dockerfile').write_text('ARG BACKEND_IMAGE\nFROM ${BACKEND_IMAGE}\n')
    captured = {}
    def build(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id='sha256:fixture'), []
    client = SimpleNamespace(images=SimpleNamespace(get=lambda _: None, build=build))
    monkeypatch.setenv('BIOGPT_BACKEND_IMAGE','custom-backend:fixture')
    monkeypatch.setattr(runtime.ContainerManager, '_get_client', classmethod(lambda cls: client))
    monkeypatch.setattr(runtime, '_translate_to_host_path', lambda path: path)
    result = runtime.ContainerManager.build_worker_base_image(project_base_dir=str(tmp_path))
    assert result['success'] is True
    assert captured['buildargs'] == {'BACKEND_IMAGE':'custom-backend:fixture'}
