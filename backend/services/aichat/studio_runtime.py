"""Isolated Studio container: project RO, only three task subdirectories RW."""
from pathlib import Path
import json
import os
import shutil
import threading
import uuid

from backend.services.aichat.aichat_runtime_service import _resolve_image, _remove_container
from backend.services.biolab.worker import container_runtime_service as runtime
from backend.services.files.studio_files import WRITABLE, safe_path

ContainerManager = runtime.ContainerManager
CAPABILITIES = ["DAC_OVERRIDE", "FOWNER", "CHOWN", "SETUID", "SETGID"]
POLICY = 'readonly-project-v2'
_egress = {}
_environments = {}


def egress_dir(task):
    root = os.getenv('STUDIO_EGRESS_ROOT')
    if root:
        return Path(root) / task['id']
    return Path(task.get('state_dir') or Path(__file__).resolve().parents[3] / 'instance/studio') / 'egress' / task['id']


def container_name(task):
    return "biolab_studio_" + task["id"]


def mounts(task):
    from backend.services.files.windows_folders import guard_runtime
    guard_runtime(task["data_path"])
    values = {
        str(safe_path(task["data_path"])): {"bind": "/workspace/project_data", "mode": "ro"},
        str(safe_path(task["root"])): {"bind": "/workspace/studio", "mode": "ro"},
    }
    for folder in WRITABLE:
        values[str(safe_path(task["root"], folder))] = {"bind": "/workspace/studio/" + folder, "mode": "rw"}
    values[str(egress_dir(task))] = {'bind': '/run/studio-egress', 'mode': 'ro'}
    return {runtime._translate_to_host_path(k): v for k, v in values.items()}


def matches(container, task, image_id):
    attrs = container.attrs
    actual = {m["Destination"]: (m["Source"], bool(m.get("RW"))) for m in attrs.get("Mounts", [])}
    expected = {v["bind"]: (k, v["mode"] == "rw") for k, v in mounts(task).items()}
    return (actual == expected and attrs.get("Image") == image_id
            and attrs.get("Config", {}).get("Labels", {}).get("biolab.studio.policy") == POLICY
            and not attrs.get("HostConfig", {}).get("Privileged")
            and set(attrs.get("HostConfig", {}).get("CapDrop") or []) == {"ALL"}
            and set(attrs.get("HostConfig", {}).get("CapAdd") or []) == set(CAPABILITIES)
            and attrs.get("HostConfig", {}).get("NetworkMode") == "none"
            and "no-new-privileges:true" in (attrs.get("HostConfig", {}).get("SecurityOpt") or []))


