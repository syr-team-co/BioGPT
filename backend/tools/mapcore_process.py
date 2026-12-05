"""Foreground process-group supervisor, embedded into the Specialist container."""

import base64
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path


def execute(command, marker):
    pidfile = Path(marker)
    stop = pidfile.with_suffix(".stop")
    if stop.exists():
        return 143
    # The outer Runtime shell has already initialized this Specialist's
    # environment and applied its verified tool paths. A second login shell
    # would reset PATH; inherit that environment without sourcing profiles again.
    child = subprocess.Popen(
        ["bash", "-c", command],
        start_new_session=True,
        env={**os.environ, "BIOGPT_MAPCORE_RUN": pidfile.stem},
    )
    try:
        with pidfile.open("w") as stream:
            stream.write(str(child.pid))
            stream.flush()
            os.fsync(stream.fileno())
        if stop.exists():
            os.killpg(child.pid, signal.SIGTERM)
        return child.wait()
    finally:
        # No background computation from a completed Tool Call may escape its
        # run. Kill any surviving children even after the foreground exits.
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        pidfile.unlink(missing_ok=True)


def _ensure_stop_marker(path):
    """Create the launch guard once; never mutate an existing legacy guard.

    Older Runtime versions created it as UID0 even for a non-root Run. Its
    presence is sufficient; touching/chmodding it as the launch user is both
    unnecessary and may fail. Do not follow links or accept foreign objects.
    """
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid not in {0, os.getuid()}):
            raise PermissionError("Unsafe existing Run stop marker")
    else:
        os.close(descriptor)


def _already_dead(entry):
    """A kernel-proven zombie/dead task cannot execute or own live work.

    Linux keeps an unreaped zombie's /proc directory but its environ may be
    unreadable even by the same UID. The comm field can contain spaces and
    parentheses, so only the final ')' separates it from the state fields.
    Missing/malformed/unreadable evidence is never permission to skip a PID.
    """
    text = (entry / "stat").read_bytes()
    try:
        head, tail = text.rsplit(b")", 1)
        pid = head.split(b"(", 1)[0].strip()
        fields = tail.split()
        if b"(" not in head or pid != entry.name.encode("ascii") or len(fields) < 3 or len(fields[0]) != 1:
            raise ValueError("Invalid process identity/state")
    except ValueError as exc:
        raise RuntimeError("Cannot verify foreground process state") from exc
    return fields[0] in {b"Z", b"X", b"x"}


def stop_run(marker):
    import time

    pidfile = Path(marker)
    _ensure_stop_marker(pidfile.with_suffix(".stop"))  # Prevent racing late launches.
    identity = ("BIOGPT_MAPCORE_RUN=" + pidfile.stem).encode()

    def members():
        result = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if _already_dead(entry):
                    continue
                try:
                    environment = (entry / "environ").read_bytes()
                except PermissionError:
                    # A process can exit after the first stat read. Only
                    # concrete new dead-state evidence permits this skip.
                    if _already_dead(entry):
                        continue
                    raise
                if identity in environment.split(b"\0"):
                    result.append(int(entry.name))
            except (FileNotFoundError, ProcessLookupError):
                pass
        return result

    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in members():
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        time.sleep(0.25)
    return 1 if members() else 0


if __name__ == "__main__":
    mode, marker = sys.argv[1:3]
    raise SystemExit(
        stop_run(marker)
        if mode == "stop"
        else execute(base64.b64decode(sys.argv[3]).decode(), marker)
    )
