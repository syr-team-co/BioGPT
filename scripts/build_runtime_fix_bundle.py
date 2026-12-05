"""Export a reviewable patch without changing the bind-mounted live source.

Run from the isolated source copy. Generated hashes fence a later installation
against overwriting concurrent user edits; this script never applies the patch.
"""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import difflib
import hashlib
import json
import subprocess

FILES = [
    'backend/services/biolab/worker/acceptance_gate_service.py',
    'backend/services/runtime/mapcore_acceptance.py',
    'backend/services/biolab/worker/worker_agent_loop_service.py',
    'backend/services/biolab/worker/worker_runtime_service.py',
    'backend/services/shared/codex_model_bridge.py',
    'backend/services/shared/codex_resume_service.py',
    'backend/tools/project_write_sandbox.py',
    'performance_TEST/heldout_20261113/heldout_driver.py',
    'performance_TEST/heldout_20261113/run_observation.py',
    'performance_TEST/runtime_fix_smoke_20261116/smoke.py',
    'scripts/build_runtime_fix_bundle.py',
    'scripts/summarize_runtime_fix_validation.py',
    'tests/test_acceptance_gate_service.py',
    'tests/test_mapcore_acceptance.py',
    'tests/test_codex_model_bridge.py',
    'tests/test_codex_resume_service.py',
    'tests/test_project_write_boundary.py',
    'tests/test_project_metadata_paths.py',
    'tests/test_runtime_refresh_policy.py',
    'tests/test_heldout_run_observation.py',
]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--live-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    stage = Path(__file__).resolve().parents[1]
    live = args.live_root.resolve()
    if live == stage:
        raise ValueError('Live and isolated source roots must differ')
    args.output.mkdir(parents=True, exist_ok=True)
    patch, entries = [], []
    for name in FILES:
        before, after = live / name, stage / name
        if not after.is_file():
            raise ValueError('Missing staged file: ' + name)
        old = before.read_text(encoding='utf-8') if before.is_file() else ''
        new = after.read_text(encoding='utf-8')
        if old == new:
            continue
        patch.extend(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile='a/' + name if before.is_file() else '/dev/null', tofile='b/' + name))
        entries.append({'path':name, 'live_sha256':digest(before), 'staged_sha256':digest(after)})
    artifact = args.output / 'runtime_fix.patch'
    artifact.write_text(''.join(patch), encoding='utf-8')
    manifest = {'created_at':datetime.now(timezone.utc).isoformat(), 'stage_root':str(stage),
        'live_root':str(live), 'deployment':'staged_only_active_services_unchanged',
        'files':entries, 'patch_sha256':digest(artifact),
        'installation_note':'Check baseline hashes, wait for active work to finish, apply reviewed patch, then restart. Never overwrite changed source blindly.'}
    check = subprocess.run(['git','apply','--check',str(artifact.resolve())], cwd=live,
                           capture_output=True, text=True)
    manifest['git_apply_check'] = {'exit_code':check.returncode, 'diagnostic':check.stderr[-4000:]}
    (args.output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'changed_files':len(entries), 'patch':str(artifact), 'apply_check':check.returncode}))


if __name__ == '__main__':
    main()
