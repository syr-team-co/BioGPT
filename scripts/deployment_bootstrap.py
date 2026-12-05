"""One-click deployment checks. Configure needs only Python's standard library.

The launchers run configure in a disposable official Python container, so the
host needs Docker/Compose but not Python, Node, R or Conda. Never print secrets,
reset a database, migrate project authority, or modify Specialist snapshots.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_ENV = Path('instance/mapcore/deploy.env')
BASELINE = '96a4d3e226f0530f21c3aef46a4aa93d3e691bb1'


class DeploymentError(ValueError):
    """An actionable error safe to display without credentials."""


def read_env(path):
    values = {}
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip().removeprefix('export ')
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            value = value.strip()
            if value.startswith(('"', "'")):
                if len(value) < 2 or value[-1] != value[0]:
                    raise DeploymentError('Invalid quoted deployment setting; check the env file locally')
                value = value[1:-1].replace("\\'", "'") if value[0] == "'" else json.loads(value)
            else:
                value = value.split(' #', 1)[0].rstrip()
            values[key.strip()] = value
    return values


def private_create(path, content):
    """Exclusive creation: a second invocation must never overwrite credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(content)
    return True


def validate_database(values):
    password = values.get('MAPCORE_POSTGRES_PASSWORD', '')
    url = values.get('MAPCORE_DATABASE_URL', '')
    if not password or not url:
        raise DeploymentError('MapCore configuration is incomplete; restore/check instance/mapcore/deploy.env. Nothing was reset')
    try:
        parsed = urlsplit(url)
        if parsed.scheme != 'postgresql+psycopg' or not parsed.hostname or not parsed.path.strip('/'):
            raise ValueError
        if parsed.hostname == 'mapcore-db' and unquote(parsed.password or '') != password:
            raise ValueError
    except ValueError:
        raise DeploymentError('Invalid or inconsistent MapCore configuration; check credentials locally. Nothing was reset') from None
    if any(c in password + url for c in '\r\n\x00'):
        raise DeploymentError('Invalid MapCore configuration; multiline values are not supported')


def configure(root=ROOT):
    root = Path(root)
    private_create(root / '.env', (root / '.env.example').read_text(encoding='utf-8-sig'))
    for name in ('files', 'instance', 'logs', 'exports', 'chroma_db'):
        (root / name).mkdir(exist_ok=True)
    target = root / PRIVATE_ENV
    if not target.exists():
        original = read_env(root / '.env')
        password = original.get('MAPCORE_POSTGRES_PASSWORD') or secrets.token_hex(32)
        url = original.get('MAPCORE_DATABASE_URL') or (
            'postgresql+psycopg://mapcore:' + password + '@mapcore-db:5432/mapcore')
        candidate = {'MAPCORE_POSTGRES_PASSWORD': password, 'MAPCORE_DATABASE_URL': url}
        validate_database(candidate)
        # Escape Compose interpolation; these are literal credentials, not env references.
        content = ''.join(key + "='" + value.replace("'", "\\'") + "'\n" for key, value in candidate.items())
        private_create(target, content)
    validate_database(read_env(target))
    print('Deployment configuration ready. Existing files and credentials preserved; secrets not displayed.')


def initialize_database():
    from sqlalchemy import inspect, select
    from backend.services.mapcore import schema as db
    from backend.services.mapcore.store import configured_store
    store = configured_store()
    # Refuse unknown versions before create_all; never attempt an implicit upgrade.
    if inspect(store.engine).has_table(db.schema_version.name):
        with store.engine.connect() as conn:
            version = conn.execute(select(db.schema_version.c.version).where(
                db.schema_version.c.component == 'mapcore')).scalar()
            if version is not None and version != db.SCHEMA_VERSION:
                raise DeploymentError('Unsupported MapCore schema; explicit migration is required. Nothing was reset')
    store.initialize()
    with store.read_snapshot() as conn:
        conn.execute(select(db.schema_version.c.version)).first()
    print('MapCore schema ready and readable. Existing tasks/results unchanged; no legacy project migration performed.')


