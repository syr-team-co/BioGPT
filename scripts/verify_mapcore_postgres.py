"""Verify MapCore in a disposable PostgreSQL container, never the live database.

Run from the repository root in an environment with Docker and Python deps:
  python -m scripts.verify_mapcore_postgres --project files/Bladder_scRNA
The optional project is read only; its metadata is staged into this test DB.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import func, select, update

from backend.services.mapcore import schema as db
from backend.services.mapcore.migration import inventory, stage_import
from backend.services.mapcore.store import HiResStore, make_engine


def docker(*args, **kwargs):
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, **kwargs
    ).stdout.strip()


def verify_project(url, project_path):
    snapshot = inventory(project_path)
    store = HiResStore(make_engine(url))
    try:
        store.initialize()
        receipt = stage_import(store, snapshot)
        for record in snapshot["records"]:
            saved = store.get_entity(
                snapshot["project_id"], record["entity_type"], record["entity_id"]
            )
            assert saved["payload"] == record["payload"], "Imported payload differs from source"
            assert saved["deleted"] == record["deleted"], "Deletion state differs from source"
        with store.engine.connect() as conn:
            changes = conn.scalar(
                select(func.count())
                .select_from(db.changes)
                .where(db.changes.c.project_id == snapshot["project_id"])
            )
        assert changes == len(snapshot["records"])
        assert stage_import(store, snapshot)["already_imported"]
        assert inventory(project_path)["source_fingerprint"] == snapshot["source_fingerprint"]
        # Exercise the actual read-model cutover on real legacy data in this
        # disposable DB. Do not write a production authority marker.
        with store.engine.begin() as conn:
            conn.execute(
                update(db.projects)
                .where(db.projects.c.project_id == snapshot["project_id"])
                .values(authority="mapcore")
            )
        from backend.services.mapcore.binding import MapBinding
        from backend.services.mapcore.views import project_flow, session_list
        from backend.services.mapcore.project_facade import workspace
        from backend.services.mapcore.read_models import task_updates

        bound = MapBinding(store, snapshot["project_id"], str(Path(project_path).resolve()))
        flow = project_flow(bound)
        session_list(bound)
        workspace(bound)
        task_updates(bound)
        print(
            json.dumps(
                {
                    "project_id": snapshot["project_id"],
                    "verified_records": changes,
                    "counts": receipt["counts"],
                    "source_unchanged": True,
                    "live_read_models_verified": True,
                    "canvas_tasks": len(flow["nodes"]),
                    "authority": receipt["authority"],
                    "database": "disposable-test-only",
                }
            ),
            flush=True,
        )
    finally:
        store.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", help="Optional existing project for a read-only migration rehearsal"
    )
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    nonce = uuid.uuid4().hex
    name = "mapcore-test-" + nonce[:12]
    password = secrets.token_urlsafe(32)
    environment = {**os.environ, "POSTGRES_PASSWORD": password}
    container_id = ""
    try:
        container_id = docker(
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--label",
            "mapcore.test-owner=" + nonce,
            "--tmpfs",
            "/var/lib/postgresql/data:rw,size=1g",
            "--publish",
            "127.0.0.1::5432",
            "--env",
            "POSTGRES_PASSWORD",
            "--env",
            "POSTGRES_USER=mapcore",
            "--env",
            "POSTGRES_DB=mapcore_test",
            "postgres:16-alpine",
            env=environment,
        )
        print(f"Created isolated PostgreSQL test container {name}", flush=True)
        for _ in range(45):
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    container_id,
                    "pg_isready",
                    "-U",
                    "mapcore",
                    "-d",
                    "mapcore_test",
                ],
                capture_output=True,
            )
            if probe.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("PostgreSQL test database did not become ready")
        metadata = json.loads(docker("inspect", container_id))[0]
        port = metadata["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostPort"]
        url = f"postgresql+psycopg://mapcore:{password}@127.0.0.1:{port}/mapcore_test"
        tests = sorted(str(p.relative_to(repo)) for pattern in ("test_mapcore_*.py", "test_task_unit*.py", "test_task_run_discard.py")
                       for p in (repo / "tests").glob(pattern))
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *tests],
            cwd=repo,
            env={**os.environ, "MAPCORE_TEST_DATABASE_URL": url},
        )
        if result.returncode:
            return result.returncode
        if args.project:
            verify_project(url, args.project)
        return 0
    finally:
        if container_id:
            metadata = json.loads(docker("inspect", container_id))[0]
            if metadata["Config"]["Labels"].get("mapcore.test-owner") != nonce:
                raise RuntimeError("Refusing to remove a container not owned by this verification")
            docker("stop", "--time", "5", container_id)
            print(
                f"Removed test container {name}; live services and project files were not changed",
                flush=True,
            )


if __name__ == "__main__":
    raise SystemExit(main())
