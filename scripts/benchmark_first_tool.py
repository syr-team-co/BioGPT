"""Non-model first-tool benchmark; uses only labeled, disposable, unmounted containers."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True, help="exact local sha256 image id")
    p.add_argument("--pairs", type=int, default=3)
    p.add_argument("--optimized", action="store_true")
    args = p.parse_args()
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", args.image) or not 1 <= args.pairs <= 10:
        p.error("use a pinned local image and 1..10 pairs")
    import docker
    from backend.services.biolab.worker import worker_registry_service, container_runtime_service
    from backend.services.biolab.worker.worker_agent_loop_service import _stream_shell_profiled
    from backend.services.biolab.worker.worker_runtime_service import WorkerRuntime
    from backend.services.runtime.first_tool_profile import profile_scope
    from backend.services.shared.performance_trace import trace_scope
    client = docker.from_env()
    local = client.images.get(args.image)
    assert local.id == args.image
    for pair in range(args.pairs):
        token = uuid.uuid4().hex
        # No DB, shared project mounts, login, network, production registry, or image write-back.
        with tempfile.TemporaryDirectory(prefix="biogpt-probe-") as td, \
                patch.object(worker_registry_service, "PROJECT_ROOT", td), \
                patch.object(container_runtime_service, "get_worker_proxy_environment", return_value={}), \
                patch.object(container_runtime_service.ContainerManager, "_get_client", return_value=client):
            c = client.containers.create(local.id, ["/bin/sleep", "180"], entrypoint="", user="1000:1000",
                network_disabled=True, working_dir="/workspace/project_data", cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"], labels={"biogpt.isolated.first-tool":token},
                tmpfs={"/workspace/project_data":"rw,mode=0777,size=16m"})
            try:
                c.start()
                c.reload()
                assert c.exec_run(["mkdir", "-p", "/workspace/project_data/outputs/probe/.work/p1/a1"]).exit_code == 0
                ctx = SimpleNamespace(container=c, worker_id=1, workdir="/workspace/project_data",
                    protect_project=True, project_write_roots=["/workspace/project_data/outputs/probe/.work/p1/a1"],
                    pidfile="/tmp/mapcore_probe_" + token, on_output=lambda _:None)
                for name in ("cold", "warm"):
                    directory = Path(td) / name
                    with patch.dict(os.environ, BIOGPT_PERFORMANCE_DIR=str(directory), BIOGPT_PERFORMANCE_TRACE="1"), \
                            trace_scope("task_agent", token + name), profile_scope(timed=True, optimize=args.optimized):
                        started = time.monotonic()
                        code, out = _stream_shell_profiled(ctx, "printf 'probe-ok\\n'")
                        seconds = time.monotonic() - started
                    if code or out.strip() != "probe-ok":
                        raise RuntimeError("Disposable sandbox command failed: " + str((code, out[:500])))
                    rows = [json.loads(line) for line in next(directory.glob("*.jsonl")).read_text().splitlines()]
                    state = WorkerRuntime.load_state(1, container=c)
                    facts = {k:{field:v[field] for field in ("available","path","version","source")}
                             for k,v in state["tools"].items()}
                    print(json.dumps({"pair":pair, "image":local.id, "optimized":args.optimized,
                        "cache":name, "seconds":round(seconds,4), "facts_sha256":hashlib.sha256(
                            json.dumps(facts, sort_keys=True).encode()).hexdigest(),
                        "probes":next((r["attempt"] for r in rows if r["event"]=="first_tool.probe_count"),0),
                        "ms":{r["event"]:r["elapsed_ms"] for r in rows if r["event"].startswith("first_tool.")
                              and r["event"].endswith(".finished") and r["event"]!="first_tool.probe.finished"}}), flush=True)
            finally:
                c.reload()
                if c.labels.get("biogpt.isolated.first-tool") == token:
                    c.remove(force=True)
    client.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
