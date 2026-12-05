"""Verify live-run file/folder claims, returning only real file evidence.

Folders are collections, not artifacts. A submitted folder expands recursively;
individual verified children also satisfy a confirmed folder declaration. Nothing
here publishes files, changes a frozen Plan, or accepts empty/control directories.
"""
import stat
from pathlib import PurePosixPath

from backend.services.mapcore.planning_dependencies import relative_path
from backend.services.mapcore.store import MapCoreConflict
from .mapcore_content import stat_token
from .mapcore_filesystem import CONTROL_NAMES


def _run_path(value, project_root, root):
    if not isinstance(value, str):
        raise ValueError("Deliverables must be file or directory paths")
    path = relative_path(value, str(project_root), allow_root_name=True)
    if not path:
        raise ValueError("Unsafe output path: " + value[:300])
    absolute = value.strip().strip("`").replace("\\", "/").startswith("/")
    if not absolute and not path.startswith("outputs/"):
        path = root + "/" + path
    if not path.startswith(root + "/"):
        raise ValueError("Output belongs to another task/run or an input, not this Run: " + value[:300])
    suffix = path[len(root) + 1:]
    if any(p.startswith(".") or p in CONTROL_NAMES for p in PurePosixPath(suffix).parts):
        raise ValueError("Hidden/control files cannot stand in for deliverables")
    return path


def _directory_token(path):
    value = path.lstat()
    if not stat.S_ISDIR(value.st_mode):
        raise MapCoreConflict("Output directory changed during completion verification")
    # Some filesystems reuse a timestamp for rapid consecutive writes. Names
    # detect structural changes too, without hashing the folder's files again.
    return [value.st_dev, value.st_ino, value.st_mtime_ns, value.st_ctime_ns,
            sorted(child.name for child in path.iterdir())]


def verify_completion(service, action_id, run_id, outputs, *, exited=False):
    if not isinstance(outputs, list) or not outputs or len(outputs) > 1000:
        raise ValueError("Supply 1-1000 deliverable file/folder paths. A directory check or empty folder is not completion; generate and inspect the requested results first.")
    with service.store.read_snapshot() as conn:
        task = service.tasks._record(conn, action_id)
        run = service.store._entity(conn, service.project_id, "execution_run", action_id + ":" + run_id)
        contract = service.store._entity(conn, service.project_id, "execution_contract", action_id + ":" + run_id)
        valid_state = bool(run and (
            run["payload"]["status"] == ("reviewing" if exited else "running")
            and bool(run["payload"].get("runtime_active")) == (not exited)))
        if (not run or run["deleted"] or not contract or contract["deleted"]
                or task["payload"].get("execution_run_id") != run_id
                or not valid_state):
            raise MapCoreConflict("Completion belongs to the current Task Run in the required execution state only")
        frozen = contract["payload"]
        root = frozen["output_dir"].rstrip("/")
    fs = service._filesystem()
    verified = {}
    file_tokens, directory_tokens = {}, {}
    internal = bool(frozen.get("publication"))
    # Parents first: a folder and its explicitly listed children are hashed once.
    paths = {_run_path(value, fs.root, root) for value in outputs}
    for path in sorted(paths, key=lambda p: (len(PurePosixPath(p).parts), p)):
        suffix = path[len(root) + 1:]
        if path in verified:
            continue
        if path in directory_tokens:
            if any(p.startswith(path + "/") for p in verified):
                continue
            raise ValueError("Provide nonempty regular deliverable files; folder is empty: " + suffix)
        target = fs.path(path, internal=internal)
        token = stat_token(target)
        directory = _directory_token(target) if target.is_dir() else None
        try:
            rows = fs.manifest(path, internal=internal)
        except FileNotFoundError as exc:
            raise ValueError("Claimed output is missing: " + suffix) from exc
        if (not token or token != stat_token(target)
                or directory is not None and directory != _directory_token(target)):
            raise MapCoreConflict("Output changed during completion verification: " + suffix)
        children = {}
        for row in rows:
            name = PurePosixPath(row["name"])
            if row["name"] != ".":
                children.setdefault(str(name.parent), []).append(name.name)
        nonempty = False
        for row in rows:
            child = path if row["name"] == "." else path + "/" + row["name"]
            location = fs.path(child, internal=internal)
            if row["directory"]:
                snapshot = _directory_token(location)
                if (snapshot[:3] != [row["device"], row["inode"], row["mtime_ns"]]
                        or snapshot[4] != sorted(children.get(row["name"], []))):
                    raise MapCoreConflict("Output folder changed during completion verification")
                directory_tokens[child] = snapshot
                continue
            snapshot = stat_token(location)
            if not snapshot or snapshot[:4] != [row["device"], row["inode"], row["bytes"], row["mtime_ns"]]:
                raise MapCoreConflict("Output changed during completion verification")
            file_tokens[child] = snapshot
            if row["bytes"]:
                nonempty = True
                verified[child] = {"path": child, "sha256": row["sha256"], "bytes": row["bytes"]}
            if len(verified) > 1000:
                raise ValueError("Expanded completion exceeds 1000 deliverable files; narrow the submitted folders")
        if not nonempty:
            raise ValueError("Provide nonempty regular deliverable files; output is empty: " + suffix)
    missing = []
    for value in frozen.get("expected_outputs", []):
        path = _run_path(value, fs.root, root)
        if path in verified:
            continue
        target = fs.path(path, internal=internal)
        if target.is_dir() and any(p.startswith(path + "/") for p in verified):
            directory_tokens.setdefault(path, _directory_token(target))
        else:
            missing.append(path)
    if missing:
        raise ValueError("Confirmed deliverables are missing from completion: " + "; ".join(missing[:10])
                         + ". Submit the required files or folders containing their actual nonempty files.")
    # Hashes above describe one stable snapshot, not files edited while a later
    # folder was being read. Publication independently rechecks these real bytes.
    if any(stat_token(fs.path(path, internal=internal)) != token for path, token in file_tokens.items()):
        raise MapCoreConflict("Output changed before completion verification finished")
    if any(_directory_token(fs.path(path, internal=internal)) != token for path, token in directory_tokens.items()):
        raise MapCoreConflict("Output folder changed before completion verification finished")
    # A Stop/new-current-run race invalidates this receipt without accepting it.
    with service.store.read_snapshot() as conn:
        current = service.store._entity(conn, service.project_id, "execution_run", action_id + ":" + run_id)
        task = service.tasks._record(conn, action_id)
        if (not current or current["deleted"]
                or bool(current["payload"].get("runtime_active")) != (not exited)
                or current["payload"]["status"] != ("reviewing" if exited else "running")
                or task["payload"].get("execution_run_id") != run_id):
            raise MapCoreConflict("Run was stopped or changed during completion verification")
    return {"verified": True, "action_id": action_id, "execution_run_id": run_id,
            "output_paths": list(verified), "verified_outputs": list(verified.values())}
