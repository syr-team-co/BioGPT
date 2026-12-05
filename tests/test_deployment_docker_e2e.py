"""Opt-in real Docker test. Uses disposable source copy, volumes, ports and image.

BIOGPT_DEPLOY_E2E=1 pytest tests/test_deployment_docker_e2e.py
Reuses already-built app/frontend images; never builds or touches live projects.
"""
import hashlib
import io
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tarfile
import urllib.request
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get('BIOGPT_DEPLOY_E2E') != '1', reason='Opt-in disposable Docker stack')


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_actual_build_context_excludes_existing_env_and_unknown_project_directories(tmp_path):
    identity = 'biogpt-deploy-test-context-' + uuid.uuid4().hex[:12]
    image = identity + ':local'
    shutil.copy2(ROOT / '.dockerignore', tmp_path / '.dockerignore')
    (tmp_path / 'backend').mkdir()
    (tmp_path / 'private-study').mkdir()
    (tmp_path / 'app.py').write_text('# source fixture')
    (tmp_path / 'backend/module.py').write_text('# source fixture')
    (tmp_path / '.env').write_text('FIXTURE_SECRET=synthetic-not-a-real-key')
    (tmp_path / 'backend/.env').write_text('FIXTURE_SECRET=synthetic-not-a-real-key')
    (tmp_path / 'private-study/data.csv').write_text('synthetic private fixture')
    try:
        subprocess.run(['docker','build','-f','-','-t',image,'.'], cwd=tmp_path,
            input='FROM scratch\nCOPY . /context/\n',text=True,capture_output=True,check=True,timeout=60)
        subprocess.run(['docker','create','--name',identity,image,'/never-run'],capture_output=True,check=True,timeout=30)
        exported = subprocess.check_output(['docker','export',identity],timeout=30)
        with tarfile.open(fileobj=io.BytesIO(exported)) as archive:
            names = archive.getnames()
        assert 'context/app.py' in names and 'context/backend/module.py' in names
        assert not any(name.endswith('/.env') or '/private-study/' in name for name in names)
    finally:
        assert identity.startswith('biogpt-deploy-test-context-')
        subprocess.run(['docker','rm',identity],capture_output=True,timeout=30)
        subprocess.run(['docker','image','rm',image],capture_output=True,timeout=30)