def database_activity():
    from sqlalchemy import inspect, select
    from backend.services.mapcore import schema as db
    from backend.services.mapcore.execution_commands import HELD, TERMINAL
    from backend.services.mapcore.store import configured_store
    store = configured_store()
    if not inspect(store.engine).has_table(db.entities.name):
        return 0
    with store.read_snapshot() as conn:
        dispatches = Counter(conn.execute(select(db.dispatches.c.status)).scalars())
        runs = Counter((payload or {}).get('status', 'unknown') for payload in conn.execute(
            select(db.entities.c.payload).where(db.entities.c.entity_type == 'execution_run')).scalars())
        project_paths = list(conn.execute(select(db.projects.c.source_path)).scalars())
    chats = 0
    for source in project_paths:
        if source:
            directory = Path(source) / '.biolab/session_engine/chat_runs'
            if directory.exists():
                for path in directory.glob('*.json'):
                    if json.loads(path.read_text(encoding='utf-8')).get('status') in {'queued', 'running', 'aborting', 'cancelling'}:
                        chats += 1
    return chats + sum(count for status, count in dispatches.items() if status in HELD or status == 'queued') + sum(
        count for status, count in runs.items() if status not in TERMINAL)


def file_activity(root):
    """Read-only checks, including the durable runner registry and chat receipts."""
    root = Path(root)
    counts = Counter()
    registry = Path(os.environ.get('BIOLAB_TASK_DB_PATH') or root / 'instance/biolab_task_runs.sqlite3')
    if registry.exists():
        with sqlite3.connect(registry.resolve().as_uri() + '?mode=ro', uri=True) as conn:
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_runs'").fetchone()
            if table:
                counts['runner_tasks'] = conn.execute(
                    "SELECT count(*) FROM task_runs WHERE state IN ('PENDING','STARTED')").fetchone()[0]
    for directory in (root, root / 'files', root / '.specialist_management'):
        if directory.exists():
            for path in directory.glob('*/.biolab/session_engine/chat_runs/*.json'):
                value = json.loads(path.read_text(encoding='utf-8'))
                if value.get('status') in {'queued', 'running', 'aborting', 'cancelling'}:
                    counts['chats'] += 1
    return counts


def assert_idle(root=ROOT):
    counts = file_activity(root)
    if os.environ.get('MAPCORE_DATABASE_URL'):
        counts['mapcore'] = database_activity()
    if any(counts.values()):
        raise DeploymentError('Deployment blocked: active or paused work exists. Finish/cancel it in BioGPT before deploying; no task was stopped')
    print('No active Task Agent or Specialist Chat detected.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['configure', 'initialize', 'idle', 'image'])
    parser.add_argument('service', nargs='?', choices=['backend', 'frontend', 'worker'])
    args = parser.parse_args(argv)
    try:
        if args.operation == 'image':
            # Compose includes dependencies in --images; select the exact service
            # from JSON via stdin, never print/persist the resolved secret env.
            services = json.load(sys.stdin)['services']
            value = services['backend']['environment']['BIOLAB_WORKER_BASE_IMAGE'] if args.service == 'worker' else services[args.service]['image']
            if not isinstance(value, str) or not value or any(c.isspace() for c in value):
                raise DeploymentError('Invalid service image configuration')
            print(value)
        else:
            {'configure': configure, 'initialize': initialize_database, 'idle': assert_idle}[args.operation]()
    except Exception as exc:
        # Do not leak URL/password through SQLAlchemy/driver error messages.
        if isinstance(exc, DeploymentError):
            print('Deployment stopped: ' + str(exc), file=sys.stderr)
        else:
            print('Deployment check failed (' + type(exc).__name__ + '). Check Docker/database connectivity and local configuration; credentials were not printed.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