def start(task):
    client = ContainerManager._get_client()
    if client is None:
        raise RuntimeError("Docker is not available")
    info = _resolve_image({"docker_image_id": task.get('runtime_image') or task["image"]})
    if info is None:
        raise RuntimeError(ContainerManager.last_worker_start_error())
    image, image_id, _ = info
    if not task.get('source_image_id'):
        task['source_image_id'] = image_id
    # A selected environment must not silently fall back to a different image.
    if task["image"] and info[2].get("fallback_used"):
        raise RuntimeError("The selected Specialist image is unavailable; save its environment or select another environment")
    try:
        container = client.containers.get(container_name(task))
    except Exception as exc:
        if not runtime._is_not_found(exc):
            raise
    else:
        if matches(container, task, image_id):
            if container.status != "running":
                container.start()
            return container
        # Do not destroy packages installed in an older-policy container.
        snapshot = container.commit(repository='biolab_studio_private_' + task['id'], tag=uuid.uuid4().hex)
        image, image_id = snapshot.id, snapshot.id
        task['runtime_image'] = image_id
        _remove_container(container)
    egress_dir(task).mkdir(parents=True, exist_ok=True)
    env = ContainerManager._worker_container_environment()
    # Never expose the operator's proxy credentials or private package mirrors.
    for key in list(env):
        if 'proxy' in key.lower() or key.startswith('PIP_'):
            env.pop(key)
    env.update({key: 'http://127.0.0.1:18743' for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')})
    env.update(NO_PROXY='', no_proxy='', ALL_PROXY='', all_proxy='', PIP_INDEX_URL='https://pypi.org/simple', PIP_EXTRA_INDEX_URL='')
    env.update(BIOLAB_PROJECT_DATA="/workspace/project_data", BIOLAB_STUDIO="/workspace/studio")
    return client.containers.run(image=image, name=container_name(task), detach=True,
        command=["/bin/sh", "-c", "while :; do sleep 3600; done"], entrypoint=[],
        volumes=mounts(task), environment=env, working_dir="/workspace/studio",
        # Host files may belong to a different UID (WSL/Windows/backend). DAC
        # capabilities allow the three RW binds and package installs; they do
        # NOT override a read-only filesystem. SYS_ADMIN is never granted.
        user="0:0", cap_drop=["ALL"], cap_add=CAPABILITIES, security_opt=["no-new-privileges:true"], network_mode="none",
        mem_limit="4g", nano_cpus=2_000_000_000, pids_limit=256,
        labels={"biolab.surface": "studio", "biolab.studio.task": task["id"],
                "biolab.studio.policy": POLICY})


def stop(task):
    client = ContainerManager._get_client()
    if not client:
        return
    try:
        container = client.containers.get(container_name(task))
        # PID 1 is a plain sleep loop that ignores SIGTERM: waiting for it only delays every stop and turn end.
        container.stop(timeout=0)
    except Exception as exc:
        if not runtime._is_not_found(exc):
            raise
    finally:
        server = _egress.pop(task['id'], None)
        if server:
            server.shutdown()
            server.server_close()
        _environments.pop(container_name(task), None)


def discard(task):
    """Free a deleted task's runtime: its container, private snapshots and egress folder.

    Images the user saved explicitly (and their backups) are kept; other tasks may use them.
    """
    client = ContainerManager._get_client()
    if client is None:
        raise RuntimeError("Docker is not available; the Studio container cannot be removed")
    stop(task)
    freed = {"container_removed": False, "private_snapshots_removed": 0}
    try:
        client.containers.get(container_name(task)).remove(force=True)
        freed["container_removed"] = True
    except Exception as exc:
        if not runtime._is_not_found(exc):
            raise
    for image in client.images.list(name='biolab_studio_private_' + task['id']):
        for tag in image.tags:
            if tag.startswith('biolab_studio_private_' + task['id'] + ':'):
                client.images.remove(tag)
                freed["private_snapshots_removed"] += 1
    shutil.rmtree(egress_dir(task), ignore_errors=True)
    return freed


def initialize(task, container):
    """Probe this container, not the project's shared Worker runtime cache."""
    from backend.services.biolab.worker.worker_runtime_service import TOOL_CANDIDATES
    code = '''import os, shutil, json, glob
tools = {}
for name, candidates in CANDIDATES.items():
    found = shutil.which(name)
    if not found:
        found = next((p for p in candidates if '/' in p and os.access(p, os.X_OK)), None)
    if not found:
        paths = [p for root in ('/opt', '/root', '/workspace/runtime')
                 for pattern in ('*/bin/', '*/*/bin/') for p in glob.glob(root+'/'+pattern+name)]
        found = next((p for p in paths if os.access(p, os.X_OK)), None)
    if found: tools[name] = found
print(json.dumps({'tools':tools, 'path':os.environ.get('PATH','')}))'''
    result = container.exec_run(['python3', '-c', 'CANDIDATES = ' + repr(TOOL_CANDIDATES) + '\n' + code])
    if result.exit_code:
        raise RuntimeError('Studio environment discovery failed: ' + result.output.decode(errors='replace')[-1000:])
    facts = json.loads(result.output)
    paths = list(dict.fromkeys([*facts['path'].split(':'), *(str(Path(p).parent) for p in facts['tools'].values())]))
    env = {'PATH': ':'.join(p for p in paths if p)}
    _environments[container.name] = env
    from .studio_egress import Server, BRIDGE
    directory = egress_dir(task)
    directory.mkdir(parents=True, exist_ok=True)
    sock = directory / 'proxy.sock'
    if task['id'] not in _egress:
        sock.unlink(missing_ok=True)
        server = Server(sock)
        os.chmod(sock, 0o600)
        _egress[task['id']] = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
    # Stopped containers lose this process; each turn gets a fresh bridge.
    container.exec_run([facts['tools'].get('python3', 'python3'), '-c', BRIDGE], detach=True, environment=env)
    from backend.services.specialist.runtime_environment_service import PREPARE
    prep = container.exec_run([facts['tools'].get('python3', 'python3'), '-c', PREPARE], environment=env)
    if prep.exit_code:
        raise RuntimeError('Studio R compiler preparation failed: ' + prep.output.decode(errors='replace')[-1000:])
    facts['preparation'] = prep.output.decode(errors='replace').strip()
    return facts


def inventory(container):
    from backend.services.specialist.runtime_environment_service import INVENTORY
    result = container.exec_run(['python3', '-c', INVENTORY], environment=_environments.get(container.name, {}))
    if result.exit_code:
        raise RuntimeError('Studio package verification failed: ' + result.output.decode(errors='replace')[-1000:])
    return json.loads(result.output)


def verify_packages(container, changes, facts):
    names = [p['name'] for p in changes if p['type'] == 'r' and p['after']]
    if not names:
        return []
    code = 'for (p in c(' + ','.join(json.dumps(p) for p in names) + ')) cat(p,requireNamespace(p,quietly=TRUE),"\\n")'
    result = container.exec_run([facts['Rscript'], '--vanilla', '-e', code], environment=_environments.get(container.name, {}))
    if result.exit_code:
        raise RuntimeError('Installed R packages could not be load-checked')
    return [line.rsplit(' ', 1)[0] for line in result.output.decode().splitlines() if line.endswith(' FALSE')]


def shell(container, command, on_output):
    # Inherit the selected image's PATH/environment. A login shell can reset
    # Conda/R paths; explicit environment switches in the command still work.
    api = ContainerManager._get_client().api
    exec_id = api.exec_create(container.id, ["/bin/bash", "-c", command], stdout=True,
                              stderr=True, workdir="/workspace/studio",
                              environment=_environments.get(getattr(container, 'name', ''), {}))["Id"]
    stream = api.exec_start(exec_id, stream=True, demux=False)
    chunks, size = [], 0
    for raw in stream:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        on_output(text)
        chunks.append(text)
        size += len(text)
        if size > 64000:
            chunks = ["".join(chunks)[-48000:]]
            size = len(chunks[0])
    info = api.exec_inspect(exec_id)
    return int(info.get("ExitCode") if info.get("ExitCode") is not None else 1), "".join(chunks)