def test_fresh_and_repeated_start_with_real_postgres_and_existing_images(tmp_path):
    project = 'biogpt-deploy-test-' + uuid.uuid4().hex[:12]
    worker_image = project + '-worker:local'
    context_image = project + '-context:local'
    context_container = project + '-context'
    root = tmp_path / 'renamed checkout with spaces'
    root.mkdir()
    tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    new = ['deploy.sh', 'deploy.ps1', 'scripts/deployment_bootstrap.py', 'front_archive/.dockerignore']
    for name in set(tracked + new):
        if name and (ROOT / name).is_file():
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
    ports = [free_port() for _ in range(3)]
    # The daemon is shared with the developer's real Specialists. Test instances
    # must not run global idle/orphan/session reapers or inspect their caches.
    with (root / '.env.example').open('a') as template:
        template.write('\nSPECIALIST_RUNTIME_IDLE_REAPER_ENABLED=0\nNATIVE_SESSION_REAPER_ENABLED=0\n')
    environment = {**os.environ, 'COMPOSE_PROJECT_NAME':project,
        'BIOGPT_WEB_PORT':str(ports[0]), 'BIOGPT_API_PORT':str(ports[1]),
        'BIOGPT_CODEX_LOGIN_PORT':str(ports[2]), 'BIOGPT_WORKER_BASE_IMAGE':worker_image}
    environment.pop('WSL_INTEROP', None)
    # Never inherit another deployment's database selection into this test.
    environment.pop('MAPCORE_DATABASE_URL', None)
    environment.pop('MAPCORE_POSTGRES_PASSWORD', None)
    environment.pop('BIOGPT_BACKEND_IMAGE', None)
    environment.pop('BIOGPT_FRONTEND_IMAGE', None)
    compose = ['docker','compose','--env-file','.env','--env-file','instance/mapcore/deploy.env',
               '-f','docker-compose.yml','-f','docker-compose.mapcore.yml']
    def run(*command, check=True, timeout=300, input=None):
        result = subprocess.run(command, cwd=root, env=environment, capture_output=True,text=True,timeout=timeout,input=input)
        if check and result.returncode:
            pytest.fail('Docker deployment failed:\n' + result.stdout[-6000:] + result.stderr[-6000:])
        return result
    try:
        # Verify actual Docker ignore behavior, not an approximate glob parser.
        private = root / 'private-study/never-publish.csv'
        private.parent.mkdir()
        private.write_text('synthetic private fixture, not user data')
        run('docker','build','-f','-','-t',context_image,'.',input='FROM scratch\nCOPY . /context/\n')
        run('docker','create','--name',context_container,context_image,'/never-run')
        exported = subprocess.check_output(['docker','export',context_container],env=environment)
        with tarfile.open(fileobj=io.BytesIO(exported)) as archive:
            names = archive.getnames()
        assert 'context/app.py' in names and 'context/scripts/deployment_bootstrap.py' in names
        assert not any('never-publish.csv' in name or name.endswith('/.env') or '/node_modules/' in name for name in names)
        assert not (root / '.env').exists()
        result = run('bash','start.sh')
        assert 'BioGPT is healthy' in result.stdout
        for port, path in [(ports[0],'/'), (ports[0],'/api/healthz'), (ports[1],'/api/healthz')]:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}',timeout=15) as response:
                assert response.status == 200
        secret_before = (root / 'instance/mapcore/deploy.env').read_bytes()
        sentinel = root / 'files/sentinel/outputs/result.txt'
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('pre-existing scientific result\n')
        checksum = hashlib.sha256(sentinel.read_bytes()).hexdigest()
        run(*compose,'exec','-T','backend','python','-c',
            "from backend.services.mapcore.store import configured_store; configured_store().create_project('prj_deployment_sentinel', name='deployment sentinel')")
        run('bash','start.sh')
        assert (root / 'instance/mapcore/deploy.env').read_bytes() == secret_before
        assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == checksum
        # Real live-chat receipt must block startup without touching app containers.
        ids_before = run(*compose,'ps','-q').stdout
        chat = root / 'files/sentinel/.biolab/session_engine/chat_runs/chr_fixture.json'
        chat.parent.mkdir(parents=True)
        chat.write_text('{"status":"running"}')
        result = run('bash','start.sh',check=False)
        assert result.returncode != 0 and 'active or paused work exists' in result.stderr
        assert run(*compose,'ps','-q').stdout == ids_before
        chat.unlink()  # This receipt exists only in the owned disposable test.
        run(*compose,'down')  # Keep the disposable SQL volume to test restart persistence.
        run('bash','start.sh')
        run(*compose,'exec','-T','backend','python','-c',
            "from sqlalchemy import select; from backend.services.mapcore import schema as db; from backend.services.mapcore.store import configured_store; "
            "conn=configured_store().engine.connect(); assert conn.execute(select(db.projects.c.project_id).where(db.projects.c.project_id=='prj_deployment_sentinel')).scalar()=='prj_deployment_sentinel'")
        assert sentinel.read_text() == 'pre-existing scientific result\n'
    finally:
        # Exact unique test scope; never use production project's compose down -v.
        assert project.startswith('biogpt-deploy-test-') and root.is_relative_to(tmp_path)
        if (root / 'instance/mapcore/deploy.env').exists():
            run(*compose,'down','--volumes',check=False,timeout=90)
        run('docker','rm',context_container,check=False,timeout=30)
        run('docker','image','rm',context_image,check=False,timeout=30)
        run('docker','image','rm',worker_image,check=False,timeout=30)
