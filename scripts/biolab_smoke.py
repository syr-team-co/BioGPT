from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_API_BASE = "http://127.0.0.1:5000"
DEFAULT_PROJECT = "/app/files/biolab_smoke"


def _host_path_for_project(project_path: str) -> Path:
    raw = str(project_path or "").strip().replace("\\", "/")
    if raw.startswith("/app/files"):
        rel = raw.removeprefix("/app/files").strip("/")
        return ROOT_DIR / "files" / rel
    return Path(raw).expanduser()


def _write_fixture(project_path: str) -> None:
    host_project = _host_path_for_project(project_path)
    host_project.mkdir(parents=True, exist_ok=True)
    csv = host_project / "smoke_cells.csv"
    if not csv.exists():
        csv.write_text(
            "cell_id,diagnosis_label,mean_radius,mean_texture,mean_area,mean_concavity\n"
            "c1,benign,11.2,16.1,410.0,0.030\n"
            "c2,benign,12.4,18.2,470.0,0.052\n"
            "c3,malignant,17.8,21.5,980.0,0.150\n"
            "c4,malignant,19.1,24.3,1120.0,0.190\n",
            encoding="utf-8",
        )


def _request(method: str, base: str, path: str, *, json_payload: dict[str, Any] | None = None, params: dict[str, Any] | None = None, timeout: int = 180) -> dict[str, Any]:
    url = base.rstrip("/") + path
    resp = requests.request(method, url, json=json_payload, params=params, timeout=timeout)
    try:
        payload = resp.json()
    except Exception as exc:  # pragma: no cover - diagnostic path
        raise RuntimeError(f"{method} {path} returned non-JSON {resp.status_code}: {resp.text[:500]}") from exc
    if resp.status_code >= 400 or int(payload.get("code") or resp.status_code) >= 400:
        raise RuntimeError(f"{method} {path} failed {resp.status_code}: {json.dumps(payload, ensure_ascii=False)[:1000]}")
    return payload


def run_smoke(api_base: str, project_path: str, worker_id: int) -> dict[str, Any]:
    _write_fixture(project_path)
    health = _request("GET", api_base, "/api/healthz")

    plan = {
        "plan_name": "BioLab Smoke Branch Plan",
        "team_roster": [{"worker_type": "python_biolab_base", "worker_name": "Base Worker", "worker_id": worker_id}],
        "nodes": [
            {"id": "load_fixture", "label": "Load fixture", "worker_type": "python_biolab_base", "dependencies": []},
            {"id": "write_report", "label": "Write report", "worker_type": "python_biolab_base", "dependencies": ["load_fixture"]},
        ],
    }
    main_run = _request("POST", api_base, "/api/workflows/runs", json_payload={"project_path": project_path, "branch_name": "main", "definition_name": "BioLab smoke main", "plan": plan})["data"]
    branch_name = "smoke/base-worker-branch"
    _request("POST", api_base, "/api/workflows/branches", json_payload={"project_path": project_path, "branch_name": branch_name, "from_run_id": main_run["run_id"], "from_branch": "main"})
    branch_run = _request("POST", api_base, "/api/workflows/runs", json_payload={"project_path": project_path, "branch_name": branch_name, "definition_name": "BioLab smoke branch", "plan": plan})["data"]
    tree = _request("GET", api_base, "/api/workflows/branches/tree", params={"project_path": project_path})["data"]
    branch_names = {item.get("name") for item in tree.get("branches", []) if isinstance(item, dict)}
    if branch_name not in branch_names:
        raise RuntimeError(f"branch tree missing smoke branch: {branch_name}")

    summary = {
        "ok": True,
        "api_base": api_base,
        "project_path": project_path,
        "worker_id": worker_id,
        "health_status": (health.get("data") or {}).get("status"),
        "main_run_id": main_run.get("run_id"),
        "branch_run_id": branch_run.get("run_id"),
        "branch_name": branch_name,
        "action_api": "/api/worker/execution-session/actions",
    }
    summary_path = _host_path_for_project(project_path) / "outputs" / "biolab_smoke" / "smoke_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run BioLab product smoke test: health and workflow branch tree.")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--project", default=DEFAULT_PROJECT, help="Project path as seen by backend, e.g. /app/files/biolab_smoke")
    parser.add_argument("--worker-id", type=int, default=221, help="Worker id recorded in the smoke workflow plan")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        summary = run_smoke(args.api_base, args.project, args.worker_id)
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("BioLab smoke test passed")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
