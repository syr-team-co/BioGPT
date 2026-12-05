"""Local MapCore Compose configuration and verified PostgreSQL backup.

Run from WSL at the repository root. Credentials stay in ignored instance/;
never print them or put them on a process command line.
"""

import argparse
import os
from pathlib import Path
import secrets
import subprocess
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / "instance/mapcore/deploy.env"


def compose(*args, **kwargs):
    return subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(ROOT / ".env"),
            "--env-file",
            str(ENV),
            "-f",
            str(ROOT / "docker-compose.yml"),
            "-f",
            str(ROOT / "docker-compose.mapcore.yml"),
            *args,
        ],
        check=True,
        cwd=ROOT,
        **kwargs,
    )


def configure():
    if not ENV.exists():
        ENV.parent.mkdir(parents=True, exist_ok=True)
        password = secrets.token_hex(32)
        fd = os.open(ENV, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write("MAPCORE_POSTGRES_PASSWORD=" + password + "\n")
            stream.write(
                "MAPCORE_DATABASE_URL=postgresql+psycopg://mapcore:"
                + password
                + "@mapcore-db:5432/mapcore\n"
            )
    print("Private MapCore deployment environment ready; credentials not displayed.")


def backup():
    target = ROOT / "instance/mapcore/backups"
    target.mkdir(parents=True, exist_ok=True)
    path = target / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".dump")
    with path.open("xb") as stream:
        compose(
            "exec",
            "-T",
            "mapcore-db",
            "pg_dump",
            "-U",
            "mapcore",
            "-d",
            "mapcore",
            "-Fc",
            stdout=stream,
        )
    # Parse the archive with pg_restore; no database is modified here.
    with path.open("rb") as stream:
        compose(
            "exec",
            "-T",
            "mapcore-db",
            "pg_restore",
            "--list",
            stdin=stream,
            stdout=subprocess.DEVNULL,
        )
    os.chmod(path, 0o600)
    # Rehearse a real restore into a uniquely owned disposable database. Never
    # run --clean or a restore command against the live mapcore database.
    test_db = "mapcore_restore_" + secrets.token_hex(8)
    created = False
    try:
        compose("exec", "-T", "mapcore-db", "createdb", "-U", "mapcore", test_db)
        created = True
        with path.open("rb") as stream:
            compose(
                "exec",
                "-T",
                "mapcore-db",
                "pg_restore",
                "-U",
                "mapcore",
                "--exit-on-error",
                "-d",
                test_db,
                stdin=stream,
            )
        result = compose(
            "exec",
            "-T",
            "mapcore-db",
            "psql",
            "-U",
            "mapcore",
            "-d",
            test_db,
            "-Atc",
            "SELECT count(*) FROM mapcore_entities",
            capture_output=True,
            text=True,
        )
        print(
            "SQL backup restored successfully in isolated database; entity count:",
            result.stdout.strip(),
        )
    finally:
        if created:
            compose("exec", "-T", "mapcore-db", "dropdb", "-U", "mapcore", test_db)
    print("Verified SQL backup:", path)


def build():
    deployed = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.Image}}", "syrbiogpt-backend-1"], text=True
    ).strip()
    if not deployed.startswith("sha256:"):
        raise ValueError("Could not pin the deployed backend image")
    tag = "syrbiogpt-mapcore-base:" + deployed.split(":")[1][:12]
    subprocess.run(["docker", "tag", deployed, tag], check=True)
    subprocess.run(
        [
            "docker",
            "build",
            "-f",
            "Dockerfile.mapcore",
            "--build-arg",
            "BASE_IMAGE=" + tag,
            "-t",
            "syrbiogpt-backend:latest",
            "-t",
            "syrbiogpt-biolab-runner:latest",
            ".",
        ],
        cwd=ROOT,
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["configure", "backup", "build", "compose"])
    args, rest = parser.parse_known_args()
    if args.operation == "configure":
        configure()
    elif args.operation == "backup":
        backup()
    elif args.operation == "build":
        build()
    else:
        compose(*rest)
        if rest and rest[0] in {'up', 'restart'} and os.getenv('WSL_INTEROP'):
            # NTFS host writes are not reliably emitted as container inotify
            # events. Start the singleton notification bridge with this stack.
            win_root = subprocess.check_output(['wslpath', '-w', str(ROOT)], text=True).strip()
            subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                            '-File', win_root + '\\scripts\\start-file-watch.ps1',
                            '-Workspace', win_root], check=True)


if __name__ == "__main__":
    main()
